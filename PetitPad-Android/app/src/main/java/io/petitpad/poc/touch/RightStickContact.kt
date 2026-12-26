package io.petitpad.poc.touch

import io.petitpad.poc.input.Point
import io.petitpad.poc.mapping.CameraTouchAction
import io.petitpad.poc.mapping.Point2F
import io.petitpad.poc.mapping.RightStickCameraConfig
import io.petitpad.poc.mapping.RightStickCameraProcessor
import kotlin.math.hypot

/** Input reports latch velocity. Only the frame clock advances a held relative swipe. */
internal class RightStickContact(
    config: RightStickCameraConfig,
    private val gapMs: Long,
    private val dispatcher: TouchEventDispatcher,
    private val slot: Int,
    private val avoidActivePoint: (Point) -> Point = { it },
) {
    private val processor = RightStickCameraProcessor(config)
    private val deadZone = config.deadZone
    private var x = 0f
    private var y = 0f
    private var lastSent: Point2F? = null
    private var previousSent: Point2F? = null
    private var restartAt = 0L
    private var neutralUntil: Long? = null
    private var releasing = false
    private var retryAt = 0L
    private var backoff = 16L
    private var lastInputAt = Long.MIN_VALUE
    private var firstFrameAt: Long? = null

    val active get() = x != 0f || y != 0f || releasing

    fun nextDueAtMs(now: Long, defaultIntervalMs: Long): Long {
        if (!active) return Long.MAX_VALUE
        if (now < retryAt) return retryAt
        if (releasing) return 0L
        if (restartAt > 0L) return restartAt
        neutralUntil?.let { return it }
        return now + defaultIntervalMs
    }

    fun onBatchMoveRejected(now: Long) {
        val prev = previousSent
        lastSent = prev
        if (prev != null) {
            processor.resumeAt(prev, now)
        }
        failed(now)
    }

    fun reset() {
        x = 0f
        y = 0f
        lastInputAt = Long.MIN_VALUE
        firstFrameAt = null
        neutralUntil = null
        releasing = false
        retryAt = 0L
        restartAt = 0L
        backoff = 16L
        lastSent = null
        previousSent = null
        processor.reset()
    }

    fun update(rawX: Float, rawY: Float, now: Long): Boolean {
        if (now < lastInputAt) return true
        lastInputAt = now
        val sx = if (rawX.isFinite()) rawX.coerceIn(-1f, 1f) else 0f
        val sy = if (rawY.isFinite()) rawY.coerceIn(-1f, 1f) else 0f
        val r = hypot(sx, sy)
        if (r <= deadZone || r <= 1e-6f) {
            // Stop integrating immediately. Brief threshold noise should not produce tap spam.
            if (r > deadZone * .8f && processor.isTouching && !releasing) {
                if (neutralUntil == null) neutralUntil = now + 48L
                return true
            }
            if (!active) return true
            // A press and return may both arrive before the next display tick. Integrate
            // only that short first interval, never add momentum after a normal release.
            val flick = firstFrameAt?.let { now - it in 1L..16L } == true && neutralUntil == null
            val moved = !flick || step(now)
            return stop(now) && moved
        }
        if (deadZone > 0f && (neutralUntil != null || !active) &&
            r < deadZone + minOf(.003f, (1f - deadZone) * .05f)) return true
        if (neutralUntil != null) lastSent?.let { processor.resumeAt(it, now) }
        neutralUntil = null
        x = sx
        y = sy
        return if (!processor.isTouching && !releasing && restartAt == 0L) step(now) else true
    }

    fun stop(now: Long): Boolean {
        x = 0f
        y = 0f
        neutralUntil = null
        restartAt = 0L
        if (releasing && now < retryAt) return true
        return lift(now)
    }

    private fun lift(now: Long): Boolean {
        processor.reset()
        firstFrameAt = null
        lastSent = null
        if (dispatcher.isSlotActive(slot) && !dispatcher.dispatchImmediate(TouchCommand.Up(slot))) {
            releasing = true
            return failed(now)
        }
        releasing = false
        backoff = 16L
        retryAt = 0L
        if (active) restartAt = now + gapMs
        return true
    }

    private fun failed(now: Long): Boolean {
        retryAt = now + backoff
        backoff = (backoff * 2).coerceAtMost(160L)
        return false
    }

    fun step(now: Long): Boolean {
        if (!active || now < retryAt) return true
        if (releasing && !lift(now)) return false
        if (!active || now < restartAt) return true
        neutralUntil?.let { return if (now >= it) stop(now) else true }
        if (processor.isTouching && !dispatcher.isSlotActive(slot)) processor.reset()
        restartAt = 0L
        when (val action = processor.step(x, y, now)) {
            CameraTouchAction.Idle -> return true
            CameraTouchAction.Release -> return stop(now)
            is CameraTouchAction.Start -> {
                val rawPoint = Point(action.point.x, action.point.y)
                val safePoint = avoidActivePoint(rawPoint)
                val p = Point2F(safePoint.x, safePoint.y)
                if (safePoint != rawPoint) {
                    processor.resumeAt(p, now)
                }
                if (!dispatcher.dispatchImmediate(TouchCommand.Down(slot, safePoint, relativeMotion = true))) {
                    processor.reset()
                    return failed(now)
                }
                previousSent = null
                lastSent = p
                firstFrameAt = now
            }
            is CameraTouchAction.Move -> {
                firstFrameAt = null
                val p = action.point
                val prev = lastSent
                if (!dispatcher.dispatchImmediate(TouchCommand.Move(slot, Point(p.x, p.y)))) {
                    prev?.let { processor.resumeAt(it, now) }
                    return failed(now)
                }
                previousSent = prev
                lastSent = p
            }
            is CameraTouchAction.Recenter -> {
                // Never drag back to the new origin. A fresh start samples the latest heading
                // and restarts the integration clock after the lift, including a delayed tick.
                if (!lift(now)) return false
                return if (gapMs > 0L) true else step(now)
            }
        }
        backoff = 16L
        retryAt = 0L
        return true
    }
}
