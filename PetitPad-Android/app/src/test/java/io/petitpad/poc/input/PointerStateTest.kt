package io.petitpad.poc.input

import org.junit.Assert.*
import org.junit.Test
import kotlin.math.hypot

class PointerStateTest {
    @Test fun indicesAndReuse() {
        var time = 0L
        val frames = mutableListOf<Frame>()
        val p = PointerStateManager({ ++time },frames::add)
        val xy = Point(10f,20f)
        p.update(5,xy)
        p.update(3,xy)
        p.update(5,null)
        p.update(4,xy)
        p.update(3,xy)
        p.update(4,null)
        p.update(3,null)
        assertEquals(listOf(0,1,0,1,0,1,0), frames.map { it.index })
        assertEquals(listOf(1,0), frames[3].contacts.map { it.id })
        assertTrue(frames.all { it.start == 1L })
        assertEquals(Phase.UP,frames.last().phase)
        repeat(80) { assertTrue(p.update(it,xy)); assertTrue(p.update(it,null)) }
    }

    @Test fun directions() {
        val zero = Point(0f,0f)
        val stick = Stick(zero,80f)
        assertEquals(zero,stick.position(.1f,0f))
        for (x in -1..1) for (y in -1..1) {
            val p = stick.position(x.toFloat(),y.toFloat())
            if (x != 0 || y != 0) assertEquals(80f,hypot(p.x,p.y),.001f)
            assertEquals(0f,p.x*y-p.y*x,.001f)
            assertTrue(p.x*x >= 0 && p.y*y >= 0)
        }
    }

    @Test fun cancelFailedGesture() {
        val p = PointerStateManager({0L}) { it.phase != Phase.JOIN }
        assertTrue(p.update(1,Point(1f,2f)))
        assertFalse(p.update(2,Point(2f,3f)))
        assertTrue(p.cancel())
        assertTrue(p.update(1,Point(1f,2f)))
    }
}
