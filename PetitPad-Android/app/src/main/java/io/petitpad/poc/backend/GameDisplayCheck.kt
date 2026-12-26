package io.petitpad.poc.backend

import io.petitpad.poc.touch.LeftStickMapping

object GameDisplayCheck {
    const val packageName = "com.miHoYo.Planet"
    private val display = Regex("""^Display: mDisplayId=(\d+)\b""")
    private val size = Regex("""\bcur=(\d+)x(\d+)\b""")
    private val focus = Regex("""^mCurrentFocus=Window\{\S+ u\d+ com\.miHoYo\.Planet/""")

    fun calibratedGameInFocus(lines: Sequence<String>): Boolean {
        var primary = false
        var calibrated = false
        var focused = false
        for (line in lines) {
            val text = line.trim()
            val id = display.find(text)?.groupValues?.get(1)
            if (id != null) {
                if (primary) break
                primary = id == "0"
            }
            if (!primary) continue
            if (text.startsWith("init=")) {
                val dimensions = size.find(text)?.groupValues
                calibrated = dimensions?.get(1)?.toIntOrNull() == LeftStickMapping.width &&
                    dimensions?.get(2)?.toIntOrNull() == LeftStickMapping.height
            } else if (text.startsWith("mCurrentFocus=")) {
                focused = focus.containsMatchIn(text)
            }
        }
        return calibrated && focused
    }
}
