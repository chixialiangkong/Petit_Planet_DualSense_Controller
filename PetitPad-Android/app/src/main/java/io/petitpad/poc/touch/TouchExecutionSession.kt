package io.petitpad.poc.touch

import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.input.Point
import io.petitpad.poc.mapping.LeftStickConfig
import io.petitpad.poc.mapping.MenuCursorAction
import io.petitpad.poc.mapping.MenuCursorController
import io.petitpad.poc.mapping.RightStickCameraConfig
import io.petitpad.poc.profile.AnchoredPoint
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.ScreenCoordMapper
import io.petitpad.poc.profile.ScreenPoint
import kotlin.math.hypot

data class TouchGeometryConfig(
    val leftCenterU: Float = 0.16f,
    val leftCenterV: Float = 0.74f,
    val leftRadiusFraction: Float = 0.13f,
    val leftDeadZone: Float = 0.12f,
    val leftSensitivity: Float = 1.0f,
    val maxOutput: Float = 1.0f,
    val rightDeadZone: Float = 0.15f,
    val rightSensX: Float = 1.0f,
    val rightSensY: Float = 1.0f,
    val invertRightY: Boolean = false,
    val responseCurve: Float = 1.0f,
    val leftStickAnchor: AnchoredPoint? = null,
    val minTapDwellMs: Long = 0L,
    val smoothMenuSwipe: Boolean = minTapDwellMs > 0L,
    val adaptiveHudPoints: Boolean = false,
    val mixedTouchMode: MixedTouchMode = MixedTouchMode.SAFE_SEPARATED,
    val recenterGapMs: Long = 0L,
    val stickEngageRampMs: Long = 0L,
)

/**
 * Layer 3 · Pure brand-free Touch Engine session.
 *
 * Boundary invariant:
 * - Does NOT import or know anything about controller brands, VID/PID, `GamepadButton`,
 *   `InputDevice`, `KeyEvent`, or specific game chord rules.
 *
 * Optimizations:
 * - Multi-touch isolation & retry-safe press/release slot synchronization (never desyncs on transient UP failure).
 * - Continuous left-stick stability: release hysteresis prevents deadzone-edge DOWN/UP chatter,
 *   midpoint interpolation smooths sudden 180-degree flicks, DPI-scaled micro-jitter deadband,
 *   and edge-safe radius clamping keeps touches clear of Android system back-swipe zones.
 * - Fast camera pan smoothness: direction-aware smart recenter lead (~1.6x runway), dt spike damping,
 *   and mild velocity smoothing.
 * - Optional minimum tap dwell (`minTapDwellMs`) so rapid taps reliably register in 60fps mobile games.
 * - Multi-waypoint ease-out menu scrolling for smooth, accurate list navigation.
 */
