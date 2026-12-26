package io.petitpad.poc.input.normalize

import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.min
import kotlin.math.pow

data class DeadzoneConfig(
    val deadZone: Float = 0.12f,
    val responseCurve: Float = 1.0f,
    val sensitivity: Float = 1.0f,
    val enableDriftGuard: Boolean = false,
    val driftGuardThreshold: Float = 0.03f,
) {
    init {
        require(deadZone >= 0f && deadZone < 1f) { "deadZone must satisfy 0 <= d < 1" }
        require(responseCurve in 0.5f..3.0f) { "responseCurve must be in 0.5..3.0" }
        require(sensitivity in 0.1f..3.0f) { "sensitivity must be in 0.1..3.0" }
        require(driftGuardThreshold in 0f..0.12f) { "driftGuardThreshold must be in 0..0.12" }
    }
}

data class StickVector(
    val x: Float = 0f,
    val y: Float = 0f,
    val magnitude: Float = 0f,
    val active: Boolean = false,
)

/**
 * Radial deadzone + response curve + optional gentle drift guard for a single analog stick.
 * - Strictly outputs (0, 0) inside the radial deadzone.
 * - Remaps magnitude continuously from [deadZone, 1] -> [0, 1] (zero jump at deadzone edge).
 * - Clamps diagonal outputs to the unit circle so diagonal speed never exceeds cardinal speed.
 * - Optional drift guard only compensates tiny stationary center offset without suppressing
 *   legitimate small intentional stick deflections outside the deadzone.
 */
class DeadzoneProcessor(
    initialConfig: DeadzoneConfig = DeadzoneConfig(),
) {
    var config: DeadzoneConfig = initialConfig
        private set

    private var driftBiasX = 0f
    private var driftBiasY = 0f
    private var lastRawX = 0f
    private var lastRawY = 0f
    private var calmSampleCount = 0

    fun updateConfig(newConfig: DeadzoneConfig) {
        config = newConfig
        if (!newConfig.enableDriftGuard) {
            driftBiasX = 0f
            driftBiasY = 0f
            calmSampleCount = 0
        }
    }

    fun reset() {
        driftBiasX = 0f
        driftBiasY = 0f
        lastRawX = 0f
        lastRawY = 0f
        calmSampleCount = 0
    }

    fun process(rawX: Float, rawY: Float): StickVector {
        val cx = sanitize(rawX)
        val cy = sanitize(rawY)

        if (config.enableDriftGuard) {
            updateDriftBias(cx, cy)
        }

        val x = (cx - driftBiasX).coerceIn(-1f, 1f)
        val y = (cy - driftBiasY).coerceIn(-1f, 1f)
        val r = hypot(x, y)

        if (r <= config.deadZone || r <= 1e-6f) {
            return StickVector(0f, 0f, 0f, active = false)
        }

        val sLinear = min(1f, (r - config.deadZone) / (1f - config.deadZone))
        val sCurved = if (config.responseCurve == 1.0f) sLinear else sLinear.pow(config.responseCurve)
        val sEffective = (sCurved * config.sensitivity).coerceIn(0f, 1f)
        if (sEffective <= 1e-6f) {
            return StickVector(0f, 0f, 0f, active = false)
        }

        val ux = x / r
        val uy = y / r
        return StickVector(
            x = cleanZero((ux * sEffective).coerceIn(-1f, 1f)),
            y = cleanZero((uy * sEffective).coerceIn(-1f, 1f)),
            magnitude = sEffective,
            active = true,
        )
    }

    private fun updateDriftBias(x: Float, y: Float) {
        val maxDrift = config.driftGuardThreshold
        val r = hypot(x, y)
        val delta = hypot(x - lastRawX, y - lastRawY)
        lastRawX = x
        lastRawY = y
        if (r <= maxDrift && delta <= 0.005f) {
            calmSampleCount = (calmSampleCount + 1).coerceAtMost(100)
            if (calmSampleCount >= 8) {
                // Smoothly converge tiny stationary rest bias clamped strictly inside maxDrift
                driftBiasX = (driftBiasX * 0.85f + x * 0.15f).coerceIn(-maxDrift, maxDrift)
                driftBiasY = (driftBiasY * 0.85f + y * 0.15f).coerceIn(-maxDrift, maxDrift)
            }
        } else {
            calmSampleCount = 0
        }
    }

    private fun sanitize(v: Float): Float = if (v.isFinite()) v.coerceIn(-1f, 1f) else 0f
    private fun cleanZero(v: Float): Float = if (abs(v) < 1e-6f) 0f else v
}
