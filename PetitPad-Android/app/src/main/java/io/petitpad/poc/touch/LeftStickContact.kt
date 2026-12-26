package io.petitpad.poc.touch

import io.petitpad.poc.input.Point
import io.petitpad.poc.mapping.LeftStickConfig
import io.petitpad.poc.mapping.LeftStickProcessor
import kotlin.math.hypot

/** A held stick may stop producing samples. Advance launch, settling and recovery on the runtime clock. */
internal class LeftStickContact(
    private val config: LeftStickConfig,
    private val rampMs: Long,
    private val dispatcher: TouchEventDispatcher,
    private val slot: Int,
) {
    private val processor = LeftStickProcessor(config)
    private val center = Point(config.centerX, config.centerY)
    private val launchRadius = maxOf(22f, config.radius * 0.22f).coerceAtMost(config.radius)
    private val jitter = (config.radius * 0.008f).coerceIn(0.6f, 2.5f)
    private var desired: Point? = null
    private var launch = center
    private var sent: Point? = null
    private var previousSent: Point? = null
    private var launchAt: Long? = null
    private var settleAt: Long? = null
    private var releaseAt: Long? = null
    private var refreshAt = Long.MAX_VALUE
    private var retryAt: Long? = null
    private var backoff = 16L

    val needsTick get() = desired != null || retryAt != null

    fun due(now: Long): Boolean {
        if (!needsTick) return false
        if (releaseAt?.let { now >= it } == true) return true
        retryAt?.let { return now >= it }
        return !dispatcher.isSlotActive(slot) || now >= refreshAt ||
            launchAt?.let { now >= it } == true || settleAt?.let { now >= it } == true
    }

    fun nextDueAtMs(): Long {
        if (!needsTick) return Long.MAX_VALUE
        val rel = releaseAt ?: Long.MAX_VALUE
        retryAt?.let { return minOf(rel, it) }
        if (!dispatcher.isSlotActive(slot)) return 0L
        return minOf(
            rel,
            launchAt ?: Long.MAX_VALUE,
            settleAt ?: Long.MAX_VALUE,
            refreshAt,
        )
    }

    fun onBatchMoveRejected(now: Long) {
        sent = previousSent
        failed(now)
    }

    fun reset() {
        desired = null
        sent = null
        previousSent = null
        launchAt = null
        settleAt = null
        releaseAt = null
        refreshAt = Long.MAX_VALUE
        retryAt = null
        backoff = 16L
    }

    fun update(rawX: Float, rawY: Float, now: Long): Boolean {
        val x = if (rawX.isFinite()) rawX.coerceIn(-1f, 1f) else 0f
        val y = if (rawY.isFinite()) rawY.coerceIn(-1f, 1f) else 0f
        val mapped = processor.map(x, y)
        val length = hypot(x, y)
        if (!mapped.active) {
            if (desired == null) return if (due(now)) step(now) else true
            if (length <= config.deadZone * 0.78f || config.deadZone <= 0.02f) return release(now)
            // Stop moving immediately, but briefly keep the finger down across threshold noise.
            if (releaseAt == null) releaseAt = now + 48L
            desired = center
            launch = center
            launchAt = null
            settleAt = null
            if (!dispatcher.isSlotActive(slot)) return release(now)
            return step(now)
        }

        val wasCentered = releaseAt != null || (desired == null && dispatcher.isSlotActive(slot))
        releaseAt = null
        // Use the input direction before the response curve and screen-coordinate rounding.
        val radius = config.radius * hypot(mapped.normalizedX, mapped.normalizedY)
        fun along(distance: Float) = Point(center.x + x / length * distance, center.y + y / length * distance)
        desired = if (radius < 1f) along(1f) else Point(mapped.target.x, mapped.target.y)
        launch = if (radius < launchRadius) along(launchRadius) else checkNotNull(desired)
        if (wasCentered) launchAt = now
        return step(now)
    }

    fun step(now: Long): Boolean {
        if (releaseAt?.let { now >= it } == true) return release(now)
        if (retryAt?.let { now < it } == true) return true
        val target = desired ?: return release(now)
        var retrying = retryAt != null
        if (!dispatcher.isSlotActive(slot)) {
            if (releaseAt != null) return release(now)
            if (!dispatcher.dispatchImmediate(TouchCommand.Down(slot, center, launchRadius))) return failed(now)
            sent = center
            retryAt = null
            launchAt = now + rampMs
            settleAt = null
            refreshAt = Long.MAX_VALUE
            retrying = false
        }

        launchAt?.let { deadline ->
            if (now < deadline) return true
            if (!move(launch, now)) return false
            launchAt = null
            if (launch != target) settleAt = now + if (rampMs > 0L) 8L else 24L
            return true
        }

        val previous = sent
        val settling = settleAt != null
        if (settling && now < checkNotNull(settleAt) && previous != null &&
            dot(previous, target) > 0f && target != center &&
            hypot(target.x - center.x, target.y - center.y) < launchRadius
        ) {
            // Preserve the launch distance for one frame, but follow changing direction.
            if (!retrying && isJitter(previous, launch)) return true
            return move(launch, now)
        }
        settleAt = null
        if (previous != null && !retrying && !settling && now < refreshAt) {
            val jump = distance(previous, target)
            if (isJitter(previous, target)) return true
            // A linear midpoint on a reversal lands in the neutral zone. Both moves should
            // already point down the new heading, without lifting or rotating sideways.
            if (jump > config.radius * 0.55f && dot(previous, target) < 0f &&
                distance(center, target) > launchRadius * 2f
            ) {
                val half = Point((center.x + target.x) * 0.5f, (center.y + target.y) * 0.5f)
                if (!move(half, now, coalesceable = false)) return false
                return move(target, now, coalesceable = false)
            }
        }
        return move(target, now)
    }

    private fun move(point: Point, now: Long, coalesceable: Boolean = true): Boolean {
        val prev = sent
        if (!dispatcher.dispatchImmediate(TouchCommand.Move(slot, point, coalesceable = coalesceable))) return failed(now)
        previousSent = prev
        sent = point
        retryAt = null
        backoff = 16L
        refreshAt = now + 80L
        return true
    }

    private fun release(now: Long): Boolean {
        desired = null
        releaseAt = null
        launchAt = null
        settleAt = null
        if (dispatcher.isSlotActive(slot)) {
            if (sent != center) dispatcher.dispatchImmediate(TouchCommand.Move(slot, center))
            if (dispatcher.isSlotActive(slot) && !dispatcher.dispatchImmediate(TouchCommand.Up(slot))) {
                if (dispatcher.isSlotActive(slot)) return failed(now)
            }
        }
        reset()
        return true
    }

    private fun failed(now: Long): Boolean {
        retryAt = now + backoff
        backoff = (backoff * 2).coerceAtMost(160L)
        return false
    }

    // A fixed pixel filter hides large angle changes near the center. Keep amplitude
    // filtering, but let heading changes of about half a degree through at any radius.
    private fun isJitter(a: Point, b: Point): Boolean {
        if (a == b) return true
        val projection = dot(a, b)
        if (projection <= 0f || distance(a, b) >= jitter) return false
        val cross = (a.x - center.x) * (b.y - center.y) - (a.y - center.y) * (b.x - center.x)
        return kotlin.math.abs(cross) < projection * 0.0087f
    }

    private fun distance(a: Point, b: Point) = hypot(a.x - b.x, a.y - b.y)
    private fun dot(a: Point, b: Point) =
        (a.x - center.x) * (b.x - center.x) + (a.y - center.y) * (b.y - center.y)
}
