package io.petitpad.poc.input.normalize

import io.petitpad.poc.input.model.StandardButton
import kotlin.math.abs

data class TriggerHysteresisConfig(
    val activationThreshold: Float = 0.35f,
    val releaseThreshold: Float = 0.18f,
    val minTravel: Float = 0f,
    val maxTravel: Float = 1f,
) {
    init {
        require(releaseThreshold >= 0f && activationThreshold <= 1f && releaseThreshold < activationThreshold) {
            "Trigger hysteresis requires 0 <= release < activation <= 1"
        }
        require(minTravel in 0f..0.6f && maxTravel in 0.2f..1f && maxTravel - minTravel >= 0.15f) {
            "Trigger travel calibration requires 0 <= minTravel < maxTravel <= 1 (span >= 0.15)"
        }
    }
}

data class TriggerUpdateResult(
    val value: Float,
    val active: Boolean,
    val activeChanged: Boolean,
    val valueChanged: Boolean,
    val isDigital: Boolean,
)

/**
 * Single-trigger normalizer unifying:
 * - Multiple analog candidate axes (e.g. LTRIGGER + BRAKE) with deduplication so one pull never double-fires.
 * - Both [-1, 1] and [0, 1] analog ranges via [AxisNormalizerEngine.normalizeUnidirectional].
 * - Activation/release hysteresis to eliminate threshold chatter.
 * - Digital trigger button (L2/R2) fallback & arbitration with analog trigger values.
 */
class SingleTriggerNormalizer(
    initialConfig: TriggerHysteresisConfig = TriggerHysteresisConfig(),
) {
    var config: TriggerHysteresisConfig = initialConfig
        private set

    var rawAnalogValue: Float = 0f
        private set
    var analogValue: Float = 0f
        private set
    private var analogActive: Boolean = false
    private var digitalActive: Boolean = false
    var active: Boolean = false
        private set
    private var primaryAxisId: Int? = null

    val effectiveValue: Float
        get() = if (digitalActive) 1f else analogValue

    fun updateConfig(newConfig: TriggerHysteresisConfig) {
        config = newConfig
    }

    /**
     * Resolves trigger value from one or more candidate axes present in the current sample frame.
     * Picks a single consistent primary axis when multiple alias axes (like LTRIGGER + BRAKE) both report values.
     */
    fun updateAnalog(candidateValues: List<Pair<Int, Float>>): TriggerUpdateResult? {
        if (candidateValues.isEmpty()) return null
        // Choose primary axis: prefer already-locked axis if present and active/changing, else highest-priority non-zero, else first
        val chosen = selectPrimaryAxis(candidateValues)
        val rawNorm = if (chosen.second.isFinite()) chosen.second.coerceIn(0f, 1f) else 0f
        rawAnalogValue = rawNorm
        val span = (config.maxTravel - config.minTravel).coerceAtLeast(0.15f)
        val norm = ((rawNorm - config.minTravel) / span).coerceIn(0f, 1f)
        val prevEffectiveVal = effectiveValue
        val prevActive = active

        analogValue = norm
        analogActive = when {
            !analogActive && norm >= config.activationThreshold -> true
            analogActive && norm <= config.releaseThreshold -> false
            else -> analogActive
        }
        active = analogActive || digitalActive

        val newEffectiveVal = effectiveValue
        val valueChanged = abs(newEffectiveVal - prevEffectiveVal) >= 0.002f
        val activeChanged = active != prevActive
        if (!valueChanged && !activeChanged) return null
        return TriggerUpdateResult(
            value = newEffectiveVal,
            active = active,
            activeChanged = activeChanged,
            valueChanged = valueChanged,
            isDigital = false,
        )
    }

    fun updateDigital(pressed: Boolean): TriggerUpdateResult? {
        if (pressed == digitalActive) return null
        val prevEffectiveVal = effectiveValue
        val prevActive = active
        digitalActive = pressed
        active = analogActive || digitalActive
        val newEffectiveVal = effectiveValue
        return TriggerUpdateResult(
            value = newEffectiveVal,
            active = active,
            activeChanged = active != prevActive,
            valueChanged = abs(newEffectiveVal - prevEffectiveVal) >= 0.002f,
            isDigital = true,
        )
    }

    fun reset(): TriggerUpdateResult? {
        val hadState = active || effectiveValue > 0f
        rawAnalogValue = 0f
        analogValue = 0f
        analogActive = false
        digitalActive = false
        active = false
        primaryAxisId = null
        if (!hadState) return null
        return TriggerUpdateResult(
            value = 0f,
            active = false,
            activeChanged = true,
            valueChanged = true,
            isDigital = false,
        )
    }

    private fun selectPrimaryAxis(candidates: List<Pair<Int, Float>>): Pair<Int, Float> {
        if (candidates.size == 1) {
            primaryAxisId = candidates[0].first
            return candidates[0]
        }
        val locked = primaryAxisId?.let { id -> candidates.firstOrNull { it.first == id } }
        if (locked != null && (locked.second > 0.01f || candidates.all { it.second <= 0.01f })) {
            return locked
        }
        val firstNonZero = candidates.firstOrNull { it.second > 0.01f }
        if (firstNonZero != null) {
            primaryAxisId = firstNonZero.first
            return firstNonZero
        }
        return locked ?: candidates[0]
    }
}

