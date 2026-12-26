package io.petitpad.poc.controller

import android.view.KeyEvent

enum class GamepadButton {
    SOUTH, EAST, WEST, NORTH,
    DPAD_UP, DPAD_DOWN, DPAD_LEFT, DPAD_RIGHT,
    LB, RB, LT, RT,
    L3, R3,
    START, SELECT, GUIDE,
}

enum class CaptureChannel(val label: String) {
    FOREGROUND_ACTIVITY("前台测试捕获"),
    SHELL_EVDEV("后台 Shell 输入节点捕获"),
    ACCESSIBILITY_API34("无障碍服务捕获 (Android 14+)"),
}

data class UnifiedGamepadSample(
    val deviceId: Int,
    val profile: ControllerProfile,
    val transport: ControllerTransport,
    val channel: CaptureChannel,
    val timestampMs: Long,
    val leftX: Float = 0f,
    val leftY: Float = 0f,
    val rightX: Float = 0f,
    val rightY: Float = 0f,
    val leftTrigger: Float = 0f,
    val rightTrigger: Float = 0f,
    val buttons: Set<GamepadButton> = emptySet(),
)

interface ControllerInputSource {
    val channel: CaptureChannel
    fun start(listener: (UnifiedGamepadSample) -> Unit)
    fun stop()
}

/**
 * Normalizes Android KeyEvents, MotionEvents, and Linux evdev values into UnifiedGamepadSample.
 * Handles Xbox vs Nintendo face layouts, hat axes, analog vs digital triggers, and axis inversion.
 */
object ControllerNormalizer {
    fun mapAndroidKeyCode(keyCode: Int, layout: ButtonLayoutFamily, normalizeNintendoToPositional: Boolean = false): GamepadButton? {
        return when (keyCode) {
            KeyEvent.KEYCODE_BUTTON_A -> if (normalizeNintendoToPositional && layout.swapFaceNintendo) GamepadButton.EAST else GamepadButton.SOUTH
            KeyEvent.KEYCODE_BUTTON_B -> if (normalizeNintendoToPositional && layout.swapFaceNintendo) GamepadButton.SOUTH else GamepadButton.EAST
            KeyEvent.KEYCODE_BUTTON_X -> if (normalizeNintendoToPositional && layout.swapFaceNintendo) GamepadButton.NORTH else GamepadButton.WEST
            KeyEvent.KEYCODE_BUTTON_Y -> if (normalizeNintendoToPositional && layout.swapFaceNintendo) GamepadButton.WEST else GamepadButton.NORTH
            KeyEvent.KEYCODE_DPAD_UP -> GamepadButton.DPAD_UP
            KeyEvent.KEYCODE_DPAD_DOWN -> GamepadButton.DPAD_DOWN
            KeyEvent.KEYCODE_DPAD_LEFT -> GamepadButton.DPAD_LEFT
            KeyEvent.KEYCODE_DPAD_RIGHT -> GamepadButton.DPAD_RIGHT
            KeyEvent.KEYCODE_BUTTON_L1 -> GamepadButton.LB
            KeyEvent.KEYCODE_BUTTON_R1 -> GamepadButton.RB
            KeyEvent.KEYCODE_BUTTON_L2 -> GamepadButton.LT
            KeyEvent.KEYCODE_BUTTON_R2 -> GamepadButton.RT
            KeyEvent.KEYCODE_BUTTON_THUMBL -> GamepadButton.L3
            KeyEvent.KEYCODE_BUTTON_THUMBR -> GamepadButton.R3
            KeyEvent.KEYCODE_BUTTON_START -> GamepadButton.START
            KeyEvent.KEYCODE_BUTTON_SELECT -> GamepadButton.SELECT
            KeyEvent.KEYCODE_BUTTON_MODE -> GamepadButton.GUIDE
            else -> null
        }
    }

    fun normalizeEvdevAxis(raw: Int, min: Int, max: Int, invert: Boolean = false): Float {
        if (max <= min) return 0f
        val center = (min.toDouble() + max.toDouble()) / 2.0
        val half = (max.toDouble() - min.toDouble()) / 2.0
        if (half <= 0.0) return 0f
        val normalized = ((raw.toDouble() - center) / half).toFloat().coerceIn(-1f, 1f)
        return if (invert) -normalized else normalized
    }

    fun normalizeEvdevTrigger(raw: Int, min: Int, max: Int): Float {
        if (max <= min) return 0f
        return ((raw.toDouble() - min.toDouble()) / (max.toDouble() - min.toDouble())).toFloat().coerceIn(0f, 1f)
    }

    fun normalizeHat(value: Float): Int = when {
        value > 0.5f -> 1
        value < -0.5f -> -1
        else -> 0
    }
}
