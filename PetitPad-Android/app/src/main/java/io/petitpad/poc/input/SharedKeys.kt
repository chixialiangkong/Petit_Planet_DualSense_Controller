package io.petitpad.poc.input

/** Each on-screen button is a source. A code has one lifetime and one repeat timer. */
internal class SharedKeys(private val edge: (Int, Boolean) -> Unit) {
    private val sources = mutableMapOf<Int,Int>()
    operator fun contains(index: Int) = index in sources
    fun change(index: Int, code: Int, down: Boolean): Boolean {
        if (down == (index in sources)) return false
        if (down) {
            val first = code !in sources.values
            sources[index] = code
            if (first) edge(code, true)
        } else {
            val held = sources.remove(index)!!
            if (held !in sources.values) edge(held, false)
        }
        return true
    }
    fun clear() = sources.clear()
}