internal class TouchExecutionSession(
    private val geometry: TouchGeometryConfig,
    initialRect: ContentRect,
    private val clockMs: () -> Long,
    private val emitTouchFrame: (Frame) -> Boolean,
    private val isForegroundGameActive: () -> Boolean = { true },
    private val onMenuCursorChanged: (visible: Boolean, x: Float, y: Float) -> Unit = { _, _, _ -> },
) {
    var contentRect: ContentRect = initialRect
        private set

    private data class HeldActionTarget(
        val u: Float,
        val v: Float,
        val isUserCalibrated: Boolean,
        var retryAt: Long = 0L,
        var backoff: Long = 16L,
    )

    private data class PendingRelease(
        var retryAt: Long = 0L,
        var backoff: Long = 16L,
    )

    private val touchDispatcher = TouchEventDispatcher(
        clockMs = clockMs,
        maxPointers = 10,
        mixedTouchMode = geometry.mixedTouchMode,
        onAutoCancel = ::onDispatcherAutoCancelled,
        onBatchMoveRejected = ::onBatchMoveRejected,
        emit = { frame ->
            val isRelease = frame.phase == Phase.UP ||
                frame.phase == Phase.LEAVE ||
                frame.phase == Phase.CANCEL
            if (!isRelease && !isForegroundGameActive()) {
                false
            } else {
                emitTouchFrame(frame)
            }
        },
    )

    private var movement = buildMovement(initialRect)
    private var camera = buildCamera(initialRect)
    private val menuCursor = MenuCursorController(deadZone = geometry.leftDeadZone).apply {
        updateBounds(initialRect)
    }

    private val activeActionSlots = mutableSetOf<Int>()
    private val desiredActionSlots = linkedMapOf<Int, HeldActionTarget>()
    private val pendingActionReleases = linkedMapOf<Int, PendingRelease>()
    private val pendingTapReleases = linkedMapOf<Int, Long>()

    val activeTouchCount: Int get() = touchDispatcher.activePointerCount
    val isCameraTouching: Boolean get() = camera.active
    val hasPendingTaps: Boolean get() = pendingTapReleases.isNotEmpty()
    val hasPendingTouchWork: Boolean
        get() = pendingTapReleases.isNotEmpty() ||
            pendingActionReleases.isNotEmpty() ||
            hasActionRecoveryPending() ||
            movement.needsTick ||
            camera.active
    val menuCursorActive: Boolean get() = menuCursor.active
    val menuCursorX: Float get() = menuCursor.cursorX
    val menuCursorY: Float get() = menuCursor.cursorY

    fun metricsSnapshot(): LatencySnapshot = touchDispatcher.metrics.snapshot(touchDispatcher.activePointerCount)

    fun <T> runBatch(block: () -> T): T = touchDispatcher.runBatch(block)

    fun runBatchStatus(block: () -> Boolean): Boolean = touchDispatcher.runBatchStatus(block)

    fun updateContentRect(newRect: ContentRect): Boolean {
        if (newRect == contentRect) return true
        val ok = releaseAllTouches()
        contentRect = newRect
        movement = buildMovement(newRect)
        camera = buildCamera(newRect)
        menuCursor.updateBounds(newRect)
        return ok
    }

    fun updateMoveStick(x: Float, y: Float): Boolean = movement.update(x, y, clockMs())

    fun hasWorkDue(nowMs: Long): Boolean =
        pendingTapReleases.values.any { nowMs >= it } ||
            pendingActionReleases.values.any { nowMs >= it.retryAt } ||
            hasActionRecoveryDue(nowMs) ||
            camera.active ||
            movement.due(nowMs)

    fun nextWorkDelayMs(nowMs: Long, defaultIntervalMs: Long): Long {
        var nextAt = Long.MAX_VALUE
        val moveAt = movement.nextDueAtMs()
        if (moveAt < nextAt) nextAt = moveAt
        val camAt = camera.nextDueAtMs(nowMs, defaultIntervalMs)
        if (camAt < nextAt) nextAt = camAt
        for (dueAt in pendingTapReleases.values) {
            if (dueAt < nextAt) nextAt = dueAt
        }
        for (rel in pendingActionReleases.values) {
            if (rel.retryAt < nextAt) nextAt = rel.retryAt
        }
        for ((slotId, target) in desiredActionSlots) {
            if (!touchDispatcher.isSlotActive(slotId) && target.retryAt < nextAt) {
                nextAt = target.retryAt
            }
        }
        if (nextAt == Long.MAX_VALUE) return defaultIntervalMs.coerceIn(1L, 40L)
        return (nextAt - nowMs).coerceIn(1L, maxOf(defaultIntervalMs, 40L))
    }

    fun updateCameraStick(x: Float, y: Float, nowMs: Long): Boolean = camera.update(x, y, nowMs)

    fun stopCamera(nowMs: Long): Boolean = camera.stop(nowMs)

    fun stepCamera(nowMs: Long): Boolean = camera.step(nowMs)

    /**
     * Smoothly slides an already-held radial menu/wheel finger (e.g. Tool Wheel) outward from its
     * anchor point in the direction of normalized stick vector `(x, y)` so releasing selects that sector.
     */
    fun updateRadialSlot(
        slotId: Int,
        centerU: Float,
        centerV: Float,
        x: Float,
        y: Float,
        radiusFraction: Float = 0.14f,
        isUserCalibrated: Boolean = false,
    ): Boolean {
        if (slotId !in activeActionSlots || !touchDispatcher.isSlotActive(slotId)) return true
        val sx = if (x.isFinite()) x.coerceIn(-1f, 1f) else 0f
        val sy = if (y.isFinite()) y.coerceIn(-1f, 1f) else 0f
        val center = resolveHudPoint(centerU, centerV, isUserCalibrated)
        val r = hypot(sx, sy)
        val edgeMargin = ScreenCoordMapper.systemGestureEdgeMarginPx(contentRect)
        val target = if (r <= geometry.rightDeadZone) {
            Point(center.x, center.y)
        } else {
            val scale = ((r - geometry.rightDeadZone) / (1f - geometry.rightDeadZone).coerceAtLeast(0.05f)).coerceIn(0f, 1f)
            val maxR = minOf(contentRect.width, contentRect.height) * radiusFraction
            val nx = sx / r
            val ny = sy / r
            Point(
                (center.x + nx * maxR * scale).coerceIn(contentRect.left + edgeMargin, contentRect.right - edgeMargin),
                (center.y + ny * maxR * scale).coerceIn(contentRect.top + edgeMargin, contentRect.bottom - edgeMargin),
            )
        }
        return touchDispatcher.dispatchImmediate(TouchCommand.Move(slotId, target))
    }

    fun setActionSlot(
        slotId: Int,
        u: Float,
        v: Float,
        down: Boolean,
        isUserCalibrated: Boolean = false,
    ): Boolean {
        return if (down) {
            pendingActionReleases.remove(slotId)
            // If a timed tap is already holding this slot, promote smoothly to held without duplicate DOWN
            if (pendingTapReleases.remove(slotId) != null && touchDispatcher.isSlotActive(slotId)) {
                desiredActionSlots[slotId] = HeldActionTarget(u, v, isUserCalibrated)
                activeActionSlots.add(slotId)
                return true
            }
            if (slotId in activeActionSlots && touchDispatcher.isSlotActive(slotId)) {
                desiredActionSlots[slotId] = HeldActionTarget(u, v, isUserCalibrated)
                true
            } else {
                if (!isForegroundGameActive()) {
                    desiredActionSlots.remove(slotId)
                    return false
                }
                val p = resolveHudPoint(u, v, isUserCalibrated)
                val ok = touchDispatcher.dispatchImmediate(TouchCommand.Down(slotId, Point(p.x, p.y)))
                if (ok) {
                    desiredActionSlots[slotId] = HeldActionTarget(u, v, isUserCalibrated)
                    activeActionSlots.add(slotId)
                } else if (isForegroundGameActive()) {
                    desiredActionSlots[slotId] = HeldActionTarget(
                        u = u,
                        v = v,
                        isUserCalibrated = isUserCalibrated,
                        retryAt = clockMs() + 16L,
                        backoff = 32L,
                    )
                }
                ok
            }
        } else {
            desiredActionSlots.remove(slotId)
            pendingTapReleases.remove(slotId)
            if (slotId !in activeActionSlots && !touchDispatcher.isSlotActive(slotId)) {
                pendingActionReleases.remove(slotId)
                true
            } else {
                val ok = touchDispatcher.dispatchImmediate(TouchCommand.Up(slotId))
                // Only clear tracked slot when UP actually succeeded or dispatcher confirms slot is closed!
                if (ok || !touchDispatcher.isSlotActive(slotId)) {
                    activeActionSlots.remove(slotId)
                    pendingActionReleases.remove(slotId)
                } else {
                    pendingActionReleases[slotId] = PendingRelease(
                        retryAt = clockMs() + 16L,
                        backoff = 32L,
                    )
                }
                ok
            }
        }
    }

    fun tapActionSlot(
        slotId: Int,
        u: Float,
        v: Float,
        isUserCalibrated: Boolean = false,
    ): Boolean {
        // If this slot is held by a previous timed tap, close it cleanly BEFORE removing from
        // pendingTapReleases so a transient UP failure never leaks an orphan stuck finger!
        if (slotId in pendingTapReleases && touchDispatcher.isSlotActive(slotId)) {
            val closed = touchDispatcher.dispatchImmediate(TouchCommand.Up(slotId))
            if (!closed && touchDispatcher.isSlotActive(slotId)) return false
            pendingTapReleases.remove(slotId)
            activeActionSlots.remove(slotId)
        } else {
            pendingTapReleases.remove(slotId)
        }
        pendingActionReleases.remove(slotId)
        if (slotId in activeActionSlots && touchDispatcher.isSlotActive(slotId)) return true

        val p = resolveHudPoint(u, v, isUserCalibrated)
        if (geometry.minTapDwellMs > 0L) {
            val ok = touchDispatcher.dispatchImmediate(TouchCommand.Down(slotId, Point(p.x, p.y)))
            if (ok) {
                pendingTapReleases[slotId] = clockMs() + geometry.minTapDwellMs
            }
            return ok
        }

        touchDispatcher.enqueue(TouchCommand.Down(slotId, Point(p.x, p.y)))
        touchDispatcher.enqueue(TouchCommand.Up(slotId))
        return touchDispatcher.flush()
    }

    fun stepPendingWork(nowMs: Long): Boolean {
        if ((movement.needsTick || camera.active || desiredActionSlots.isNotEmpty() ||
                pendingTapReleases.isNotEmpty() || pendingActionReleases.isNotEmpty()) &&
            !isForegroundGameActive()
        ) {
            return releaseAllTouches()
        }
        return touchDispatcher.runBatchStatus {
            val tapsOk = stepPendingTaps(nowMs)
            val releasesOk = stepPendingActionReleases(nowMs)
            val recoveryOk = stepDesiredActionRecovery(nowMs)
            val stickOk = !movement.due(nowMs) || movement.step(nowMs)
            tapsOk && releasesOk && recoveryOk && stickOk
        }
    }

    /**
     * Releases any timed taps whose minimum dwell window has elapsed.
     */
    fun stepPendingTaps(nowMs: Long): Boolean {
        if (pendingTapReleases.isEmpty()) return true
        val due = pendingTapReleases.entries.filter { (_, dueMs) -> nowMs >= dueMs }.map { it.key }
        if (due.isEmpty()) return true
        var ok = true
        for (slotId in due) {
            if (!touchDispatcher.isSlotActive(slotId)) {
                pendingTapReleases.remove(slotId)
                continue
            }
            val released = touchDispatcher.dispatchImmediate(TouchCommand.Up(slotId))
            if (released || !touchDispatcher.isSlotActive(slotId)) {
                pendingTapReleases.remove(slotId)
            } else {
                ok = false
            }
        }
        return ok
    }

    private fun stepPendingActionReleases(nowMs: Long): Boolean {
        if (pendingActionReleases.isEmpty()) return true
        val due = pendingActionReleases.entries.filter { (_, rel) -> nowMs >= rel.retryAt }.map { it.key }
        if (due.isEmpty()) return true
        var ok = true
        for (slotId in due) {
            if (!touchDispatcher.isSlotActive(slotId)) {
                pendingActionReleases.remove(slotId)
                activeActionSlots.remove(slotId)
                continue
            }
            val released = touchDispatcher.dispatchImmediate(TouchCommand.Up(slotId))
            if (released || !touchDispatcher.isSlotActive(slotId)) {
                pendingActionReleases.remove(slotId)
                activeActionSlots.remove(slotId)
            } else {
                val entry = pendingActionReleases[slotId]
                if (entry != null) {
                    entry.retryAt = nowMs + entry.backoff
                    entry.backoff = (entry.backoff * 2L).coerceAtMost(160L)
                }
                ok = false
            }
        }
        return ok
    }

    private fun stepDesiredActionRecovery(nowMs: Long): Boolean {
        if (desiredActionSlots.isEmpty()) return true
        var ok = true
        for ((slotId, target) in desiredActionSlots.entries.toList()) {
            if (touchDispatcher.isSlotActive(slotId)) {
                activeActionSlots.add(slotId)
                continue
            }
            if (nowMs < target.retryAt) continue
            if (!isForegroundGameActive()) return false
            val p = resolveHudPoint(target.u, target.v, target.isUserCalibrated)
            val rearmed = touchDispatcher.dispatchImmediate(TouchCommand.Down(slotId, Point(p.x, p.y)))
            if (rearmed) {
                activeActionSlots.add(slotId)
                target.retryAt = 0L
                target.backoff = 16L
            } else {
                target.retryAt = nowMs + target.backoff
                target.backoff = (target.backoff * 2L).coerceAtMost(160L)
                ok = false
            }
        }
        return ok
    }

    private fun hasActionRecoveryPending(): Boolean =
        desiredActionSlots.keys.any { !touchDispatcher.isSlotActive(it) }

    private fun hasActionRecoveryDue(nowMs: Long): Boolean =
        desiredActionSlots.entries.any { (slotId, target) ->
            !touchDispatcher.isSlotActive(slotId) && nowMs >= target.retryAt
        }

    private fun onDispatcherAutoCancelled() {
        activeActionSlots.clear()
        pendingTapReleases.clear()
        pendingActionReleases.clear()
        // Mark surviving held actions (e.g., use_tool, interact, sprint) for immediate clean rebuild.
        for (target in desiredActionSlots.values) {
            target.retryAt = 0L
            target.backoff = 16L
        }
    }

    private fun onBatchMoveRejected(failedSlots: Set<Int>) {
        val now = clockMs()
        if (SLOT_LEFT_STICK in failedSlots) {
            movement.onBatchMoveRejected(now)
        }
        if (SLOT_RIGHT_CAMERA in failedSlots) {
            camera.onBatchMoveRejected(now)
        }
    }

    fun setMenuMode(active: Boolean, nowMs: Long): Boolean {
        return if (active) {
            if (!menuCursor.active) {
                menuCursor.toggle(contentRect, nowMs)
                notifyMenuCursor()
            }
            true
        } else {
            val wasActive = menuCursor.active
            menuCursor.reset()
            if (wasActive) notifyMenuCursor()
            releaseAllTouches()
        }
    }

    fun stepMenuMove(x: Float, y: Float, nowMs: Long): Boolean {
        val moved = menuCursor.stepLeftStick(x, y, nowMs)
        if (moved is MenuCursorAction.MoveCursor) {
            notifyMenuCursor()
        }
        return true
    }

    fun stepMenuSwipe(x: Float, y: Float, nowMs: Long): Boolean {
        val swipe = menuCursor.stepRightStickSwipe(x, y, nowMs)
        return if (swipe is MenuCursorAction.Swipe) {
            var ok = touchDispatcher.dispatchImmediate(TouchCommand.Down(SLOT_MENU_CURSOR, Point(swipe.fromX, swipe.fromY)))
            if (geometry.smoothMenuSwipe && swipe.waypoints.isNotEmpty()) {
                for (wp in swipe.waypoints) {
                    if (!touchDispatcher.dispatchImmediate(TouchCommand.Move(SLOT_MENU_CURSOR, Point(wp.x, wp.y), coalesceable = false))) {
                        ok = false
                    }
                }
            } else {
                if (!touchDispatcher.dispatchImmediate(TouchCommand.Move(SLOT_MENU_CURSOR, Point(swipe.toX, swipe.toY), coalesceable = false))) {
                    ok = false
                }
            }
            if (!touchDispatcher.dispatchImmediate(TouchCommand.Up(SLOT_MENU_CURSOR))) ok = false
            ok
        } else true
    }

    fun tapMenuConfirm(): Boolean {
        val tap = menuCursor.onConfirmPressed()
        return if (tap is MenuCursorAction.Tap) {
            if (geometry.minTapDwellMs > 0L) {
                if (SLOT_MENU_CURSOR in pendingTapReleases && touchDispatcher.isSlotActive(SLOT_MENU_CURSOR)) {
                    val closed = touchDispatcher.dispatchImmediate(TouchCommand.Up(SLOT_MENU_CURSOR))
                    if (!closed && touchDispatcher.isSlotActive(SLOT_MENU_CURSOR)) return false
                }
                pendingTapReleases.remove(SLOT_MENU_CURSOR)
                val ok = touchDispatcher.dispatchImmediate(TouchCommand.Down(SLOT_MENU_CURSOR, Point(tap.x, tap.y)))
                if (ok) pendingTapReleases[SLOT_MENU_CURSOR] = clockMs() + geometry.minTapDwellMs
                ok
            } else {
                touchDispatcher.enqueue(TouchCommand.Down(SLOT_MENU_CURSOR, Point(tap.x, tap.y)))
                touchDispatcher.enqueue(TouchCommand.Up(SLOT_MENU_CURSOR))
                touchDispatcher.flush()
            }
        } else true
    }

    fun cancelMenuMode(): Boolean {
        menuCursor.onCancelPressed()
        notifyMenuCursor()
        return releaseAllTouches()
    }

    fun releaseAllTouches(): Boolean {
        movement.reset()
        camera.reset()
        activeActionSlots.clear()
        desiredActionSlots.clear()
        pendingActionReleases.clear()
        pendingTapReleases.clear()
        return touchDispatcher.dispatchImmediate(TouchCommand.CancelAll)
    }

    fun resetMenuAndTouches(): Boolean {
        val wasMenu = menuCursor.active
        menuCursor.reset()
        if (wasMenu) notifyMenuCursor()
        return releaseAllTouches()
    }

    private fun resolveHudPoint(u: Float, v: Float, isUserCalibrated: Boolean = false) =
        if (geometry.adaptiveHudPoints && !isUserCalibrated) ScreenCoordMapper.resolveAdaptiveHudPoint(u, v, contentRect)
        else ScreenCoordMapper.toScreen(u, v, contentRect)

    private fun notifyMenuCursor() {
        onMenuCursorChanged(menuCursor.active, menuCursor.cursorX, menuCursor.cursorY)
    }

    private fun buildMovement(rect: ContentRect): LeftStickContact {
        val radiusPx = ScreenCoordMapper.circularStickRadiusPx(rect, geometry.leftRadiusFraction)
        val safeCenter = ScreenCoordMapper.stickCenter(
            geometry.leftCenterU, geometry.leftCenterV, geometry.leftRadiusFraction, rect, geometry.leftStickAnchor,
        )
        return LeftStickContact(
            LeftStickConfig(
                centerX = safeCenter.x,
                centerY = safeCenter.y,
                radius = radiusPx,
                deadZone = geometry.leftDeadZone,
                maxOutput = geometry.maxOutput,
                sensitivity = geometry.leftSensitivity,
                responseCurve = geometry.responseCurve,
            ),
            geometry.stickEngageRampMs, touchDispatcher, SLOT_LEFT_STICK,
        )
    }

    private fun buildCamera(rect: ContentRect): RightStickContact {
        val safe = ScreenCoordMapper.cameraSafeBounds(rect)
        val originX = safe.left + safe.width * 0.5f
        val originY = safe.top + safe.height * 0.5f
        val basePps = minOf(rect.width, rect.height) * 0.72f
        val minSeparationPx = (minOf(rect.width, rect.height) * 0.06f).coerceIn(48f, 96f)
        return RightStickContact(
            RightStickCameraConfig(
                originX = originX,
                originY = originY,
                boundLeft = safe.left,
                boundTop = safe.top,
                boundRight = safe.right,
                boundBottom = safe.bottom,
                basePixelsPerSecond = basePps,
                deadZone = geometry.rightDeadZone,
                sensitivityX = geometry.rightSensX,
                sensitivityY = geometry.rightSensY,
                responseCurve = geometry.responseCurve,
                invertY = geometry.invertRightY,
                smartRecenterLead = true,
                velocitySmoothing = 0.20f,
            ),
            geometry.recenterGapMs,
            touchDispatcher,
            SLOT_RIGHT_CAMERA,
            avoidActivePoint = { candidate ->
                val active = touchDispatcher.activePointsExcluding(SLOT_RIGHT_CAMERA)
                if (active.isEmpty()) {
                    candidate
                } else {
                    val shifted = ScreenCoordMapper.avoidActiveContacts(
                        candidate = ScreenPoint(candidate.x, candidate.y),
                        bounds = safe,
                        activePoints = active.map { ScreenPoint(it.x, it.y) },
                        minDistancePx = minSeparationPx,
                    )
                    Point(shifted.x, shifted.y)
                }
            },
        )
    }

    companion object {
        private const val SLOT_LEFT_STICK = -1
        private const val SLOT_RIGHT_CAMERA = -10
        private const val SLOT_MENU_CURSOR = -20
    }
}
