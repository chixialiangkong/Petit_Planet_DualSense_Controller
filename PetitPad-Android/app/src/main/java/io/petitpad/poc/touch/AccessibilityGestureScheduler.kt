package io.petitpad.poc.touch

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.graphics.Path
import android.os.Handler
import android.os.Looper
import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.input.Point
import kotlin.math.hypot

data class PlannedStrokeSegment<S>(
    val slotId: Int,
    val startX: Float,
    val startY: Float,
    val endX: Float,
    val endY: Float,
    val durationMs: Long,
    val willContinue: Boolean,
    val previousHandle: S?,
    val handle: S,
)

data class GestureSchedulerMetrics(
    val dispatchedBatches: Long = 0L,
    val completedBatches: Long = 0L,
    val cancelledBatches: Long = 0L,
    val activeSlots: Int = 0,
    val openStrokes: Int = 0,
)

/**
 * Platform-independent stroke builder & dispatcher bridge so [AccessibilityGestureScheduler]
 * can be thoroughly verified in offline JVM regression tests as well as on Android 14+ devices.
 */
interface GestureStrokeBridge<S> {
    fun createStroke(startX: Float, startY: Float, endX: Float, endY: Float, durationMs: Long, willContinue: Boolean): S
    fun continueStroke(prev: S, startX: Float, startY: Float, endX: Float, endY: Float, durationMs: Long, willContinue: Boolean): S
    fun dispatch(strokes: List<S>, onResult: (completed: Boolean) -> Unit): Boolean
}

/**
 * Single-stream Accessibility multi-touch gesture scheduler (Section 5.4 / rc7 stability fixes):
 * - Maintains an ordered pending event queue: NEVER merges across DOWN / UP boundaries; only
 *   consecutive MOVE events for the same pointerId coalesce to the latest coordinate.
 * - Tracks [desiredPointers] (externally desired held contacts) separately from
 *   [activeSystemPointers] (strokes actually open in the Android system gesture stream).
 * - On system gesture cancellation (`onCancelled()`), immediately clears [activeSystemPointers]
 *   and prepends fresh DOWN events for all surviving [desiredPointers], triggering immediate
 *   rescheduling.
 * - Provides [releaseAll] to explicitly dispatch UP (`willContinue = false`) strokes for all
 *   active and desired contacts instead of only clearing memory state.
 */
