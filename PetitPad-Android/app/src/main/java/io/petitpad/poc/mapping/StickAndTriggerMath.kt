package io.petitpad.poc.mapping

import kotlin.math.hypot
import kotlin.math.min
import kotlin.math.pow

data class Point2F(val x: Float, val y: Float)

data class LeftStickConfig(
    val centerX: Float,
    val centerY: Float,
    val radius: Float,
    val deadZone: Float = 0.12f,
    val maxOutput: Float = 1.0f,
    val sensitivity: Float = 1.0f,
    val responseCurve: Float = 1.0f, // 1.0 = linear, >1.0 = finer low-speed precision
    val invertY: Boolean = false,
) {
    init {
        require(radius > 0f) { "radius must be positive" }
        require(deadZone >= 0f && deadZone < 1f) { "deadZone must satisfy 0 <= d < 1" }
        require(maxOutput in 0.1f..1.0f) { "maxOutput must be in 0.1..1.0" }
        require(sensitivity in 0.1f..3.0f) { "sensitivity must be in 0.1..3.0" }
        require(responseCurve in 0.5f..3.0f) { "responseCurve must be in 0.5..3.0" }
    }
}

data class LeftStickOutput(
    val active: Boolean,
    val normalizedX: Float,
    val normalizedY: Float,
    val target: Point2F,
)

/**
 * Radial deadzone left-stick mapper following:
 *   r = sqrt(x^2 + y^2)
 *   if r <= d -> output zero (re-center/release immediately)
 *   s = min(1, (r - d) / (1 - d))
 *   s_eff = min(maxOutput, (s^curve) * sensitivity)
 *   Px = Cx + R * (x / r) * s_eff
 *   Py = Cy + R * (y / r) * s_eff
 */
class LeftStickProcessor(private val config: LeftStickConfig) {
    fun map(rawX: Float, rawY: Float): LeftStickOutput {
        val x = if (rawX.isFinite()) rawX.coerceIn(-1f, 1f) else 0f
        val yRaw = if (rawY.isFinite()) rawY.coerceIn(-1f, 1f) else 0f
        val y = if (config.invertY) -yRaw else yRaw
        val r = hypot(x, y)
        val center = Point2F(config.centerX, config.centerY)
        if (r <= config.deadZone || r <= 1e-6f) {
            return LeftStickOutput(active = false, normalizedX = 0f, normalizedY = 0f, target = center)
        }
        val sLinear = min(1f, (r - config.deadZone) / (1f - config.deadZone))
        val sCurved = if (config.responseCurve == 1.0f) sLinear else sLinear.pow(config.responseCurve)
        val sEffective = min(config.maxOutput, sCurved * config.sensitivity)
        val ux = x / r
        val uy = y / r
        val px = config.centerX + config.radius * ux * sEffective
        val py = config.centerY + config.radius * uy * sEffective
        return LeftStickOutput(
            active = true,
            normalizedX = ux * sEffective,
            normalizedY = uy * sEffective,
            target = Point2F(px, py),
        )
    }
}

data class RightStickCameraConfig(
    val originX: Float,
    val originY: Float,
    val boundLeft: Float,
    val boundTop: Float,
    val boundRight: Float,
    val boundBottom: Float,
    val basePixelsPerSecond: Float,
    val deadZone: Float = 0.15f,
    val sensitivityX: Float = 1.0f,
    val sensitivityY: Float = 1.0f,
    val responseCurve: Float = 1.35f,
    val invertY: Boolean = false,
    val smartRecenterLead: Boolean = false,
    val velocitySmoothing: Float = 0f,
) {
    init {
        require(deadZone >= 0f && deadZone < 1f) { "deadZone must satisfy 0 <= d < 1" }
        require(boundRight > boundLeft && boundBottom > boundTop) { "invalid camera bounds" }
        require(basePixelsPerSecond > 0f) { "basePixelsPerSecond must be positive" }
        require(sensitivityX > 0f && sensitivityY > 0f) { "sensitivity must be positive" }
        require(responseCurve in 0.5f..3.0f) { "responseCurve must be in 0.5..3.0" }
        require(velocitySmoothing in 0f..0.7f) { "velocitySmoothing must be in 0..0.7" }
    }
}

