package io.petitpad.poc.touch

import io.petitpad.poc.input.Contact
import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.input.Point
import kotlin.math.ceil

enum class RefreshRateOption(val hz: Int, val intervalMs: Long) {
    HZ_60(60, 16L),
    HZ_90(90, 11L),
    HZ_120(120, 8L),
}

enum class MixedTouchMode(val title: String, val description: String) {
    SAFE_SEPARATED(
        "兼容分离模式",
        "检测到实体手指接触菜单或发生系统取消时，自动收尾当前模拟触点并在手柄操作恢复后重建，降低卡键风险。",
    ),
    DIRECT(
        "直接叠加模式",
        "直接维持手柄模拟触点流，适合纯手柄游玩；与实体手指同时操作时部分系统可能互相取消手势。",
    ),
}

data class LatencySnapshot(
    val sampleCount: Int = 0,
    val avgMs: Double = 0.0,
    val p95Ms: Double = 0.0,
    val p99Ms: Double = 0.0,
    val maxMs: Double = 0.0,
    val coalescedMoves: Long = 0L,
    val droppedEvents: Long = 0L,
    val activePointers: Int = 0,
    val injectSuccessCount: Long = 0L,
    val injectFailureCount: Long = 0L,
)

class LatencyTracker(private val capacity: Int = 512) {
    private val samplesUs = LongArray(capacity)
    private var count = 0
    private var cursor = 0
    private var coalescedMoves = 0L
    private var droppedEvents = 0L
    private var injectSuccessCount = 0L
    private var injectFailureCount = 0L

    @Synchronized
    fun recordProcessingUs(durationUs: Long) {
        samplesUs[cursor] = durationUs.coerceAtLeast(0L)
        cursor = (cursor + 1) % capacity
        if (count < capacity) count++
    }

    @Synchronized
    fun recordCoalescedMove() {
        coalescedMoves++
    }

    @Synchronized
    fun recordDrop() {
        droppedEvents++
    }

    @Synchronized
    fun recordInjectResult(success: Boolean) {
        if (success) injectSuccessCount++ else injectFailureCount++
    }

    @Synchronized
    fun snapshot(activePointers: Int): LatencySnapshot {
        if (count == 0) {
            return LatencySnapshot(
                coalescedMoves = coalescedMoves,
                droppedEvents = droppedEvents,
                activePointers = activePointers,
                injectSuccessCount = injectSuccessCount,
                injectFailureCount = injectFailureCount,
            )
        }
        val copy = samplesUs.copyOf(count).also { it.sort() }
        var sum = 0L
        for (v in copy) sum += v
        val avgMs = (sum.toDouble() / count) / 1000.0
        val p95Idx = (ceil(count * 0.95).toInt() - 1).coerceIn(0, count - 1)
        val p99Idx = (ceil(count * 0.99).toInt() - 1).coerceIn(0, count - 1)
        return LatencySnapshot(
            sampleCount = count,
            avgMs = avgMs,
            p95Ms = copy[p95Idx] / 1000.0,
            p99Ms = copy[p99Idx] / 1000.0,
            maxMs = copy[count - 1] / 1000.0,
            coalescedMoves = coalescedMoves,
            droppedEvents = droppedEvents,
            activePointers = activePointers,
            injectSuccessCount = injectSuccessCount,
            injectFailureCount = injectFailureCount,
        )
    }

    @Synchronized
    fun reset() {
        count = 0
        cursor = 0
        coalescedMoves = 0L
        droppedEvents = 0L
        injectSuccessCount = 0L
        injectFailureCount = 0L
    }
}

/**
 * Dedicated PointerAllocator separating logical slot IDs, Android pointer IDs, and pointer indices.
 * Guarantees:
 * - No duplicate DOWN for an already-active slot
 * - No invalid UP for an inactive slot
 * - No premature pointer ID reuse (ID is freed only after release succeeds; round-robin avoids immediate thrash)
 * - Supports >= 5 concurrent touches (up to maxPointers, default 10)
 */
internal class PointerAllocator(private val maxPointers: Int = 10) {
    init {
        require(maxPointers in 5..16) { "maxPointers must be between 5 and 16" }
    }

