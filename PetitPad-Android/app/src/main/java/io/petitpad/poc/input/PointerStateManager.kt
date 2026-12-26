package io.petitpad.poc.input

import kotlin.math.hypot

internal data class Point(val x: Float, val y: Float)
internal data class Contact(val id: Int, val position: Point)
internal enum class Phase { DOWN, MOVE, UP, JOIN, LEAVE, CANCEL }
internal data class Frame(val start: Long, val time: Long, val phase: Phase,
                          val index: Int, val contacts: List<Contact>, val dragThresholdPx: Float = 0f,
                          val relativeMotion: Boolean = false)

internal class PointerStateManager(private val clock: () -> Long, private val send: (Frame) -> Boolean) {
    private val points = linkedMapOf<Int, Contact>()
    private var start = 0L

    private fun emit(phase: Phase, index: Int) =
        send(Frame(start, clock(), phase, index, points.values.toList()))

    fun update(slot: Int, position: Point?): Boolean {
        val old = points[slot]
        if (position == null) {
            if (old == null) return true
            val phase = if (points.size == 1) Phase.UP else Phase.LEAVE
            if (!emit(phase, points.keys.indexOf(slot))) return false
            points.remove(slot)
            return true
        }
        if (!position.x.isFinite() || !position.y.isFinite()) return false
        if (old != null) {
            points[slot] = old.copy(position = position)
            return emit(Phase.MOVE, 0)
        }
        if (points.size >= 16) return false
        if (points.isEmpty()) start = clock()
        val id = (0..31).first { candidate -> points.values.none { it.id == candidate } }
        points[slot] = Contact(id, position)
        return emit(if (points.size == 1) Phase.DOWN else Phase.JOIN, points.size - 1)
    }

    fun cancel(): Boolean {
        if (points.isEmpty()) return true
        if (!emit(Phase.CANCEL, 0)) return false
        points.clear()
        return true
    }
}

internal class Stick(private val center: Point, private val radius: Float,
                     private val deadZone: Float = .15f, private val gain: Float = 1f) {
    init { require(radius > 0 && gain > 0 && deadZone >= 0 && deadZone < 1) }

    fun position(x: Float, y: Float): Point {
        val length = hypot(x,y)
        if (length <= deadZone) return center
        val scale = ((length-deadZone)/(1f-deadZone)*gain).coerceAtMost(1f)*radius/length
        return Point(center.x + x*scale, center.y + y*scale)
    }
}
