package io.petitpad.poc.controller

data class Dpad(val x: Int = 0, val y: Int = 0)

data class ControllerState(
    val leftStickX: Float = 0f,
    val leftStickY: Float = 0f,
    val rightStickX: Float = 0f,
    val rightStickY: Float = 0f,
    val leftTrigger: Float = 0f,
    val rightTrigger: Float = 0f,
    val buttonSouth: Boolean = false,
    val buttonEast: Boolean = false,
    val buttonWest: Boolean = false,
    val buttonNorth: Boolean = false,
    val dpad: Dpad = Dpad(),
    val leftShoulder: Boolean = false,
    val rightShoulder: Boolean = false,
    val leftStickButton: Boolean = false,
    val rightStickButton: Boolean = false,
    val options: Boolean = false,
    val share: Boolean = false,
    val ps: Boolean = false,
    val touchpad: Boolean? = null,
)

object AxisNormalizer {
    fun stick(value: Float, min: Float, max: Float, flat: Float): Float {
        if (!value.isFinite() || min >= max) return 0f
        val center = if (min < 0 && max > 0) 0f else (min + max) / 2
        val offset = value - center
        if (kotlin.math.abs(offset) <= flat) return 0f
        val extent = if (offset < 0) center - min else max - center
        return (offset / extent).coerceIn(-1f, 1f)
    }

    fun trigger(value: Float, min: Float, max: Float): Float =
        if (value.isFinite() && max > min) ((value - min) / (max - min)).coerceIn(0f, 1f)
        else 0f
}