    private val activeSlots = linkedMapOf<Int, Contact>()
    private var nextCandidateId = 0
    private var lastReleasedId = -1

    val activeCount: Int get() = activeSlots.size
    fun position(slot: Int): Point? = activeSlots[slot]?.position
    fun isActive(slot: Int): Boolean = slot in activeSlots
    fun snapshot(): List<Contact> = activeSlots.values.toList()
    fun indexOf(slot: Int): Int = activeSlots.keys.indexOf(slot)
    fun activePointsExcluding(excludedSlot: Int): List<Point> =
        activeSlots.entries.mapNotNull { (slot, contact) ->
            if (slot == excludedSlot) null else contact.position
        }

    fun allocate(slot: Int, position: Point): Pair<Contact, Int>? {
        if (slot in activeSlots || activeSlots.size >= maxPointers) return null
        if (!position.x.isFinite() || !position.y.isFinite()) return null
        val id = findFreeId() ?: return null
        val contact = Contact(id, position)
        activeSlots[slot] = contact
        return contact to (activeSlots.size - 1)
    }

    fun move(slot: Int, position: Point): Boolean {
        val current = activeSlots[slot] ?: return false
        if (!position.x.isFinite() || !position.y.isFinite()) return false
        activeSlots[slot] = current.copy(position = position)
        return true
    }

    fun release(slot: Int): Int? {
        val index = indexOf(slot)
        if (index < 0) return null
        return index
    }

    fun commitRelease(slot: Int) {
        activeSlots.remove(slot)?.let { lastReleasedId = it.id }
    }

    fun clearAll() {
        activeSlots.clear()
        lastReleasedId = -1
    }

    /**
     * Keeps pointer IDs strictly within `0 until maxPointers` (matching physical 10-finger
     * Android touchscreens and Unity/mobile engine pointer tables) while rotating round-robin
     * and avoiding immediate reuse of the most recently released ID when another ID is free.
     */
    private fun findFreeId(): Int? {
        var fallback: Int? = null
        for (offset in 0 until maxPointers) {
            val candidate = (nextCandidateId + offset) % maxPointers
            if (activeSlots.values.none { it.id == candidate }) {
                if (candidate == lastReleasedId && activeSlots.size < maxPointers - 1) {
                    if (fallback == null) fallback = candidate
                    continue
                }
                nextCandidateId = (candidate + 1) % maxPointers
                return candidate
            }
        }
        return fallback?.also { nextCandidateId = (it + 1) % maxPointers }
    }
}

internal sealed interface TouchCommand {
    data class Down(
        val slot: Int,
        val position: Point,
        val dragThresholdPx: Float = 0f,
        val relativeMotion: Boolean = false,
    ) : TouchCommand
    data class Move(
        val slot: Int,
        val position: Point,
        val coalesceable: Boolean = true,
    ) : TouchCommand
    data class Up(val slot: Int) : TouchCommand
    data object CancelAll : TouchCommand
}

/**
 * Unified touch backend abstraction shared across mapping runtime, tests, and diagnostics.
 */
interface TouchBackend {
    fun down(pointerId: Int, x: Float, y: Float): Boolean
    fun move(pointerId: Int, x: Float, y: Float): Boolean
    fun up(pointerId: Int): Boolean
    fun cancelAll(): Boolean
    fun isAvailable(): Boolean
}

internal class DispatcherTouchBackend(
    private val dispatcher: TouchEventDispatcher,
    private val available: () -> Boolean = { true },
) : TouchBackend {
    override fun down(pointerId: Int, x: Float, y: Float): Boolean =
        isAvailable() && dispatcher.dispatchImmediate(TouchCommand.Down(pointerId, Point(x, y)))

    override fun move(pointerId: Int, x: Float, y: Float): Boolean =
        isAvailable() && dispatcher.dispatchImmediate(TouchCommand.Move(pointerId, Point(x, y)))

    override fun up(pointerId: Int): Boolean =
        dispatcher.dispatchImmediate(TouchCommand.Up(pointerId))

    override fun cancelAll(): Boolean =
        dispatcher.dispatchImmediate(TouchCommand.CancelAll)

    override fun isAvailable(): Boolean = available()
}

