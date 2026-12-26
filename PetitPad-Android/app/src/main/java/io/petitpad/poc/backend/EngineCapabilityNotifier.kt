package io.petitpad.poc.backend

import android.os.SystemClock

/**
 * Debounced notifier for unsupported key-emission attempts in the Accessibility engine.
 * - Triggers ONLY on `isDown == true`.
 * - Enforces a 3000ms–3500ms cooldown (default 3200ms) so holding/mashing buttons never spams Toasts or broadcasts.
 */
class EngineCapabilityNotifier(
    private val cooldownMs: Long = DEFAULT_COOLDOWN_MS,
    private val clockMs: () -> Long = SystemClock::elapsedRealtime,
    private val onNotify: (keyCode: Int, message: String) -> Unit,
) {
    init {
        require(cooldownMs in 3_000L..3_500L) { "cooldownMs must be within 3000..3500ms" }
    }

    private var lastNotifiedAtMs: Long = Long.MIN_VALUE / 2

    @Synchronized
    fun onUnsupportedKeyAttempt(keyCode: Int, isDown: Boolean): Boolean {
        if (!isDown) return false
        val now = clockMs()
        if (now - lastNotifiedAtMs < cooldownMs) return false
        lastNotifiedAtMs = now
        onNotify(keyCode, DEFAULT_HINT_MESSAGE)
        return true
    }

    @Synchronized
    fun reset() {
        lastNotifiedAtMs = Long.MIN_VALUE / 2
    }

    companion object {
        const val DEFAULT_COOLDOWN_MS = 3_200L
        const val ACTION_HINT_SWITCH_ENGINE = "io.petitpad.poc.ACTION_HINT_SWITCH_ENGINE"
        const val EXTRA_KEY_CODE = "keyCode"
        const val EXTRA_MESSAGE = "message"
        const val DEFAULT_HINT_MESSAGE = "当前无障碍引擎不支持按键输出，请切换至无线调试 / Shizuku 引擎"
    }
}
