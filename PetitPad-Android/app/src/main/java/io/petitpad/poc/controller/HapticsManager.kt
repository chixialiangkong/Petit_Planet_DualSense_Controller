package io.petitpad.poc.controller

import android.annotation.SuppressLint
import android.content.Context
import android.os.Build
import android.os.SystemClock
import android.os.VibrationAttributes
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.view.InputDevice
import kotlin.math.roundToInt

/**
 * Abstraction over Android vibrators so [HapticsManager] is fully unit-testable on JVM
 * while supporting both controller vibrators and system vibrators (Android 8.0+ / Android 12+).
 */
interface HapticsVibratorBackend {
    fun isAvailable(): Boolean
    fun hasAmplitudeControl(): Boolean
    fun vibrateOneShot(durationMs: Long, amplitude: Int): Boolean
}

/**
 * Android vibrator backend supporting:
 * 1) Connected controller vibrator via `InputDevice.vibratorManager` (Android 12+ / API 31+).
 * 2) System vibrator fallback via `VibratorManager` (Android 12+ / API 31+) or legacy `Vibrator` (Android 8.0+).
 * 3) `VibrationEffect.createOneShot` (Android 8.0+ / API 26+) with `VibrationAttributes` (Android 13+ / API 33+).
 */
@SuppressLint("ObsoleteSdkInt")
class AndroidHapticsVibratorBackend(
    private val context: Context?,
    private val controllerDeviceProvider: () -> InputDevice? = { null },
) : HapticsVibratorBackend {

    private fun resolveVibrator(): Vibrator? {
        // 1) Prefer connected controller vibrator when available
        val controllerVibrator = runCatching {
            val device = controllerDeviceProvider() ?: return@runCatching null
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                device.vibratorManager.defaultVibrator.takeIf { it.hasVibrator() }
            } else {
                @Suppress("DEPRECATION")
                device.vibrator.takeIf { it.hasVibrator() }
            }
        }.getOrNull()
        if (controllerVibrator != null) return controllerVibrator

        // 2) Fallback to system VibratorManager (Android 12+) or Vibrator (Android 8.0+)
        val ctx = context ?: return null
        return runCatching {
            val vibrator = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                ctx.getSystemService(VibratorManager::class.java)?.defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                ctx.getSystemService(Vibrator::class.java)
            }
            vibrator?.takeIf { it.hasVibrator() }
        }.getOrNull()
    }

    override fun isAvailable(): Boolean = resolveVibrator() != null

    override fun hasAmplitudeControl(): Boolean =
        runCatching { resolveVibrator()?.hasAmplitudeControl() == true }.getOrDefault(false)

    override fun vibrateOneShot(durationMs: Long, amplitude: Int): Boolean {
        val vibrator = resolveVibrator() ?: return false
        return runCatching {
            val effect = VibrationEffect.createOneShot(durationMs.coerceAtLeast(1L), amplitude)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                vibrator.vibrate(
                    effect,
                    VibrationAttributes.createForUsage(VibrationAttributes.USAGE_HARDWARE_FEEDBACK),
                )
            } else {
                @Suppress("DEPRECATION")
                vibrator.vibrate(effect)
            }
            true
        }.getOrDefault(false)
    }
}

/**
 * Shared haptics manager used identically across BOTH the Accessibility Engine and the
 * Wireless ADB / Shizuku Engine:
 * - Honors [HapticsConfig] master switch, per-cue switches, and `0f..1f` intensity scaling.
 * - Enforces a 45ms debounce based on `SystemClock.elapsedRealtime()`.
 * - Compatible with Android 12+ `VibratorManager` and Android 8.0+ `VibrationEffect`.
 */
class HapticsManager(
    initialConfig: HapticsConfig = HapticsConfig(minCooldownMs = DEFAULT_DEBOUNCE_MS),
    private val debounceMs: Long = DEFAULT_DEBOUNCE_MS,
    private val clockMs: () -> Long = SystemClock::elapsedRealtime,
    private val backend: HapticsVibratorBackend,
) {
    constructor(
        context: Context?,
        controllerDeviceProvider: () -> InputDevice? = { null },
        initialConfig: HapticsConfig = HapticsConfig(minCooldownMs = DEFAULT_DEBOUNCE_MS),
        debounceMs: Long = DEFAULT_DEBOUNCE_MS,
        clockMs: () -> Long = SystemClock::elapsedRealtime,
    ) : this(
        initialConfig = initialConfig,
        debounceMs = debounceMs,
        clockMs = clockMs,
        backend = AndroidHapticsVibratorBackend(context, controllerDeviceProvider),
    )

    @Volatile
    var config: HapticsConfig = initialConfig
        private set

    private var lastTriggeredAtMs: Long = Long.MIN_VALUE / 2

    fun updateConfig(newConfig: HapticsConfig) {
        config = newConfig
    }

    @Synchronized
    fun trigger(cue: HapticsEventKind): HapticsOutcome {
        val cfg = config
        if (!cfg.enabled || cfg.intensity <= 0.01f) {
            return HapticsOutcome.DISABLED
        }
        val cueEnabled = when (cue) {
            HapticsEventKind.BUTTON -> cfg.buttonFeedback
            HapticsEventKind.TOOL -> cfg.toolFeedback
            HapticsEventKind.CONFIRM -> cfg.confirmFeedback
            HapticsEventKind.MENU -> cfg.menuFeedback
        }
        if (!cueEnabled) return HapticsOutcome.DISABLED

        val now = clockMs()
        if (now - lastTriggeredAtMs < debounceMs) {
            return HapticsOutcome.THROTTLED
        }

        if (!backend.isAvailable()) {
            return HapticsOutcome.UNAVAILABLE_NO_CONTROLLER_VIBRATOR
        }

        val durationMs = when (cue) {
            HapticsEventKind.BUTTON -> 18L
            HapticsEventKind.MENU -> 22L
            HapticsEventKind.CONFIRM -> 30L
            HapticsEventKind.TOOL -> 38L
        }
        val amplitude = if (backend.hasAmplitudeControl()) {
            computeScaledAmplitude(cfg.intensity)
        } else {
            VibrationEffect.DEFAULT_AMPLITUDE
        }

        val ok = backend.vibrateOneShot(durationMs, amplitude)
        if (!ok) return HapticsOutcome.FAILED
        lastTriggeredAtMs = now
        return HapticsOutcome.TRIGGERED_CONTROLLER
    }

    @Synchronized
    fun reset() {
        lastTriggeredAtMs = Long.MIN_VALUE / 2
    }

    companion object {
        const val DEFAULT_DEBOUNCE_MS = 45L

        fun computeScaledAmplitude(intensity: Float): Int {
            val clamped = intensity.coerceIn(0f, 1f)
            return (40f + clamped * 215f).roundToInt().coerceIn(1, 255)
        }
    }
}