class AccessibilityGestureScheduler<S>(
    private val bridge: GestureStrokeBridge<S>,
    segmentMs: Long = 24L,
    private val tapMs: Long = 45L,
    private val releaseMs: Long = 8L,
    private val holdKeepAliveMs: Long = 48L,
    private val maxStrokes: Int = 10,
) {
    @Volatile
    private var segmentDurationMs: Long = segmentMs.coerceIn(10L, 48L)

    @Synchronized
    fun updateSegmentMs(newSegmentMs: Long) {
        segmentDurationMs = newSegmentMs.coerceIn(10L, 48L)
    }
    private sealed interface QueuedEvent {
        val pointerId: Int

        data class Down(override val pointerId: Int, val x: Float, val y: Float) : QueuedEvent
        data class DownDrag(
            override val pointerId: Int,
            val startX: Float,
            val startY: Float,
            val endX: Float,
            val endY: Float,
        ) : QueuedEvent
        data class Move(override val pointerId: Int, val x: Float, val y: Float) : QueuedEvent
        data class Up(override val pointerId: Int, val x: Float, val y: Float) : QueuedEvent
        data class OneShot(
            override val pointerId: Int,
            val startX: Float,
            val startY: Float,
            val endX: Float,
            val endY: Float,
            val durationMs: Long,
        ) : QueuedEvent
    }

    private data class OpenStroke<S>(
        val endX: Float,
        val endY: Float,
        val handle: S,
    )

    private val desiredPointers = linkedMapOf<Int, Point>()
    private val dragThresholds = mutableMapOf<Int, Float>()
    private val slotAnchorOrigins = linkedMapOf<Int, Point>()
    private val relativePointerIds = hashSetOf<Int>()
    private val activeSystemPointers = linkedMapOf<Int, OpenStroke<S>>()
    private val inFlightNextOpen = linkedMapOf<Int, OpenStroke<S>>()
    private val pendingEvents = ArrayDeque<QueuedEvent>()

    private var inFlight = false
    private var pendingDispatch = false
    private var inSyncDispatch = false
    private var generation = 0L

    private var dispatchedBatches = 0L
    private var completedBatches = 0L
    private var cancelledBatches = 0L

    val activeSlotCount: Int get() = desiredPointers.size
    val openStrokeCount: Int get() = activeSystemPointers.size
    val desiredPointerCount: Int get() = desiredPointers.size
    val activeSystemPointerCount: Int get() = activeSystemPointers.size
    val pendingEventCount: Int get() = pendingEvents.size
    val isInFlight: Boolean get() = inFlight
    val needsRecoveryDispatch: Boolean
        @Synchronized get() = !inFlight && pendingDispatch && (pendingEvents.isNotEmpty() || desiredPointers.isNotEmpty())

    @Synchronized
    fun retryPendingDispatch(): Boolean {
        if (!needsRecoveryDispatch) return false
        dispatchNextLocked()
        return inFlight
    }

    fun metrics(): GestureSchedulerMetrics = GestureSchedulerMetrics(
        dispatchedBatches = dispatchedBatches,
        completedBatches = completedBatches,
        cancelledBatches = cancelledBatches,
        activeSlots = desiredPointers.size,
        openStrokes = activeSystemPointers.size,
    )

    /**
     * Bridges unified [Frame] events from [GameMappingRuntime] / [TouchEventDispatcher]
     * directly into the single-stream Accessibility scheduler so both engines share ONE mapping core.
     */
    @Synchronized
    internal fun applyTouchFrame(frame: Frame): Boolean {
        when (frame.phase) {
            Phase.CANCEL -> {
                releaseAll()
                return true
            }
            Phase.DOWN, Phase.JOIN -> {
                val joined = frame.contacts.getOrNull(frame.index)
                if (joined != null && frame.dragThresholdPx > 0f) {
                    // Movement always supplies a matching MOVE. Start one center-to-target stroke
                    // instead of first dispatching a stationary segment at the origin.
                    if (desiredPointers.size >= maxStrokes || joined.id in desiredPointers) return false
                    relativePointerIds.remove(joined.id)
                    desiredPointers[joined.id] = joined.position
                    slotAnchorOrigins[joined.id] = joined.position
                    dragThresholds[joined.id] = frame.dragThresholdPx
                    enqueueEventLocked(QueuedEvent.Down(joined.id, joined.position.x, joined.position.y))
                } else if (joined != null) {
                    setContactLocked(
                        slotId = joined.id,
                        x = joined.position.x,
                        y = joined.position.y,
                        pressed = true,
                        relativeMotion = frame.relativeMotion,
                    )
                } else {
                    syncFromContacts(frame.contacts.map { it.id to it.position })
                }
            }
            Phase.MOVE -> {
                syncFromContacts(frame.contacts.map { it.id to it.position })
            }
            Phase.LEAVE -> {
                val leaving = frame.contacts.getOrNull(frame.index)
                if (leaving != null) {
                    setContact(leaving.id, leaving.position.x, leaving.position.y, pressed = false)
                }
            }
            Phase.UP -> {
                val leaving = frame.contacts.getOrNull(frame.index)
                if (leaving != null) {
                    setContact(leaving.id, leaving.position.x, leaving.position.y, pressed = false)
                }
                val remainingIds = desiredPointers.keys.toList()
                for (id in remainingIds) {
                    val pt = desiredPointers[id] ?: continue
                    setContact(id, pt.x, pt.y, pressed = false)
                }
            }
        }
        return true
    }

    @Synchronized
    fun setContact(slotId: Int, x: Float, y: Float, pressed: Boolean) {
        setContactLocked(slotId, x, y, pressed, relativeMotion = false)
    }

    private fun setContactLocked(
        slotId: Int,
        x: Float,
        y: Float,
        pressed: Boolean,
        relativeMotion: Boolean,
    ) {
        if (!x.isFinite() || !y.isFinite()) return
        if (pressed) {
            val pt = Point(x, y)
            if (slotId in desiredPointers) {
                desiredPointers[slotId] = pt
                enqueueEventLocked(QueuedEvent.Move(slotId, x, y))
            } else if (desiredPointers.size < maxStrokes) {
                desiredPointers[slotId] = pt
                if (relativeMotion) {
                    // A relative camera swipe must resume at its latest point on cancellation.
                    // Replaying from its original anchor would repeat the entire turn.
                    slotAnchorOrigins.remove(slotId)
                    relativePointerIds.add(slotId)
                } else {
                    relativePointerIds.remove(slotId)
                    slotAnchorOrigins[slotId] = pt
                }
                enqueueEventLocked(QueuedEvent.Down(slotId, x, y))
            }
        } else {
            val wasDesired = desiredPointers.remove(slotId) != null
            val relative = (slotAnchorOrigins.remove(slotId) == null && wasDesired) || slotId in relativePointerIds
            val isOpenOrInFlight = slotId in activeSystemPointers || slotId in inFlightNextOpen
            val rejectedPan = relative && !inFlight && pendingDispatch
            if ((dragThresholds.remove(slotId) != null || rejectedPan) && !isOpenOrInFlight) {
                // A rejected or queued drag that has already ended must never replay as a tap.
                pendingEvents.removeAll { it.pointerId == slotId }
                relativePointerIds.remove(slotId)
                return
            }
            val hasPendingDown = pendingEvents.any { it.pointerId == slotId && it is QueuedEvent.Down }
            if (wasDesired || isOpenOrInFlight || hasPendingDown) {
                enqueueEventLocked(QueuedEvent.Up(slotId, x, y))
            } else {
                relativePointerIds.remove(slotId)
            }
        }
        triggerDispatchLocked()
    }

    @Synchronized
    fun enqueueTap(slotId: Int, x: Float, y: Float) {
        if (!x.isFinite() || !y.isFinite()) return
        if (slotId in desiredPointers || desiredPointers.size >= maxStrokes) return
        enqueueEventLocked(QueuedEvent.OneShot(slotId, x, y, x, y, tapMs))
        triggerDispatchLocked()
    }

    @Synchronized
    fun enqueueSwipe(slotId: Int, fromX: Float, fromY: Float, toX: Float, toY: Float) {
        if (!fromX.isFinite() || !fromY.isFinite() || !toX.isFinite() || !toY.isFinite()) return
        if (desiredPointers.size >= maxStrokes && slotId !in desiredPointers) return
        val dur = if (fromX != toX || fromY != toY) 90L else tapMs
        enqueueEventLocked(QueuedEvent.OneShot(slotId, fromX, fromY, toX, toY, dur))
        triggerDispatchLocked()
    }

    /**
     * Explicitly dispatches UP (`willContinue = false`) strokes for every active system pointer,
     * in-flight pointer, and desired pointer instead of merely clearing memory state.
     */
    @Synchronized
    fun releaseAll() {
        val toRelease = linkedMapOf<Int, Point>()
        for ((id, open) in activeSystemPointers) {
            toRelease[id] = Point(open.endX, open.endY)
        }
        for ((id, open) in inFlightNextOpen) {
            toRelease.putIfAbsent(id, Point(open.endX, open.endY))
        }
        for ((id, pt) in desiredPointers) {
            toRelease.putIfAbsent(id, pt)
        }
        desiredPointers.clear()
        slotAnchorOrigins.clear()
        dragThresholds.clear()
        pendingEvents.clear()
        for ((id, pt) in toRelease) {
            pendingEvents.addLast(QueuedEvent.Up(id, pt.x, pt.y))
        }
        triggerDispatchLocked()
    }

    /**
     * Hard-resets scheduler state and invalidates any stale in-flight gesture callback token.
     */
    @Synchronized
    fun cancelAll() {
        generation++
        desiredPointers.clear()
        slotAnchorOrigins.clear()
        relativePointerIds.clear()
        dragThresholds.clear()
        activeSystemPointers.clear()
        inFlightNextOpen.clear()
        pendingEvents.clear()
        inFlight = false
        pendingDispatch = false
    }

    private fun enqueueEventLocked(event: QueuedEvent) {
        if (event is QueuedEvent.Move) {
            // Only coalesce consecutive MOVE events for the same pointerId without crossing any DOWN/UP/OneShot boundary.
            for (idx in pendingEvents.size - 1 downTo 0) {
                val existing = pendingEvents[idx]
                if (existing.pointerId == event.pointerId) {
                    if (existing is QueuedEvent.Move) {
                        pendingEvents[idx] = event
                        return
                    }
                    // Boundary event (DOWN / UP / OneShot) encountered for this pointer -> do NOT merge across it!
                    break
                }
            }
        }
        pendingEvents.addLast(event)
    }

    private fun syncFromContacts(contacts: List<Pair<Int, Point>>) {
        val activeIds = mutableSetOf<Int>()
        for ((id, pt) in contacts) {
            if (!pt.x.isFinite() || !pt.y.isFinite()) continue
            activeIds.add(id)
            if (id in desiredPointers) {
                // A failed drag can be waiting for retry when the user centers the stick.
                // Do not revive that drag between the final MOVE(center) and UP.
                val anchor = slotAnchorOrigins[id]
                if (anchor == null && !inFlight && pendingDispatch && id !in activeSystemPointers) {
                    // A synchronously rejected camera stroke has no accepted travel to catch up.
                    pendingEvents.removeAll { it.pointerId == id }
                    desiredPointers[id] = pt
                    enqueueEventLocked(QueuedEvent.Down(id, pt.x, pt.y))
                    continue
                }
                if (id in dragThresholds && anchor != null && id !in activeSystemPointers &&
                    id !in inFlightNextOpen && (pt == anchor || desiredPointers[id] == anchor)
                ) {
                    pendingEvents.removeAll { it.pointerId == id }
                    desiredPointers[id] = pt
                    if (pt != anchor) {
                        enqueueEventLocked(QueuedEvent.DownDrag(id, anchor.x, anchor.y, pt.x, pt.y))
                    }
                    continue
                }
                // Existing strokes are kept alive by the scheduler itself.
                if (desiredPointers[id] == pt) continue
                desiredPointers[id] = pt
                enqueueEventLocked(QueuedEvent.Move(id, pt.x, pt.y))
            } else if (desiredPointers.size < maxStrokes) {
                desiredPointers[id] = pt
                slotAnchorOrigins[id] = pt
                enqueueEventLocked(QueuedEvent.Down(id, pt.x, pt.y))
            }
        }
        val toRelease = desiredPointers.keys.filter { it !in activeIds }
        for (id in toRelease) {
            val last = desiredPointers.remove(id) ?: continue
            slotAnchorOrigins.remove(id)
            dragThresholds.remove(id)
            enqueueEventLocked(QueuedEvent.Up(id, last.x, last.y))
        }
        if (pendingEvents.isNotEmpty() || activeSystemPointers.isNotEmpty()) triggerDispatchLocked()
    }

    private fun triggerDispatchLocked() {
        if (inFlight) {
            pendingDispatch = true
            return
        }
        dispatchNextLocked()
    }

    private fun dispatchNextLocked() {
        while (true) {
            if (pendingEvents.isEmpty() && activeSystemPointers.isEmpty()) {
                if (desiredPointers.isNotEmpty()) {
                    // Ensure any surviving desired pointers get a fresh DOWN
                    for ((id, pt) in desiredPointers) {
                        pendingEvents.addLast(QueuedEvent.Down(id, pt.x, pt.y))
                    }
                } else {
                    inFlight = false
                    pendingDispatch = false
                    return
                }
            }

            // Pull at most ONE transition per pointerId for this gesture batch.
            // DOWN and UP are strict boundary frames per pointerId, but independent pointers
            // are NEVER head-of-line blocked behind another pointer's boundary transition.
            // Relative camera fingers are strictly separated across batches during recentering
            // so two camera pointers never overlap simultaneously (avoiding pinch-zoom / drops).
            val slotEvents = linkedMapOf<Int, QueuedEvent>()
            val blockedPointers = hashSetOf<Int>()
            val remaining = ArrayDeque<QueuedEvent>()
            var releasingRelativePointer = activeSystemPointers.keys.any {
                it in relativePointerIds && it !in desiredPointers
            }
            var addedNewRelativePointer = false

            while (pendingEvents.isNotEmpty()) {
                val next = pendingEvents.removeFirst()
                val pid = next.pointerId
                if (pid in blockedPointers) {
                    remaining.addLast(next)
                    continue
                }
                val isRelative = pid in relativePointerIds
                val isRelativeStart = isRelative && (next is QueuedEvent.Down || next is QueuedEvent.DownDrag)
                val isRelativeRelease = isRelative && next is QueuedEvent.Up
                if (isRelativeStart && (releasingRelativePointer || addedNewRelativePointer ||
                        activeSystemPointers.keys.any { it in relativePointerIds && it != pid })
                ) {
                    blockedPointers.add(pid)
                    remaining.addLast(next)
                    continue
                }
                if (isRelativeRelease && addedNewRelativePointer) {
                    blockedPointers.add(pid)
                    remaining.addLast(next)
                    continue
                }

                val existing = slotEvents[pid]
                if (existing != null) {
                    if (existing is QueuedEvent.Move && next is QueuedEvent.Move) {
                        slotEvents[pid] = next
                        continue
                    }
                    // Smooth Down+Move merge: a brand-new DOWN immediately followed by MOVE for a pointer
                    // not yet open on the system merges into ONE smooth drag stroke (origin -> target)
                    // instead of wasting a 0-pixel stationary batch before dragging!
                    if (existing is QueuedEvent.Down &&
                        next is QueuedEvent.Move &&
                        pid !in activeSystemPointers
                    ) {
                        slotEvents[pid] = QueuedEvent.DownDrag(
                            pointerId = pid,
                            startX = existing.x,
                            startY = existing.y,
                            endX = next.x,
                            endY = next.y,
                        )
                        continue
                    }
                    if (existing is QueuedEvent.DownDrag && next is QueuedEvent.Move) {
                        slotEvents[pid] = existing.copy(endX = next.x, endY = next.y)
                        continue
                    }
                    // Atomic tap optimization: a brand-new DOWN (not yet open on the system) immediately
                    // followed by UP merges into a single OneShot stroke so it runs in the SAME batch
                    // alongside continuing stick/camera strokes without stalling other fingers.
                    if (existing is QueuedEvent.Down &&
                        next is QueuedEvent.Up &&
                        pid !in activeSystemPointers
                    ) {
                        slotEvents[pid] = QueuedEvent.OneShot(
                            pointerId = pid,
                            startX = existing.x,
                            startY = existing.y,
                            endX = next.x,
                            endY = next.y,
                            durationMs = tapMs,
                        )
                        continue
                    }
                    // Defer further transitions for THIS pointer while allowing other independent pointers to proceed.
                    blockedPointers.add(pid)
                    remaining.addLast(next)
                    continue
                }
                val projectedCount = activeSystemPointers.size + slotEvents.keys.count { it !in activeSystemPointers }
                if (pid !in activeSystemPointers && projectedCount >= maxStrokes) {
                    blockedPointers.add(pid)
                    remaining.addLast(next)
                    continue
                }
                slotEvents[pid] = next
                if (isRelativeStart) addedNewRelativePointer = true
                if (isRelativeRelease) releasingRelativePointer = true
            }
            if (remaining.isNotEmpty()) {
                pendingEvents.addAll(remaining)
            }

            // Harmonize stationary keep-alive duration with active batch transitions:
            // - Pure idle holds keep relaxed `holdKeepAliveMs` (48ms) to minimize Binder IPC churn.
            // - Active multi-touch batches (walking + turning camera + holding tool/interact) match
            //   `segmentDurationMs` (or `releaseMs` for lift-only batches) so stationary held buttons
            //   NEVER freeze moving sticks/camera for 28ms mid-batch!
            val implicitReleases = activeSystemPointers.keys.any { it !in desiredPointers && it !in slotEvents }
            val hasActiveTransition = slotEvents.isNotEmpty() || implicitReleases
            val onlyReleases = hasActiveTransition && slotEvents.values.all { it is QueuedEvent.Up }
            val keepAliveDurationMs = when {
                !hasActiveTransition -> maxOf(segmentDurationMs, holdKeepAliveMs)
                onlyReleases -> releaseMs.coerceAtLeast(8L)
                else -> segmentDurationMs
            }

            val strokes = mutableListOf<S>()
            val nextOpen = linkedMapOf<Int, OpenStroke<S>>()
            val requeueFront = mutableListOf<QueuedEvent>()

            val allSlotIds = (activeSystemPointers.keys + slotEvents.keys).distinct().take(maxStrokes)
            for (slotId in allSlotIds) {
                val prev = activeSystemPointers[slotId]
                val ev = slotEvents[slotId]
                when (ev) {
                    is QueuedEvent.Down -> {
                        if (prev == null) {
                            val handle = bridge.createStroke(
                                startX = ev.x,
                                startY = ev.y,
                                endX = ev.x,
                                endY = ev.y,
                                durationMs = segmentDurationMs,
                                willContinue = true,
                            )
                            strokes.add(handle)
                            nextOpen[slotId] = OpenStroke(ev.x, ev.y, handle)
                        } else {
                            // Defensive: close existing system stroke first, then dispatch DOWN in the next batch
                            val handle = bridge.continueStroke(
                                prev = prev.handle,
                                startX = prev.endX,
                                startY = prev.endY,
                                endX = prev.endX,
                                endY = prev.endY,
                                durationMs = releaseMs,
                                willContinue = false,
                            )
                            strokes.add(handle)
                            requeueFront.add(ev)
                        }
                    }
                    is QueuedEvent.DownDrag -> {
                        if (prev == null) {
                            // Coalescing and cancellation can leave a settled low-speed target here.
                            // Re-cross the drag threshold, then restore that exact target.
                            val minimum = dragThresholds[slotId] ?: 0f
                            val dx = ev.endX - ev.startX
                            val dy = ev.endY - ev.startY
                            val distance = hypot(dx, dy)
                            val boost = distance > 0f && distance + 0.01f < minimum
                            val endX = if (boost) ev.startX + dx / distance * minimum else ev.endX
                            val endY = if (boost) ev.startY + dy / distance * minimum else ev.endY
                            if (boost) requeueFront.add(QueuedEvent.Move(slotId, ev.endX, ev.endY))
                            val handle = bridge.createStroke(
                                startX = ev.startX,
                                startY = ev.startY,
                                endX = endX,
                                endY = endY,
                                durationMs = segmentDurationMs.coerceAtLeast(20L),
                                willContinue = true,
                            )
                            strokes.add(handle)
                            nextOpen[slotId] = OpenStroke(endX, endY, handle)
                        } else {
                            val handle = bridge.continueStroke(
                                prev = prev.handle,
                                startX = prev.endX,
                                startY = prev.endY,
                                endX = prev.endX,
                                endY = prev.endY,
                                durationMs = releaseMs,
                                willContinue = false,
                            )
                            strokes.add(handle)
                            requeueFront.add(ev)
                        }
                    }
                    is QueuedEvent.Up -> {
                        if (prev != null) {
                            val handle = bridge.continueStroke(
                                prev = prev.handle,
                                startX = prev.endX,
                                startY = prev.endY,
                                endX = ev.x,
                                endY = ev.y,
                                durationMs = releaseMs,
                                willContinue = false,
                            )
                            strokes.add(handle)
                        }
                        // If prev == null, pointer is already closed on the system side; no dangling stroke to continue.
                    }
                    is QueuedEvent.Move -> {
                        if (prev != null) {
                            val handle = bridge.continueStroke(
                                prev = prev.handle,
                                startX = prev.endX,
                                startY = prev.endY,
                                endX = ev.x,
                                endY = ev.y,
                                durationMs = segmentDurationMs,
                                willContinue = true,
                            )
                            strokes.add(handle)
                            nextOpen[slotId] = OpenStroke(ev.x, ev.y, handle)
                        } else if (slotId in desiredPointers) {
                            // System stroke was not open yet -> anchor with fresh DOWN at target coordinate
                            val handle = bridge.createStroke(
                                startX = ev.x,
                                startY = ev.y,
                                endX = ev.x,
                                endY = ev.y,
                                durationMs = segmentDurationMs,
                                willContinue = true,
                            )
                            strokes.add(handle)
                            nextOpen[slotId] = OpenStroke(ev.x, ev.y, handle)
                        }
                    }
                    is QueuedEvent.OneShot -> {
                        if (prev == null) {
                            val handle = bridge.createStroke(
                                startX = ev.startX,
                                startY = ev.startY,
                                endX = ev.endX,
                                endY = ev.endY,
                                durationMs = ev.durationMs,
                                willContinue = false,
                            )
                            strokes.add(handle)
                        } else {
                            val handle = bridge.continueStroke(
                                prev = prev.handle,
                                startX = prev.endX,
                                startY = prev.endY,
                                endX = prev.endX,
                                endY = prev.endY,
                                durationMs = releaseMs,
                                willContinue = false,
                            )
                            strokes.add(handle)
                            requeueFront.add(ev)
                        }
                    }
                    null -> {
                        if (prev != null) {
                            if (slotId in desiredPointers) {
                                // Match active batch pacing when other fingers are moving/tapping/releasing;
                                // use relaxed holdKeepAliveMs only when ALL pointers are stationary.
                                val handle = bridge.continueStroke(
                                    prev = prev.handle,
                                    startX = prev.endX,
                                    startY = prev.endY,
                                    endX = prev.endX,
                                    endY = prev.endY,
                                    durationMs = keepAliveDurationMs,
                                    willContinue = true,
                                )
                                strokes.add(handle)
                                nextOpen[slotId] = OpenStroke(prev.endX, prev.endY, handle)
                            } else {
                                // Pointer no longer desired -> finish cleanly with willContinue = false
                                val handle = bridge.continueStroke(
                                    prev = prev.handle,
                                    startX = prev.endX,
                                    startY = prev.endY,
                                    endX = prev.endX,
                                    endY = prev.endY,
                                    durationMs = releaseMs,
                                    willContinue = false,
                                )
                                strokes.add(handle)
                            }
                        }
                    }
                }
            }

            for (ev in requeueFront.asReversed()) {
                pendingEvents.addFirst(ev)
            }

            if (strokes.isEmpty()) {
                if (pendingEvents.isNotEmpty() || activeSystemPointers.isNotEmpty()) {
                    continue
                }
                inFlight = false
                pendingDispatch = false
                return
            }

            val token = generation
            inFlight = true
            pendingDispatch = false
            inFlightNextOpen.clear()
            inFlightNextOpen.putAll(nextOpen)
            dispatchedBatches++

            inSyncDispatch = true
            val accepted = try {
                runCatching {
                    bridge.dispatch(strokes) { completed ->
                        onBatchResult(token, completed, nextOpen)
                    }
                }.getOrDefault(false)
            } finally {
                inSyncDispatch = false
            }

            if (!accepted) {
                onBatchResult(token, completed = false, nextOpen = emptyMap(), fromSyncRejection = true)
            }
            return
        }
    }

    @Synchronized
    private fun onBatchResult(
        token: Long,
        completed: Boolean,
        nextOpen: Map<Int, OpenStroke<S>>,
        fromSyncRejection: Boolean = false,
    ) {
        if (token != generation) return // Ignore stale callback from cancelled/reset generation
        inFlight = false
        inFlightNextOpen.clear()
        if (completed) {
            completedBatches++
            activeSystemPointers.clear()
            activeSystemPointers.putAll(nextOpen)
            pruneRelativePointersLocked()
            if (pendingDispatch || pendingEvents.isNotEmpty() || activeSystemPointers.isNotEmpty() || desiredPointers.isNotEmpty()) {
                dispatchNextLocked()
            }
        } else {
            cancelledBatches++
            // System cancelled the gesture -> immediately clear system-side active pointers.
            activeSystemPointers.clear()
            if (desiredPointers.isNotEmpty()) {
                // Drop any orphaned Move/Up that preceded a Down for surviving pointers,
                // then prepend fresh DOWN events at the head of pendingEvents for immediate recovery.
                val survivingIds = desiredPointers.keys.toSet()
                val cleaned = ArrayDeque<QueuedEvent>()
                val seenDown = mutableSetOf<Int>()
                for (ev in pendingEvents) {
                    val id = ev.pointerId
                    if (id !in survivingIds) {
                        if (ev is QueuedEvent.Down || ev is QueuedEvent.DownDrag || ev is QueuedEvent.OneShot) {
                            cleaned.addLast(ev)
                        }
                        continue
                    }
                    when (ev) {
                        is QueuedEvent.Down -> {
                            seenDown.add(id)
                            cleaned.addLast(ev)
                        }
                        is QueuedEvent.DownDrag -> {
                            seenDown.add(id)
                            cleaned.addLast(ev)
                        }
                        is QueuedEvent.Up -> {
                            if (id in seenDown) {
                                cleaned.addLast(ev)
                            }
                        }
                        is QueuedEvent.Move -> {
                            if (id in seenDown) {
                                cleaned.addLast(ev)
                            }
                        }
                        is QueuedEvent.OneShot -> cleaned.addLast(ev)
                    }
                }
                pendingEvents.clear()
                pendingEvents.addAll(cleaned)

                for ((id, pt) in desiredPointers.entries.toList().asReversed()) {
                    val firstForId = pendingEvents.firstOrNull { it.pointerId == id }
                    if (firstForId !is QueuedEvent.Down && firstForId !is QueuedEvent.DownDrag) {
                        val origin = slotAnchorOrigins[id]
                        if (origin != null && (origin.x != pt.x || origin.y != pt.y)) {
                            // Re-anchor floating/virtual joysticks smoothly from origin -> current desired position
                            // instead of touching down dead at the outer edge!
                            pendingEvents.addFirst(QueuedEvent.DownDrag(id, origin.x, origin.y, pt.x, pt.y))
                        } else {
                            pendingEvents.addFirst(QueuedEvent.Down(id, pt.x, pt.y))
                        }
                    }
                }

                // Immediately reschedule recovery DOWN batch unless dispatch itself rejected synchronously.
                pruneRelativePointersLocked()
                if (!fromSyncRejection && !inSyncDispatch) {
                    dispatchNextLocked()
                } else {
                    pendingDispatch = true
                }
            } else {
                // No desired pointers left; drop any stale Up/Move events targeting now-closed strokes
                val remaining = pendingEvents.filter { it is QueuedEvent.Down || it is QueuedEvent.OneShot }
                pendingEvents.clear()
                pendingEvents.addAll(remaining)
                pruneRelativePointersLocked()
                if (pendingEvents.isNotEmpty()) {
                    if (!fromSyncRejection && !inSyncDispatch) {
                        dispatchNextLocked()
                    } else {
                        pendingDispatch = true
                    }
                }
            }
        }
    }

    private fun pruneRelativePointersLocked() {
        if (relativePointerIds.isEmpty()) return
        val iter = relativePointerIds.iterator()
        while (iter.hasNext()) {
            val id = iter.next()
            val stillTracked = id in desiredPointers ||
                id in activeSystemPointers ||
                id in inFlightNextOpen ||
                pendingEvents.any { it.pointerId == id }
            if (!stillTracked) {
                iter.remove()
            }
        }
    }
}

