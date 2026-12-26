package io.petitpad.poc.input

import io.petitpad.poc.profile.Mode

internal object InputRouter {
    fun resolve(requested: Mode, confirmed: Mode?): Mode? = when (requested) {
        Mode.KEYBOARD,Mode.TOUCH -> requested
        Mode.AUTO -> confirmed?.takeUnless { it == Mode.AUTO }
    }

    fun direction(code: Int): Int? = when (code) {
        19,51 -> 51
        20,47 -> 47
        21,29 -> 29
        22,32 -> 32
        else -> null
    }

    // Two identical keyboard outputs can have independent touch destinations.
    fun output(touch: Boolean, code: Int, index: Int): Int =
        if (!touch || code < 0) code else direction(code) ?: (1000+index)
}