sealed interface CameraTouchAction {
    data object Idle : CameraTouchAction
    data class Start(val point: Point2F) : CameraTouchAction
    data class Move(val point: Point2F) : CameraTouchAction
    data class Recenter(val releaseAt: Point2F, val restartAt: Point2F) : CameraTouchAction
    data object Release : CameraTouchAction
}

/**
 * Delta-time relative camera swipe processor for the right stick:
 * - Independent horizontal/vertical sensitivity and optional Y inversion
 * - Clamped dt prevents frame-drop camera jumps across 60/90/120Hz displays
 * - Smooth boundary recentering lifts and re-anchors cleanly without injecting a jump delta
 */
class RightStickCameraProcessor(private val config: RightStickCameraConfig) {
    private var touching = false
    // Accumulate below the Float precision of a screen coordinate for very slow pans.
    private var cursorX = config.originX.toDouble()
    private var cursorY = config.originY.toDouble()
    private var lastOutput = Point2F(config.originX, config.originY)
    private var lastTimestampMs: Long = -1L
    private var smoothedDtMs: Float = 16f
    private var smoothedDirX: Float = 0f
    private var smoothedDirY: Float = 0f

    val isTouching: Boolean get() = touching

    fun reset(): CameraTouchAction {
        val wasTouching = touching
        touching = false
        cursorX = config.originX.toDouble()
        cursorY = config.originY.toDouble()
        lastOutput = Point2F(config.originX, config.originY)
        lastTimestampMs = -1L
        smoothedDtMs = 16f
        smoothedDirX = 0f
        smoothedDirY = 0f
        return if (wasTouching) CameraTouchAction.Release else CameraTouchAction.Idle
    }

    internal fun resumeAt(point: Point2F, nowMs: Long) {
        cursorX = point.x.toDouble()
        cursorY = point.y.toDouble()
        lastOutput = point
        lastTimestampMs = nowMs
        smoothedDirX = 0f
        smoothedDirY = 0f
    }

    fun step(rawX: Float, rawY: Float, nowMs: Long): CameraTouchAction {
        val x = if (rawX.isFinite()) rawX.coerceIn(-1f, 1f) else 0f
        val yIn = if (rawY.isFinite()) rawY.coerceIn(-1f, 1f) else 0f
        val y = if (config.invertY) -yIn else yIn
        val r = hypot(x, y)

        if (r <= config.deadZone || r <= 1e-6f) {
            return reset()
        }

        val sLinear = min(1f, (r - config.deadZone) / (1f - config.deadZone))
        val sCurved = if (config.responseCurve == 1.0f) sLinear else sLinear.pow(config.responseCurve)
        val targetDirX = (x / r) * sCurved
        val targetDirY = (y / r) * sCurved

        if (touching && nowMs <= lastTimestampMs) return CameraTouchAction.Idle
        val elapsed = (nowMs - lastTimestampMs).coerceIn(1L, 50L)
        // Filter small changes by elapsed time. Never carry momentum across a sharp turn
        // or a sudden reduction to precision speed.
        val previousSpeed = hypot(smoothedDirX, smoothedDirY)
        val dot = smoothedDirX * targetDirX + smoothedDirY * targetDirY
        val alpha = if (touching && config.velocitySmoothing > 0f &&
            dot > 0.5f * previousSpeed * sCurved && sCurved >= previousSpeed * 0.6f
        ) config.velocitySmoothing.pow(elapsed / 16f) else 0f
        val dirX = if (alpha > 0f && touching) smoothedDirX * alpha + targetDirX * (1f - alpha) else targetDirX
        val dirY = if (alpha > 0f && touching) smoothedDirY * alpha + targetDirY * (1f - alpha) else targetDirY
        smoothedDirX = dirX
        smoothedDirY = dirY

        if (!touching) {
            touching = true
            val startPt = computeStartPoint(dirX, dirY)
            cursorX = startPt.x.toDouble()
            cursorY = startPt.y.toDouble()
            lastOutput = startPt
            lastTimestampMs = nowMs
            smoothedDtMs = 16f
            return CameraTouchAction.Start(startPt)
        }

        lastTimestampMs = nowMs
        // Damp sudden scheduler/GC dt spikes so fast camera panning never teleports/stutters
        val maxAllowedDt = maxOf(smoothedDtMs * 1.85f, 18f).coerceAtMost(33f)
        val effectiveDt = elapsed.toFloat().coerceAtMost(maxAllowedDt)
        smoothedDtMs = smoothedDtMs * 0.8f + effectiveDt * 0.2f

        val dtSec = effectiveDt / 1000f
        val dx = dirX * config.basePixelsPerSecond * config.sensitivityX * dtSec
        val dy = dirY * config.basePixelsPerSecond * config.sensitivityY * dtSec
        val nextX = cursorX + dx
        val nextY = cursorY + dy

        if (nextX < config.boundLeft || nextX > config.boundRight ||
            nextY < config.boundTop || nextY > config.boundBottom
        ) {
            val prev = lastOutput
            val restart = computeStartPoint(dirX, dirY)
            cursorX = restart.x.toDouble()
            cursorY = restart.y.toDouble()
            lastOutput = restart
            return CameraTouchAction.Recenter(releaseAt = prev, restartAt = restart)
        }

        cursorX = nextX
        cursorY = nextY
        val residualX = cursorX - lastOutput.x
        val residualY = cursorY - lastOutput.y
        if (residualX * residualX + residualY * residualY < 0.025 * 0.025) return CameraTouchAction.Idle
        lastOutput = Point2F(cursorX.toFloat(), cursorY.toFloat())
        return CameraTouchAction.Move(lastOutput)
    }