/**
 * Normalizes HAT_X / HAT_Y axis values (-1, 0, 1, and intermediate values) into discrete directions.
 */
object HatNormalizer {
    fun quantize(value: Float, threshold: Float = 0.5f): Int {
        if (!value.isFinite()) return 0
        return when {
            value <= -threshold -> -1
            value >= threshold -> 1
            else -> 0
        }
    }
}

data class DpadTransition(
    val button: StandardButton,
    val down: Boolean,
    val fromHat: Boolean,
)

/**
 * Arbitrates D-pad direction state between KeyEvent (`KEYCODE_DPAD_*` / `BTN_DPAD_*`)
 * and HAT axes (`AXIS_HAT_X/Y` / `ABS_HAT0X/0Y`):
 * - Prevents duplicate DOWN triggers when a controller emits BOTH KeyEvent and HAT simultaneously.
 * - Prevents stuck directions or premature release when one source releases before the other.
 * - Cleanly releases all directions on center return or device disconnect/reset.
 */
class DpadArbitrator {
    private val keyHeld = mutableSetOf<StandardButton>()
    private val hatHeld = mutableSetOf<StandardButton>()
    private val effectiveHeld = mutableSetOf<StandardButton>()

    var hatX: Int = 0
        private set
    var hatY: Int = 0
        private set

    fun isPressed(button: StandardButton): Boolean = button in effectiveHeld

    fun updateKey(button: StandardButton, down: Boolean): List<DpadTransition> {
        if (button !in DPAD_BUTTONS) return emptyList()
        if (down) keyHeld.add(button) else keyHeld.remove(button)
        return reconcile(fromHat = false)
    }

    fun updateHat(x: Int, y: Int): List<DpadTransition> {
        val nx = x.coerceIn(-1, 1)
        val ny = y.coerceIn(-1, 1)
        hatX = nx
        hatY = ny
        hatHeld.clear()
        if (nx < 0) hatHeld.add(StandardButton.DPAD_LEFT)
        if (nx > 0) hatHeld.add(StandardButton.DPAD_RIGHT)
        if (ny < 0) hatHeld.add(StandardButton.DPAD_UP)
        if (ny > 0) hatHeld.add(StandardButton.DPAD_DOWN)
        return reconcile(fromHat = true)
    }

    fun reset(): List<DpadTransition> {
        hatX = 0
        hatY = 0
        keyHeld.clear()
        hatHeld.clear()
        if (effectiveHeld.isEmpty()) return emptyList()
        val releases = effectiveHeld.map { DpadTransition(it, down = false, fromHat = false) }
        effectiveHeld.clear()
        return releases
    }

    private fun reconcile(fromHat: Boolean): List<DpadTransition> {
        val transitions = mutableListOf<DpadTransition>()
        for (dir in DPAD_BUTTONS) {
            val shouldBeDown = dir in keyHeld || dir in hatHeld
            val wasDown = dir in effectiveHeld
            if (shouldBeDown && !wasDown) {
                effectiveHeld.add(dir)
                transitions.add(DpadTransition(dir, down = true, fromHat = fromHat))
            } else if (!shouldBeDown && wasDown) {
                effectiveHeld.remove(dir)
                transitions.add(DpadTransition(dir, down = false, fromHat = fromHat))
            }
        }
        return transitions
    }

    companion object {
        val DPAD_BUTTONS: List<StandardButton> = listOf(
            StandardButton.DPAD_LEFT,
            StandardButton.DPAD_RIGHT,
            StandardButton.DPAD_UP,
            StandardButton.DPAD_DOWN,
        )
    }
}
