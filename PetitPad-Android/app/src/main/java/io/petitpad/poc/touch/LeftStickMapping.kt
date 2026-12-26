package io.petitpad.poc.touch

import kotlin.math.hypot

/** Calibration measured on the Meizu 18 Pro exploration HUD at its current game layout. */
object LeftStickMapping {
    const val width = 3200
    const val height = 1440
    private const val centerX = 573f / width
    private const val centerY = 1039f / height
    private const val radius = 148f / height
    private const val deadZone = .17f

    fun center() = Point(centerX * width, centerY * height)

    fun project(rawX: Int, rawY: Int): Point? {
        val x = (rawX.coerceIn(0, 255) - 127.5f) / 127.5f
        val y = (rawY.coerceIn(0, 255) - 127.5f) / 127.5f
        val magnitude = hypot(x, y)
        if (magnitude <= deadZone) return null
        val distance = (magnitude.coerceAtMost(1f) - deadZone) / (1f - deadZone) * radius * height
        val center = center()
        return Point(center.x + x / magnitude * distance, center.y + y / magnitude * distance)
    }
}
