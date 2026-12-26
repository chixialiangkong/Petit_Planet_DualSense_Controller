package io.petitpad.poc.profile

import io.petitpad.poc.profile.PadButton.*
import kotlin.math.roundToInt

/** Screen fractions in thousandths, on a full landscape display. Keep outside key codes. */
internal object PadTouch {
    const val PAN_UP = -4
    const val PAN_DOWN = -3
    const val PAN_LEFT = -2
    const val PAN_RIGHT = -1
    private const val BASE = 10000
    private const val SCALE = 1001
    fun point(x: Float, y: Float): Int {
        require(x in 0f..1f && y in 0f..1f)
        return BASE + (x*1000).roundToInt()*SCALE + (y*1000).roundToInt()
    }
    fun isPoint(code: Int) = code in BASE until BASE + SCALE*SCALE
    fun isTouch(code: Int) = isPoint(code) || code in PAN_UP..PAN_RIGHT
    fun x(code: Int) = ((code-BASE)/SCALE)/1000f
    fun y(code: Int) = ((code-BASE)%SCALE)/1000f

    // Calibrated from the Meizu 18 Pro exploration HUD. No menu recognition.
    val planet = PadBindings(mapOf(
        CROSS to point(.788f,.818f), SQUARE to point(.950f,.072f),
        TRIANGLE to point(.069f,.189f), OPTIONS to point(.053f,.064f),
        RS_LEFT to PAN_LEFT, RS_RIGHT to PAN_RIGHT, RS_UP to PAN_UP, RS_DOWN to PAN_DOWN
    ))
    val labels = mapOf("跑步" to planet[CROSS], "背包" to planet[SQUARE],
        "任务" to planet[TRIANGLE], "左上角" to planet[OPTIONS],
        "滑动↑" to PAN_UP, "滑动↓" to PAN_DOWN, "滑动←" to PAN_LEFT, "滑动→" to PAN_RIGHT)


}
