package io.petitpad.poc.feedback

import io.petitpad.poc.controller.HapticsConfig
import io.petitpad.poc.controller.HapticsEventKind
import io.petitpad.poc.controller.HapticsManager
import io.petitpad.poc.controller.HapticsOutcome

/**
 * Semantic feedback events consumed by [FeedbackEngine].
 * Feedback Engine does NOT know how keys/axes were recognized or which game is running.
 */
sealed interface FeedbackEvent {
    data class ActionCue(val kind: HapticsEventKind) : FeedbackEvent
    data class BuildModeChanged(val enabled: Boolean, val toolGroupIndex: Int = 0) : FeedbackEvent
    data class MenuCursorToggled(val active: Boolean) : FeedbackEvent
    data class AdaptiveTriggerCue(
        val isLeft: Boolean,
        val resistance: Float,
        val startPosition: Float = 0.2f,
        val frequencyHz: Int = 0,
    ) : FeedbackEvent {
        init {
            require(resistance in 0f..1f) { "resistance must be in 0..1" }
            require(startPosition in 0f..1f) { "startPosition must be in 0..1" }
            require(frequencyHz >= 0) { "frequencyHz must be non-negative" }
        }
    }
    data object ClearAll : FeedbackEvent
}

enum class FeedbackResult {
    TRIGGERED_HAPTICS,
    TRIGGERED_ADAPTIVE_TRIGGER,
    DISABLED,
    THROTTLED,
    UNSUPPORTED_HARDWARE,
    FAILED,
}

/**
 * Hardware abstraction for adaptive trigger resistance (e.g., DualSense HID trigger effects).
 * Defaults to [UnsupportedAdaptiveTriggerBackend] because standard Android public InputDevice API
 * does not expose DualSense adaptive trigger motors on stock devices.
 */
interface AdaptiveTriggerBackend {
    fun isSupported(): Boolean
    fun applyResistance(isLeft: Boolean, resistance: Float, startPosition: Float, frequencyHz: Int): Boolean
    fun clearAll(): Boolean
}

object UnsupportedAdaptiveTriggerBackend : AdaptiveTriggerBackend {
    override fun isSupported(): Boolean = false
    override fun applyResistance(isLeft: Boolean, resistance: Float, startPosition: Float, frequencyHz: Int): Boolean = false
    override fun clearAll(): Boolean = true
}

/**
 * Layer 4 · Feedback Engine contract:
 * Handles controller motor haptics, tactile action cues, and optional adaptive trigger resistance.
 * Strictly isolated from input capture, keycode identification, and screen geometry.
 */
interface FeedbackEngine {
    fun updateConfig(config: HapticsConfig)
    fun emit(event: FeedbackEvent): FeedbackResult
    fun reset()
}

class DefaultFeedbackEngine(
    private val hapticsManager: HapticsManager,
    private val adaptiveTriggers: AdaptiveTriggerBackend = UnsupportedAdaptiveTriggerBackend,
) : FeedbackEngine {

    override fun updateConfig(config: HapticsConfig) {
        hapticsManager.updateConfig(config)
    }

    override fun emit(event: FeedbackEvent): FeedbackResult = when (event) {
        is FeedbackEvent.ActionCue -> mapHapticsOutcome(hapticsManager.trigger(event.kind))
        is FeedbackEvent.BuildModeChanged -> mapHapticsOutcome(hapticsManager.trigger(HapticsEventKind.MENU))
        is FeedbackEvent.MenuCursorToggled -> mapHapticsOutcome(hapticsManager.trigger(HapticsEventKind.MENU))
        is FeedbackEvent.AdaptiveTriggerCue -> {
            if (!hapticsManager.config.enabled) {
                FeedbackResult.DISABLED
            } else if (!adaptiveTriggers.isSupported()) {
                FeedbackResult.UNSUPPORTED_HARDWARE
            } else {
                val ok = adaptiveTriggers.applyResistance(
                    isLeft = event.isLeft,
                    resistance = event.resistance,
                    startPosition = event.startPosition,
                    frequencyHz = event.frequencyHz,
                )
                if (ok) FeedbackResult.TRIGGERED_ADAPTIVE_TRIGGER else FeedbackResult.FAILED
            }
        }
        FeedbackEvent.ClearAll -> {
            reset()
            FeedbackResult.TRIGGERED_HAPTICS
        }
    }

    override fun reset() {
        hapticsManager.reset()
        if (adaptiveTriggers.isSupported()) {
            runCatching { adaptiveTriggers.clearAll() }
        }
    }

    private fun mapHapticsOutcome(outcome: HapticsOutcome): FeedbackResult = when (outcome) {
        HapticsOutcome.TRIGGERED_CONTROLLER -> FeedbackResult.TRIGGERED_HAPTICS
        HapticsOutcome.DISABLED -> FeedbackResult.DISABLED
        HapticsOutcome.THROTTLED -> FeedbackResult.THROTTLED
        HapticsOutcome.UNAVAILABLE_NO_CONTROLLER_VIBRATOR -> FeedbackResult.UNSUPPORTED_HARDWARE
        HapticsOutcome.FAILED -> FeedbackResult.FAILED
    }
}

object NoOpFeedbackEngine : FeedbackEngine {
    override fun updateConfig(config: HapticsConfig) = Unit
    override fun emit(event: FeedbackEvent): FeedbackResult = FeedbackResult.DISABLED
    override fun reset() = Unit
}
