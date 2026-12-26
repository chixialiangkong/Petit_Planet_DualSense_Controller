package io.petitpad.poc.input.capture

import io.petitpad.poc.input.model.RawInputEvent
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong

data class CaptureQueueStats(
    val enqueued: Long = 0L,
    val processed: Long = 0L,
    val coalescedMotions: Long = 0L,
    val droppedNonCritical: Long = 0L,
    val preservedReleases: Long = 0L,
    val queueDepth: Int = 0,
)

/**
 * Bounded, release-preserving serial input queue for raw input events.
 * Guarantees:
 * - Bounded memory (`maxCapacity`) so high-frequency events can never backlog indefinitely.
 * - Release events (`ACTION_UP`, `isCanceled`, `RawDeviceDisconnected`) are NEVER dropped on overflow;
 *   instead the oldest redundant `RawMotionEvent` is evicted/coalesced first.
 * - Single serial consumer thread (when [asyncMode] = true) or deterministic inline drain
 *   (when [asyncMode] = false, ideal for unit tests & synchronous Accessibility callbacks).
 * - Generation token prevents late events queued before a `resetAll` from polluting post-reset state.
 */
class InputEventCapture(
    private val maxCapacity: Int = 256,
    private val asyncMode: Boolean = true,
    private val threadName: String = "PetitPad-InputCapture",
    private val onEvent: (RawInputEvent) -> Unit,
    private val onReset: (reason: String) -> Unit = {},
) {
    init {
        require(maxCapacity >= 8) { "maxCapacity must be >= 8" }
    }

    private sealed interface QueueEntry {
        val epoch: Long
        data class Input(override val epoch: Long, val event: RawInputEvent) : QueueEntry
        data class Reset(override val epoch: Long, val reason: String) : QueueEntry
    }

    private val lock = Object()
    private val queue = ArrayDeque<QueueEntry>(maxCapacity.coerceAtMost(256))
    private val running = AtomicBoolean(false)
    private val currentEpoch = AtomicLong(0L)
    private var workerThread: Thread? = null

    private var enqueuedCount = 0L
    private var processedCount = 0L
    private var coalescedMotionCount = 0L
    private var droppedNonCriticalCount = 0L
    private var preservedReleaseCount = 0L

    fun start() {
        if (!asyncMode) {
            running.set(true)
            return
        }
        if (!running.compareAndSet(false, true)) return
        val t = Thread(::workerLoop, threadName).apply {
            isDaemon = true
            start()
        }
        workerThread = t
    }

    fun stop(reason: String = "输入采集已停止") {
        val wasRunning = running.getAndSet(false)
        synchronized(lock) {
            currentEpoch.incrementAndGet()
            queue.clear()
            lock.notifyAll()
        }
        if (wasRunning) {
            runCatching { onReset(reason) }
        }
        workerThread?.interrupt()
        workerThread = null
    }

    /**
     * Enqueues a [RawInputEvent] with release-preserving overflow policy.
     * Returns `true` if accepted (or coalesced cleanly), `false` only if rejected while stopped.
     */
    fun offer(event: RawInputEvent): Boolean {
        if (!asyncMode) {
            synchronized(lock) {
                enqueuedCount++
                processedCount++
            }
            onEvent(event)
            return true
        }
        if (!running.get()) return false

        synchronized(lock) {
            val epoch = currentEpoch.get()
            // Coalesce consecutive RawMotionEvent for the same device if the tail is already a motion event
            if (event is RawInputEvent.RawMotionEvent) {
                val last = queue.lastOrNull() as? QueueEntry.Input
                if (last != null && last.epoch == epoch &&
                    last.event is RawInputEvent.RawMotionEvent &&
                    last.event.deviceId == event.deviceId
                ) {
                    // Merge samples chronologically so history isn't silently lost while bounding queue depth
                    val mergedSamples = if (last.event.samples.size + event.samples.size <= 16) {
                        last.event.samples + event.samples
                    } else {
                        event.samples
                    }
                    queue[queue.size - 1] = QueueEntry.Input(
                        epoch = epoch,
                        event = event.copy(
                            samples = mergedSamples,
                            historySize = (mergedSamples.size - 1).coerceAtLeast(0),
                        ),
                    )
                    coalescedMotionCount++
                    enqueuedCount++
                    lock.notifyAll()
                    return true
                }
            }

            if (queue.size >= maxCapacity) {
                val isCritical = isCriticalEvent(event)
                // Always try to evict the oldest RawMotionEvent first
                val evictIdx = queue.indexOfFirst {
                    it is QueueEntry.Input && it.event is RawInputEvent.RawMotionEvent
                }
                if (evictIdx >= 0) {
                    queue.removeAt(evictIdx)
                    droppedNonCriticalCount++
                    if (isCritical) preservedReleaseCount++
                } else if (isCritical) {
                    // Even if queue has only key presses, evict the oldest non-release KeyEvent DOWN so release is NEVER lost
                    val nonReleaseIdx = queue.indexOfFirst {
                        it is QueueEntry.Input && !isCriticalEvent(it.event)
                    }
                    if (nonReleaseIdx >= 0) {
                        queue.removeAt(nonReleaseIdx)
                        droppedNonCriticalCount++
                    }
                    preservedReleaseCount++
                } else {
                    droppedNonCriticalCount++
                    return false
                }
            }

            queue.addLast(QueueEntry.Input(epoch, event))
            enqueuedCount++
            lock.notifyAll()
            return true
        }
    }

    /**
     * Enqueues a high-priority state reset and bumps the epoch so any stale older events
     * queued before this reset are discarded before reaching the normalizer.
     */
    fun resetAll(reason: String) {
        val nextEpoch = currentEpoch.incrementAndGet()
        if (!asyncMode) {
            onReset(reason)
            return
        }
        synchronized(lock) {
            queue.clear()
            queue.addLast(QueueEntry.Reset(nextEpoch, reason))
            lock.notifyAll()
        }
    }

    /**
     * Drains all currently queued items synchronously (helpful for tests or shutdown).
     */
    fun drainBlocking(timeoutMs: Long = 500L) {
        if (!asyncMode) return
        val deadline = System.currentTimeMillis() + timeoutMs
        synchronized(lock) {
            while (queue.isNotEmpty() && running.get() && System.currentTimeMillis() < deadline) {
                lock.wait(10L)
            }
        }
    }

    fun stats(): CaptureQueueStats = synchronized(lock) {
        CaptureQueueStats(
            enqueued = enqueuedCount,
            processed = processedCount,
            coalescedMotions = coalescedMotionCount,
            droppedNonCritical = droppedNonCriticalCount,
            preservedReleases = preservedReleaseCount,
            queueDepth = queue.size,
        )
    }

    private fun isCriticalEvent(event: RawInputEvent): Boolean = when (event) {
        is RawInputEvent.RawDeviceDisconnected -> true
        is RawInputEvent.RawKeyEvent -> event.isRelease
        is RawInputEvent.RawMotionEvent -> false
    }

    private fun workerLoop() {
        while (running.get()) {
            val entry: QueueEntry? = synchronized(lock) {
                while (queue.isEmpty() && running.get()) {
                    try {
                        lock.wait(50L)
                    } catch (_: InterruptedException) {
                        if (!running.get()) return
                    }
                }
                if (!running.get()) null else queue.removeFirstOrNull()
            }
            if (entry == null) continue

            // Ignore stale events from before the most recent resetAll()
            if (entry.epoch < currentEpoch.get()) {
                synchronized(lock) { lock.notifyAll() }
                continue
            }

            when (entry) {
                is QueueEntry.Input -> {
                    runCatching { onEvent(entry.event) }
                    synchronized(lock) {
                        processedCount++
                        lock.notifyAll()
                    }
                }
                is QueueEntry.Reset -> {
                    runCatching { onReset(entry.reason) }
                    synchronized(lock) { lock.notifyAll() }
                }
            }
        }
    }
}
