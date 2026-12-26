package io.petitpad.poc.profile

enum class Mode(val title: String) { AUTO("自动"), KEYBOARD("键盘"), TOUCH("触控") }

data class MappingTuning(
    val leftDeadZone: Float = 0.12f,
    val rightDeadZone: Float = 0.15f,
    val maxOutput: Float = 1.0f,
    val rightSensX: Float = 1.0f,
    val rightSensY: Float = 1.0f,
    val invertRightY: Boolean = false,
    val responseCurve: Float = 1.0f,
    val triggerPressThreshold: Float = 0.35f,
    val triggerReleaseThreshold: Float = 0.18f,
    val refreshRateHz: Int = 60,
    val buildModeOverrides: PadBindings = PadBindings(),
    val pcSchemeEnabled: Boolean = false,
    val pcHybridTouch: Boolean = true,
    val pcFullTouch: Boolean = false,
    val hapticsEnabled: Boolean = true,
    val hapticsIntensity: Float = 0.65f,
    val showInGameHints: Boolean = true,
    val showTouchDebugOverlay: Boolean = false,
    val mvpDirectMode: Boolean = false,
) {
    init {
        require(leftDeadZone >= 0f && leftDeadZone < 1f)
        require(rightDeadZone >= 0f && rightDeadZone < 1f)
        require(maxOutput in 0.1f..1.0f)
        require(rightSensX in 0.1f..3.0f && rightSensY in 0.1f..3.0f)
        require(responseCurve in 0.5f..3.0f)
        require(triggerReleaseThreshold >= 0f && triggerPressThreshold <= 1f && triggerReleaseThreshold < triggerPressThreshold)
        require(refreshRateHz in setOf(60, 90, 120))
        require(hapticsIntensity in 0f..1f)
    }
}

data class GameProfile(
    val packageName: String = TEST_PACKAGE,
    val name: String = "输入靶场",
    val mode: Mode = Mode.AUTO,
    val confirmed: Mode? = null,
    val layout: KeyboardLayout = Presets.create("WASD"),
    val centerX: Float = .25f, val centerY: Float = .32f,
    val radius: Float = .12f, val deadZone: Float = .12f, val sensitivity: Float = 1f, val analog: Boolean = false,
    val buttons: PadBindings = PadBindings(),
    val tuning: MappingTuning = MappingTuning(),
) {
    // Apply first-run defaults at runtime only. Switching off direct mode restores the stored layout.
    fun forMapping(): GameProfile =
        if (tuning.mvpDirectMode && centerX == 0.25f && centerY == 0.32f)
            copy(centerX = 0.16f, centerY = 0.74f, radius = 0.13f)
        else this

    companion object {
        const val TEST_PACKAGE = "io.petitpad.receiver"
        const val PLANET_PACKAGE = "com.miHoYo.Planet"
        fun planet() = GameProfile(
            packageName = PLANET_PACKAGE,
            name = "星布谷地",
            mode = Mode.KEYBOARD,
            layout = Presets.create("星布谷地"),
            centerX = 0.16f,
            centerY = 0.74f,
            radius = 0.13f,
            analog = true,
            tuning = MappingTuning(pcSchemeEnabled = true, pcHybridTouch = true, pcFullTouch = true),
        )
    }
}
