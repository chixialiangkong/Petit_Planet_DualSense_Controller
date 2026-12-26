package io.petitpad.poc.input

import io.petitpad.poc.profile.PadBindings
import io.petitpad.poc.profile.PadButton
import io.petitpad.poc.profile.PadButton.*

/** Track physical sources, so releasing one of two buttons mapped to F cannot cancel the other. */
internal class DualSenseKeys(
    private val bindings: PadBindings = PadBindings(),
    private val send: (Int, Boolean) -> Boolean
) {
    private val held = mutableMapOf<String, PadButton>()

    fun accept(line: String): Boolean {
        if ("SYN_DROPPED" in line) return false
        val event = line.indexOf("EV_")
        if (event < 0) return true
        val key = line.startsWith("KEY", event+3)
        if (!key && !line.startsWith("ABS", event+3)) return true
        var start = event+6
        while (start < line.length && line[start].isWhitespace()) start++
        var end = start
        while (end < line.length && !line[end].isWhitespace()) end++
        var offset = end
        while (offset < line.length && line[offset].isWhitespace()) offset++
        if (offset == line.length) return true
        val code = line.substring(start,end)
        if (key) {
            val button = when (code) {
                "BTN_GAMEPAD", "BTN_SOUTH", "BTN_A" -> CROSS
                "BTN_EAST", "BTN_B" -> CIRCLE
                "BTN_WEST", "BTN_Y" -> SQUARE
                "BTN_NORTH", "BTN_X" -> TRIANGLE
                "BTN_TL" -> L1
                "BTN_TR" -> R1
                "BTN_TL2" -> L2
                "BTN_TR2" -> R2
                "BTN_THUMBL" -> L3
                "BTN_THUMBR" -> R3
                "BTN_SELECT" -> CREATE
                "BTN_START" -> OPTIONS
                "BTN_DPAD_UP" -> UP
                "BTN_DPAD_DOWN" -> DOWN
                "BTN_DPAD_LEFT" -> LEFT
                "BTN_DPAD_RIGHT" -> RIGHT
                else -> return true
            }
            return when {
                line.startsWith("DOWN", offset) || line.startsWith("00000001", offset) -> change(button.name, button)
                line.startsWith("UP", offset) || line.startsWith("00000000", offset) -> change(button.name, null)
                else -> true
            }
        }
        var raw = 0
        val first = offset
        while (offset < line.length && !line[offset].isWhitespace()) {
            if (offset - first >= 8) return false
            val digit = line[offset++].digitToIntOrNull(16) ?: return true
            raw = (raw shl 4) or digit
        }
        return when (code) {
            "ABS_X" -> axis(code, raw, LS_LEFT, LS_RIGHT)
            "ABS_Y" -> axis(code, raw, LS_UP, LS_DOWN)
            "ABS_RX" -> axis(code, raw, RS_LEFT, RS_RIGHT)
            "ABS_RY" -> axis(code, raw, RS_UP, RS_DOWN)
            "ABS_HAT0X" -> hat(code, raw, LEFT, RIGHT)
            "ABS_HAT0Y" -> hat(code, raw, UP, DOWN)
            "ABS_Z", "ABS_RZ" -> {
                if (raw !in 0..255) return false
                val button = if (code == "ABS_Z") L2 else R2
                change(code, button.takeIf { raw >= if (code in held) 45 else 85 })
            }
            else -> true
        }
    }

    private fun hat(source: String, raw: Int, negative: PadButton, positive: PadButton) =
        when (raw) {
            -1 -> change(source, negative)
            1 -> change(source, positive)
            0 -> change(source, null)
            else -> false
        }

    private fun axis(source: String, raw: Int, negative: PadButton, positive: PadButton): Boolean {
        if (raw !in 0..255) return false
        val delta = raw - 128
        return change(source, when {
            delta <= -(if (held[source] == negative) 30 else 46) -> negative
            delta >= (if (held[source] == positive) 30 else 46) -> positive
            else -> null
        })
    }

    private fun change(source: String, button: PadButton?): Boolean {
        val previous = held[source]
        if (previous == button) return true
        val old = previous?.let { bindings[it] } ?: 0
        val next = button?.let { bindings[it] } ?: 0
        held.remove(source)
        if (old != next) {
            if (old != 0 && held.values.none { bindings[it] == old } && !send(old, false)) return false
            if (next != 0 && held.values.none { bindings[it] == next } && !send(next, true)) return false
        }
        if (button != null) held[source] = button
        return true
    }
}
