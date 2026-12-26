package io.petitpad.poc.input

import io.petitpad.poc.profile.PadTouch
import io.petitpad.poc.profile.PadTouch.PAN_UP
import io.petitpad.poc.profile.PadTouch.PAN_DOWN
import io.petitpad.poc.profile.PadTouch.PAN_LEFT
import io.petitpad.poc.profile.PadTouch.PAN_RIGHT
import kotlin.math.hypot

/** Called under the input session lock. One drag pointer plus independent held buttons. */
internal class PadGesture(private val width: Int, private val height: Int,
                          private val contact: (Int, Point?) -> Boolean) {
    init { require(width >= height && height > 0) }
    private val origin = Point(width*.65f, height*.52f)
    private var cursor = origin
    private val directions = mutableSetOf<Int>()
    private val slot = -10
    val moving get() = directions.isNotEmpty()

    fun change(code: Int, down: Boolean): Boolean {
        require(PadTouch.isTouch(code))
        if (PadTouch.isPoint(code)) {
            val point = Point(PadTouch.x(code)*(width-1), PadTouch.y(code)*(height-1))
            return contact(code, if (down) point else null)
        }
        val active = moving
        if (down) directions.add(code) else directions.remove(code)
        if (!moving) return contact(slot, null)
        if (!active) {
            cursor = origin
            if (!contact(slot, origin)) return false
            return step()
        }
        return true
    }

    fun step(): Boolean {
        if (!moving) return true
        fun axis(plus: Int, minus: Int) = (if (plus in directions) 1 else 0) - (if (minus in directions) 1 else 0)
        val dx = axis(PAN_RIGHT, PAN_LEFT).toFloat()
        val dy = axis(PAN_DOWN, PAN_UP).toFloat()
        val length = hypot(dx,dy)
        if (length == 0f) return true
        val speed = height*.019f/length
        val next = Point(cursor.x+dx*speed, cursor.y+dy*speed)
        if (hypot(next.x-origin.x,next.y-origin.y) > minOf(height*.24f,width*.18f)) {
            cursor = origin
            return contact(slot,null) && contact(slot,origin)
        }
        cursor = next
        return contact(slot,next)
    }
}
