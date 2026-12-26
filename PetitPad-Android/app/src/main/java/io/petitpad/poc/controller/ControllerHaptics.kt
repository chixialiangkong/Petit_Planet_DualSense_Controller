package io.petitpad.poc.controller

import android.os.Build
import android.os.SystemClock
import android.os.VibrationAttributes
import android.os.VibrationEffect
import android.os.Vibrator
import android.view.InputDevice
import kotlin.math.roundToInt

enum class HapticsEventKind {
    BUTTON,
    TOOL,
    CONFIRM,
    MENU,
}

enum class HapticsOutcome {
    TRIGGERED_CONTROLLER,
    DISABLED,
    THROTTLED,
    UNAVAILABLE_NO_CONTROLLER_VIBRATOR,
    FAILED,
}

data class HapticsConfig(
    val enabled: Boolean = true,
    val intensity: Float = 0.65f,
    val buttonFeedback: Boolean = true,
    val toolFeedback: Boolean = true,
    val confirmFeedback: Boolean = true,
    val menuFeedback: Boolean = true,
    val minCooldownMs: Long = 85L,
) {
    init {
        require(intensity in 0f..1f) { "intensity must be in 0..1" }
        require(minCooldownMs >= 0L) { "minCooldownMs must be non-negative" }
    }
}

/**
 * Controller-first haptics module (Section 13):
 * - Uses InputDevice.vibratorManager (API 31+) strictly on the connected controller.
 * - NEVER silently falls back to phone body vibration to impersonate controller rumble.
 * - Throttles repeated triggers so holding buttons never creates high-frequency rumble spam.
 */
class ControllerHaptics(
    private val clockMs: () -> Long = SystemClock::uptimeMillis,
) {
    private var lastFiredAtMs: Long = -10_000L

    fun hasControllerVibrator(device: InputDevice?): Boolean {
        if (device == null) return false
        return resolveControllerVibrator(device)?.hasVibrator() == true
    }

    fun trigger(
        device: InputDevice?,
        kind: HapticsEventKind,
        config: HapticsConfig,
    ): HapticsOutcome {
        if (!config.enabled || config.intensity <= 0.01f) return HapticsOutcome.DISABLED
        val allowed = when (kind) {
            HapticsEventKind.BUTTON -> config.buttonFeedback
            HapticsEventKind.TOOL -> config.toolFeedback
            HapticsEventKind.CONFIRM -> config.confirmFeedback
            HapticsEventKind.MENU -> config.menuFeedback
        }
        if (!allowed) return HapticsOutcome.DISABLED

        val now = clockMs()
        if (now - lastFiredAtMs < config.minCooldownMs) return HapticsOutcome.THROTTLED

        val vibrator = resolveControllerVibrator(device)
        if (vibrator == null || !vibrator.hasVibrator()) {
            // Strictly do NOT fall back to phone vibrator!
            return HapticsOutcome.UNAVAILABLE_NO_CONTROLLER_VIBRATOR
        }

        val baseMs = when (kind) {
            HapticsEventKind.BUTTON -> 20L
            HapticsEventKind.MENU -> 24L
            HapticsEventKind.CONFIRM -> 32L
            HapticsEventKind.TOOL -> 42L
        }
        val amp = if (vibrator.hasAmplitudeControl()) {
            (40 + (config.intensity * 180f)).roundToInt().coerceIn(1, 255)
        } else {
            VibrationEffect.DEFAULT_AMPLITUDE
        }
        return try {
            val effect = VibrationEffect.createOneShot(baseMs, amp)
            if (Build.VERSION.SDK_INT >= 33) {
                vibrator.vibrate(
                    effect,
                    VibrationAttributes.createForUsage(VibrationAttributes.USAGE_HARDWARE_FEEDBACK),
                )
            } else {
                @Suppress("DEPRECATION")
                vibrator.vibrate(effect)
            }
            lastFiredAtMs = now
            HapticsOutcome.TRIGGERED_CONTROLLER
        } catch (_: RuntimeException) {
            HapticsOutcome.FAILED
        }
    }

    fun shouldThrottleForTest(nowMs: Long, minCooldownMs: Long): Boolean {
        if (nowMs - lastFiredAtMs < minCooldownMs) return true
        lastFiredAtMs = nowMs
        return false
    }

    fun reset() {
        lastFiredAtMs = -10_000L
    }

    private fun resolveControllerVibrator(device: InputDevice?): Vibrator? {
        if (device == null) return null
        return runCatching {
            val vm = device.vibratorManager
            val v = vm.defaultVibrator
            if (v.hasVibrator()) v else null
        }.getOrNull()
    }
}
