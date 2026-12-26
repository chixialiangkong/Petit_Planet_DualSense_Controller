package io.petitpad.poc.input

internal data class Stroke(val code: Int, val down: Boolean, val start: Long, val time: Long,
                           val repeat: Int, val active: Set<Int>)

internal class KeyStateManager(private val clock: () -> Long, private val emit: (Stroke) -> Boolean) {
    private val held = linkedMapOf<Int, Stroke>()

    fun change(code: Int, down: Boolean, repeat: Boolean = false): Boolean {
        val previous = held[code]
        if (repeat && previous == null) return false
        if (!repeat && down == (previous != null)) return true
        val time = clock()
        val active = if (down) held.keys + code else held.keys - code
        val next = Stroke(code, down, previous?.start ?: time, time,
            if (repeat) (previous?.repeat ?: 0) + 1 else 0, active)
        // A timeout may occur after dispatch. Keep uncertain downs eligible for cleanup.
        if (down) held[code] = next
        if (!emit(next)) return false
        if (!down) held.remove(code)
        return true
    }

    fun release(canRetry: () -> Boolean = { true }): Boolean {
        repeat(3) { attempt ->
            if (attempt > 0 && !canRetry()) return false
            for (code in held.keys.toList().asReversed()) runCatching { change(code, false) }
            if (held.isEmpty()) return true
        }
        return false
    }
}
