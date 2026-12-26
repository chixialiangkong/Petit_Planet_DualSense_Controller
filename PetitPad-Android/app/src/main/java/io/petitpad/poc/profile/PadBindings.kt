package io.petitpad.poc.profile

import android.view.KeyEvent.*

/** Names are stable profile keys. Wire order is shared only within one version of the APK. */
enum class PadButton(val label: String, val defaultKey: Int) {
    CROSS("×", KEYCODE_SPACE), SQUARE("□", KEYCODE_F), CIRCLE("○", KEYCODE_ESCAPE), TRIANGLE("△", KEYCODE_R),
    L1("L1", KEYCODE_SHIFT_LEFT), R1("R1", KEYCODE_CTRL_LEFT), L2("L2", KEYCODE_TAB), R2("R2", KEYCODE_E),
    UP("十字键 ↑", KEYCODE_M), DOWN("十字键 ↓", KEYCODE_Z), LEFT("十字键 ←", KEYCODE_T), RIGHT("十字键 →", KEYCODE_C),
    OPTIONS("Options", KEYCODE_ENTER), CREATE("Create", 0), L3("L3", 0), R3("R3", 0),
    LS_UP("左摇杆 ↑", KEYCODE_W), LS_DOWN("左摇杆 ↓", KEYCODE_S),
    LS_LEFT("左摇杆 ←", KEYCODE_A), LS_RIGHT("左摇杆 →", KEYCODE_D),
    RS_UP("右摇杆 ↑", 0), RS_DOWN("右摇杆 ↓", 0), RS_LEFT("右摇杆 ←", 0), RS_RIGHT("右摇杆 →", 0)
}

data class PadBindings(val overrides: Map<PadButton, Int> = emptyMap()) {
    operator fun get(button: PadButton) = overrides[button] ?: button.defaultKey
    fun wire() = PadButton.entries.map { get(it) }.toIntArray()
    fun assign(button: PadButton, key: Int) =
        PadBindings(if (key == button.defaultKey) overrides - button else overrides + (button to key))

    companion object {
        fun fromWire(codes: IntArray): PadBindings {
            require(codes.size == PadButton.entries.size)
            require(codes.all { it == 0 || PadTouch.isTouch(it) || it in Presets.codes.values })
            return PadBindings(PadButton.entries.associateWith { codes[it.ordinal] })
        }
    }
}
