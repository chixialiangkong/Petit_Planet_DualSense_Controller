package io.petitpad.poc.input

import android.os.SystemClock
import android.view.InputDevice
import android.view.MotionEvent
import android.view.KeyEvent.*

internal class MotionEventBackend(private val area: FloatArray,
                                  private val inject: (MotionEvent) -> Boolean) : InputBackend {
    private fun at(u: Float, v: Float) = Point(area[0]+u*area[2], area[1]+v*area[3])
    private val center = at(area[7],area[8])
    private val stick = Stick(center, minOf(area[2],area[3])*area[9], area[4],area[5])
    private val directions = mutableSetOf<Int>()
    private var last = center
    private val pointers = PointerStateManager(SystemClock::uptimeMillis, ::send)

    override fun key(code: Int, down: Boolean, repeat: Boolean): Boolean {
        if (code !in listOf(KEYCODE_W,KEYCODE_A,KEYCODE_S,KEYCODE_D)) {
            val pos = when (code) {
                in 1000..1079 -> at(area[10+(code-1000)*2],area[11+(code-1000)*2])
                KEYCODE_SPACE -> at(.75f,.32f)
                KEYCODE_SHIFT_LEFT -> at(.55f,.18f)
                else -> at(.50f + (code % 5)*.09f, .40f + (code % 3)*.05f)
            }
            return pointers.update(code, if (down) pos else null)
        }
        if (directions.isEmpty() && down && !pointers.update(-1, center)) return false
        if (down) directions.add(code) else directions.remove(code)
        val target = stick.position(axis(KEYCODE_D,KEYCODE_A), axis(KEYCODE_S,KEYCODE_W))
        if (!moveTo(target)) return false
        return directions.isNotEmpty() || pointers.update(-1,null)
    }

    // Ease large direction changes and give the input resampler a stationary final sample.
    private fun moveTo(target: Point): Boolean {
        if (target == last) return pointers.update(-1,target)
        val from = last
        if (kotlin.math.hypot(target.x-from.x,target.y-from.y) > 12f) {
            for (fraction in floatArrayOf(.5f,.83f,.96f)) {
                val step = Point(from.x+(target.x-from.x)*fraction,from.y+(target.y-from.y)*fraction)
                if (!pointers.update(-1,step)) return false
            }
        }
        last = target
        return pointers.update(-1,target) && pointers.update(-1,target)
    }

    fun contact(slot: Int, position: Point?) = pointers.update(slot, position)

    private var held = false

    fun vector(x: Float, y: Float, active: Boolean): Boolean {
        require(x in -1f..1f && y in -1f..1f)
        val target = if (active) stick.position(x,y) else center
        if (target == center) {
            if (!held) return true
            held = false
            return moveTo(center) && pointers.update(-1,null)
        }
        if (!held && !pointers.update(-1,center)) return false
        held = true
        return moveTo(target)
    }

    private fun axis(plus: Int, minus: Int) =
        (if (plus in directions) 1f else 0f) - (if (minus in directions) 1f else 0f)

    private fun send(frame: Frame): Boolean {
        val action = when (frame.phase) {
            Phase.DOWN -> MotionEvent.ACTION_DOWN
            Phase.MOVE -> MotionEvent.ACTION_MOVE
            Phase.UP -> MotionEvent.ACTION_UP
            Phase.CANCEL -> MotionEvent.ACTION_CANCEL
            Phase.JOIN -> MotionEvent.ACTION_POINTER_DOWN
            Phase.LEAVE -> MotionEvent.ACTION_POINTER_UP
        } or (frame.index shl MotionEvent.ACTION_POINTER_INDEX_SHIFT)
        val props = frame.contacts.map { contact ->
            MotionEvent.PointerProperties().apply {
                id = contact.id
                toolType = MotionEvent.TOOL_TYPE_FINGER
            }
        }.toTypedArray()
        val coords = frame.contacts.mapIndexed { index, contact ->
            MotionEvent.PointerCoords().apply {
                x = contact.position.x
                y = contact.position.y
                pressure = if (frame.phase == Phase.UP ||
                    (frame.phase == Phase.LEAVE && index == frame.index)) 0f else 1f
                size = .05f
            }
        }.toTypedArray()
        val event = MotionEvent.obtain(frame.start,frame.time,action,props.size,props,coords,
            0,0,1f,1f,0,0,InputDevice.SOURCE_TOUCHSCREEN,0)
        return try { inject(event) } finally { event.recycle() }
    }

    override fun release(): Boolean {
        directions.clear()
        return pointers.cancel()
    }
}