/**
 * Serial multi-touch engine with strict Android MotionEvent lifecycle invariants:
 * - First touch -> ACTION_DOWN (fixed gesture downTime)
 * - Additional touches -> ACTION_POINTER_DOWN (with pointer index)
 * - Moves -> ACTION_MOVE (retains all active pointers; safe pending MOVE coalescing per slot)
 * - Non-last release -> ACTION_POINTER_UP (with releasing pointer index)
 * - Last release -> ACTION_UP
 * - Abnormal termination -> ACTION_CANCEL (retains state on failed dispatch for safe retry)
 */
internal class TouchEventDispatcher(
    private val clockMs: () -> Long,
    private val nanoClock: () -> Long = System::nanoTime,
    private val maxPointers: Int = 10,
    private val mixedTouchMode: MixedTouchMode = MixedTouchMode.SAFE_SEPARATED,
    private val onAutoCancel: () -> Unit = {},
    private val onBatchMoveRejected: (Set<Int>) -> Unit = {},
    private val emit: (Frame) -> Boolean,
) {
    private val allocator = PointerAllocator(maxPointers)
    private val pendingQueue = ArrayDeque<TouchCommand>()
    private var gestureDownTimeMs: Long = 0L
    private var lastEmittedTimeMs: Long = 0L
    private var lastStreamTimeMs: Long = Long.MIN_VALUE
    private var consecutiveEmitFailures: Int = 0
    private var batchDepth: Int = 0
    private var batchHadFlushFailure: Boolean = false
    val metrics = LatencyTracker()

    val activePointerCount: Int get() = allocator.activeCount

    @Synchronized
    fun isSlotActive(slot: Int): Boolean = allocator.isActive(slot)

    @Synchronized
    fun activePointsExcluding(excludedSlot: Int): List<Point> =
        allocator.activePointsExcluding(excludedSlot)

    @Synchronized
    fun activeSlotsSnapshot(): Set<Int> =
        allocator.snapshot().map { it.id }.toSet()

    /**
     * Groups multi-pointer updates produced in a single runtime tick or input burst so consecutive
     * coalesceable [TouchCommand.Move] commands across multiple slots merge into ONE atomic
     * multi-pointer `ACTION_MOVE` frame while preserving strict ordering for every `DOWN`/`UP`/`CANCEL`.
     */
    @Synchronized
    fun <T> runBatch(block: () -> T): T {
        batchDepth++
        try {
            return block()
        } finally {
            batchDepth--
            if (batchDepth == 0) {
                if (pendingQueue.isNotEmpty() && !flush()) {
                    batchHadFlushFailure = true
                }
                batchHadFlushFailure = false
            }
        }
    }

    @Synchronized
    fun runBatchStatus(block: () -> Boolean): Boolean {
        batchDepth++
        var result = false
        var flushOk = true
        var hadFailure = false
        try {
            result = block()
        } finally {
            batchDepth--
            if (batchDepth == 0) {
                flushOk = if (pendingQueue.isNotEmpty()) flush() else true
                hadFailure = batchHadFlushFailure
                batchHadFlushFailure = false
            }
        }
        return result && flushOk && !hadFailure
    }

    /**
     * Enqueues a command. Only coalesces consecutive pending coalesceable MOVE commands for the
     * same slot; DOWN, UP, CANCEL, and non-coalesceable waypoint MOVEs are never dropped or merged.
     */
    @Synchronized
    fun enqueue(command: TouchCommand) {
        if (command is TouchCommand.Move && command.coalesceable) {
            val lastIdx = pendingQueue.indexOfLast {
                it is TouchCommand.Move && it.coalesceable && it.slot == command.slot
            }
            if (lastIdx >= 0) {
                val canCoalesce = (lastIdx + 1 until pendingQueue.size).all {
                    val item = pendingQueue[it]
                    item is TouchCommand.Move && (item.coalesceable || item.slot != command.slot)
                }
                if (canCoalesce) {
                    pendingQueue[lastIdx] = command
                    metrics.recordCoalescedMove()
                    return
                }
            }
        }
        pendingQueue.addLast(command)
    }

    @Synchronized
    fun flush(): Boolean {
        var ok = true
        while (pendingQueue.isNotEmpty()) {
            val head = pendingQueue.first()
            if (head is TouchCommand.Move && head.coalesceable) {
                val startNs = nanoClock()
                val dispatched = applyCoalescedMoves()
                val elapsedUs = (nanoClock() - startNs) / 1000L
                metrics.recordProcessingUs(elapsedUs)
                metrics.recordInjectResult(dispatched)
                if (!dispatched) {
                    metrics.recordDrop()
                    ok = false
                }
                continue
            }
            val cmd = pendingQueue.removeFirst()
            val startNs = nanoClock()
            val dispatched = applyNow(cmd)
            val elapsedUs = (nanoClock() - startNs) / 1000L
            metrics.recordProcessingUs(elapsedUs)
            metrics.recordInjectResult(dispatched)
            if (!dispatched) {
                metrics.recordDrop()
                ok = false
                // If an atomic tap's DOWN never landed, drop its paired immediate UP so it does
                // not double-count failures and falsely trigger SAFE_SEPARATED CANCEL on other fingers.
                if (cmd is TouchCommand.Down) {
                    val next = pendingQueue.firstOrNull()
                    if (next is TouchCommand.Up && next.slot == cmd.slot) {
                        pendingQueue.removeFirst()
                    }
                }
            }
        }
        return ok
    }

    @Synchronized
    fun dispatchImmediate(command: TouchCommand): Boolean {
        if (batchDepth > 0) {
            if (command is TouchCommand.Move && command.coalesceable) {
                if (!allocator.isActive(command.slot) || !command.position.x.isFinite() || !command.position.y.isFinite()) {
                    return false
                }
                enqueue(command)
                return true
            }
            if (pendingQueue.isNotEmpty() && !flush()) {
                batchHadFlushFailure = true
            }
            val startNs = nanoClock()
            val dispatched = applyNow(command)
            val elapsedUs = (nanoClock() - startNs) / 1000L
            metrics.recordProcessingUs(elapsedUs)
            metrics.recordInjectResult(dispatched)
            if (!dispatched) {
                metrics.recordDrop()
            }
            return dispatched
        }
        enqueue(command)
        return flush()
    }

    /**
     * Guarantees strictly increasing Android MotionEvent timestamps both within a gesture AND
     * across consecutive gestures so JOIN / MOVE / LEAVE / UP / CANCEL / re-DOWN never collide
     * on the same millisecond or move backward in time.
     */
    private fun nextGestureDownTime(): Long {
        val rawNow = clockMs().coerceAtLeast(0L)
        return if (lastStreamTimeMs != Long.MIN_VALUE && rawNow <= lastStreamTimeMs) {
            lastStreamTimeMs + 1L
        } else {
            rawNow
        }
    }

    private fun nextEventTime(): Long {
        val rawNow = clockMs()
        val floor = maxOf(gestureDownTimeMs, lastEmittedTimeMs, lastStreamTimeMs)
        return if (rawNow <= floor) floor + 1L else rawNow
    }

    private fun applyCoalescedMoves(): Boolean {
        val merged = linkedMapOf<Int, Point>()
        var pulled = 0
        while (pendingQueue.isNotEmpty()) {
            val next = pendingQueue.first()
            if (next !is TouchCommand.Move || !next.coalesceable) break
            pendingQueue.removeFirst()
            pulled++
            merged[next.slot] = next.position
        }
        if (pulled > 1) {
            repeat(pulled - 1) { metrics.recordCoalescedMove() }
        }
        val beforePositions = linkedMapOf<Int, Point>()
        for ((slot, position) in merged) {
            val prev = allocator.position(slot) ?: continue
            if (!position.x.isFinite() || !position.y.isFinite()) continue
            if (allocator.move(slot, position)) {
                beforePositions[slot] = prev
            }
        }
        if (beforePositions.isEmpty()) return false
        val now = nextEventTime()
        val sent = emit(Frame(gestureDownTimeMs, now, Phase.MOVE, 0, allocator.snapshot()))
        if (!sent) {
            for ((slot, prev) in beforePositions) {
                allocator.move(slot, prev)
            }
            onBatchMoveRejected(beforePositions.keys.toSet())
            handleDispatchFailure()
        } else {
            lastEmittedTimeMs = now
            lastStreamTimeMs = now
            consecutiveEmitFailures = 0
        }
        return sent
    }

    private fun applyNow(command: TouchCommand): Boolean {
        return when (command) {
            is TouchCommand.Down -> {
                if (allocator.isActive(command.slot)) return false // Prevent duplicate DOWN
                val wasEmpty = allocator.activeCount == 0
                val allocated = allocator.allocate(command.slot, command.position) ?: return false
                val now = if (wasEmpty) nextGestureDownTime() else nextEventTime()
                val downTime = if (wasEmpty) now else gestureDownTimeMs
                val phase = if (wasEmpty) Phase.DOWN else Phase.JOIN
                val sent = emit(
                    Frame(
                        downTime,
                        now,
                        phase,
                        allocated.second,
                        allocator.snapshot(),
                        command.dragThresholdPx,
                        command.relativeMotion,
                    ),
                )
                if (!sent) {
                    allocator.commitRelease(command.slot)
                    handleDispatchFailure()
                } else {
                    if (wasEmpty) gestureDownTimeMs = downTime
                    lastEmittedTimeMs = now
                    lastStreamTimeMs = now
                    consecutiveEmitFailures = 0
                }
                sent
            }
            is TouchCommand.Move -> {
                val before = allocator.position(command.slot) ?: return false
                if (!allocator.move(command.slot, command.position)) return false
                val now = nextEventTime()
                val sent = emit(Frame(gestureDownTimeMs, now, Phase.MOVE, 0, allocator.snapshot()))
                if (!sent) {
                    // A subsequent multi-touch frame must not replay a rejected displacement.
                    allocator.move(command.slot, before)
                    handleDispatchFailure()
                } else {
                    lastEmittedTimeMs = now
                    lastStreamTimeMs = now
                    consecutiveEmitFailures = 0
                }
                sent
            }
            is TouchCommand.Up -> {
                val index = allocator.release(command.slot) ?: return false // Prevent invalid UP
                val phase = if (allocator.activeCount == 1) Phase.UP else Phase.LEAVE
                val now = nextEventTime()
                val sent = emit(Frame(gestureDownTimeMs, now, phase, index, allocator.snapshot()))
                if (sent) {
                    allocator.commitRelease(command.slot)
                    lastStreamTimeMs = now
                    consecutiveEmitFailures = 0
                    if (allocator.activeCount == 0) {
                        gestureDownTimeMs = 0L
                        lastEmittedTimeMs = 0L
                    } else {
                        lastEmittedTimeMs = now
                    }
                } else {
                    handleDispatchFailure()
                }
                sent
            }
            TouchCommand.CancelAll -> {
                if (allocator.activeCount == 0) return true
                val now = nextEventTime()
                val sent = emit(Frame(gestureDownTimeMs, now, Phase.CANCEL, 0, allocator.snapshot()))
                if (sent) {
                    allocator.clearAll()
                    gestureDownTimeMs = 0L
                    lastEmittedTimeMs = 0L
                    lastStreamTimeMs = now
                    consecutiveEmitFailures = 0
                }
                sent
            }
        }
    }

    /**
     * In [MixedTouchMode.SAFE_SEPARATED], consecutive injection rejections (e.g., real finger colliding
     * with injected pointer stream) trigger a clean CANCEL recovery once threshold is reached so
     * subsequent gamepad touches rebuild cleanly instead of stalling.
     */
    private fun handleDispatchFailure() {
        consecutiveEmitFailures++
        if (mixedTouchMode == MixedTouchMode.SAFE_SEPARATED &&
            consecutiveEmitFailures >= 3 &&
            allocator.activeCount > 0
        ) {
            consecutiveEmitFailures = 0
            val now = nextEventTime()
            val cancelled = emit(Frame(gestureDownTimeMs, now, Phase.CANCEL, 0, allocator.snapshot()))
            if (cancelled) {
                allocator.clearAll()
                gestureDownTimeMs = 0L
                lastEmittedTimeMs = 0L
                lastStreamTimeMs = now
                onAutoCancel()
            }
        }
    }
}
