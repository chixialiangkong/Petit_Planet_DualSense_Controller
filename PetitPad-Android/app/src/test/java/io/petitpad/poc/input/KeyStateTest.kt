package io.petitpad.poc.input

import org.junit.Assert.*
import org.junit.Test

class KeyStateTest {
    @Test fun comboAndRepeat() {
        val events = mutableListOf<Stroke>()
        var now = 0L
        val state = KeyStateManager({ ++now }, events::add)
        state.change(51, true)
        state.change(51, true)
        state.change(59, true)
        state.change(51, true, true)
        state.change(51, false)
        state.release()
        assertEquals(listOf(51,59,51,51,59), events.map { it.code })
        assertEquals(listOf(1L,2L,1L,1L,2L), events.map { it.start })
        assertEquals(1, events[2].repeat)
        assertEquals(setOf(59), events[3].active)
        assertTrue(events.last().active.isEmpty())
    }

    @Test fun failedUpRetried() {
        var attempts = 0
        val state = KeyStateManager({ 0L }) { it.down || ++attempts >= 3 }
        state.change(51, true)
        assertTrue(state.release())
        assertEquals(3, attempts)
        assertFalse(state.change(51,true,true))
    }
}