    /**
     * When [RightStickCameraConfig.smartRecenterLead] is enabled, starts/recenters slightly toward
     * the opposite side of travel inside the safe box, giving ~1.6x longer continuous pan runway
     * and cutting recenter interruptions nearly in half during fast 360-degree camera turns.
     */
    private fun computeStartPoint(dirX: Float, dirY: Float): Point2F {
        if (!config.smartRecenterLead) {
            return Point2F(config.originX, config.originY)
        }
        val boxW = config.boundRight - config.boundLeft
        val boxH = config.boundBottom - config.boundTop
        val leadX = if (kotlin.math.abs(dirX) > 0.25f) -kotlin.math.sign(dirX) * (boxW * 0.28f) else 0f
        val leadY = if (kotlin.math.abs(dirY) > 0.25f) -kotlin.math.sign(dirY) * (boxH * 0.22f) else 0f
        val marginX = (boxW * 0.12f).coerceAtLeast(8f)
        val marginY = (boxH * 0.12f).coerceAtLeast(8f)
        return Point2F(
            x = (config.originX + leadX).coerceIn(config.boundLeft + marginX, config.boundRight - marginX),
            y = (config.originY + leadY).coerceIn(config.boundTop + marginY, config.boundBottom - marginY),
        )
    }
}

enum class TriggerMode { ANALOG, DIGITAL }

data class TriggerConfig(
    val mode: TriggerMode = TriggerMode.ANALOG,
    val pressThreshold: Float = 0.35f,
    val releaseThreshold: Float = 0.18f,
) {
    init {
        require(releaseThreshold >= 0f && pressThreshold <= 1f && releaseThreshold < pressThreshold) {
            "Trigger hysteresis requires 0 <= releaseThreshold < pressThreshold <= 1"
        }
    }
}

/**
 * Trigger processor supporting analog hysteresis thresholds and digital passthrough
 * to prevent rapid on/off chatter near the actuation point.
 */
class TriggerProcessor(private val config: TriggerConfig = TriggerConfig()) {
    var isPressed: Boolean = false
        private set

    fun update(analogValue: Float, digitalPressed: Boolean = false): Boolean {
        val v = if (analogValue.isFinite()) analogValue.coerceIn(0f, 1f) else 0f
        isPressed = when (config.mode) {
            TriggerMode.DIGITAL -> digitalPressed || v >= config.pressThreshold
            TriggerMode.ANALOG -> when {
                digitalPressed -> true
                !isPressed && v >= config.pressThreshold -> true
                isPressed && v <= config.releaseThreshold -> false
                else -> isPressed
            }
        }
        return isPressed
    }

    fun reset() {
        isPressed = false
    }
}