/**
 * Real Android AccessibilityService implementation of [GestureStrokeBridge] using official
 * `GestureDescription`, `StrokeDescription`, `continueStroke()`, and `dispatchGesture()`.
 */
internal class AndroidAccessibilityStrokeBridge(
    private val service: AccessibilityService,
    private val handler: Handler = Handler(Looper.getMainLooper()),
) : GestureStrokeBridge<GestureDescription.StrokeDescription> {

    private fun buildPath(x1: Float, y1: Float, x2: Float, y2: Float): Path = Path().apply {
        val sx = x1.coerceAtLeast(1f)
        val sy = y1.coerceAtLeast(1f)
        val ex = x2.coerceAtLeast(1f)
        val ey = y2.coerceAtLeast(1f)
        moveTo(sx, sy)
        if (ex != sx || ey != sy) lineTo(ex, ey)
    }

    override fun createStroke(
        startX: Float,
        startY: Float,
        endX: Float,
        endY: Float,
        durationMs: Long,
        willContinue: Boolean,
    ): GestureDescription.StrokeDescription = GestureDescription.StrokeDescription(
        buildPath(startX, startY, endX, endY),
        0L,
        durationMs.coerceAtLeast(1L),
        willContinue,
    )

    override fun continueStroke(
        prev: GestureDescription.StrokeDescription,
        startX: Float,
        startY: Float,
        endX: Float,
        endY: Float,
        durationMs: Long,
        willContinue: Boolean,
    ): GestureDescription.StrokeDescription = prev.continueStroke(
        buildPath(startX, startY, endX, endY),
        0L,
        durationMs.coerceAtLeast(1L),
        willContinue,
    )

    override fun dispatch(
        strokes: List<GestureDescription.StrokeDescription>,
        onResult: (completed: Boolean) -> Unit,
    ): Boolean {
        val builder = GestureDescription.Builder()
        val limit = GestureDescription.getMaxStrokeCount().coerceAtMost(20)
        for (stroke in strokes.take(limit)) {
            builder.addStroke(stroke)
        }
        val desc = builder.build()
        return service.dispatchGesture(
            desc,
            object : AccessibilityService.GestureResultCallback() {
                override fun onCompleted(gestureDescription: GestureDescription?) {
                    onResult(true)
                }

                override fun onCancelled(gestureDescription: GestureDescription?) {
                    onResult(false)
                }
            },
            handler,
        )
    }
}
