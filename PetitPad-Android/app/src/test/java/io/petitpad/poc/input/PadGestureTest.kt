package io.petitpad.poc.input

import io.petitpad.poc.profile.*
import io.petitpad.poc.profile.PadButton.*
import org.junit.Assert.*
import org.junit.Test

class PadGestureTest {
    private val frames = mutableListOf<Frame>()
    private val pointers = PointerStateManager({ 1L }, frames::add)
    private val pad = PadGesture(3200,1440,pointers::update)
    private val preset = PadTouch.planet

    @Test fun pureKeyboardDefaultAndExplicitMixedPreset() {
        assertEquals(PadBindings(),GameProfile.planet().buttons)
        assertFalse(GameProfile.planet().buttons.wire().any(PadTouch::isTouch))
        assertEquals(8, preset.wire().count(PadTouch::isTouch))
        val custom = PadBindings().assign(CROSS, 35).assign(RS_RIGHT, 44).assign(SQUARE,0)
        assertArrayEquals(custom.wire(), PadBindings.fromWire(custom.wire()).wire())
        assertArrayEquals(preset.wire(), PadBindings.fromWire(preset.wire()).wire())
    }

    @Test fun pointsWithinBoundsAndUnknownCodesRejected() {
        for (x in listOf(0f,.05f,.999f,1f)) for (y in listOf(0f,.998f,1f)) {
            val code = PadTouch.point(x,y)
            assertEquals(x,PadTouch.x(code),.00051f)
            assertEquals(y,PadTouch.y(code),.00051f)
            assertTrue(pad.change(code,true))
            val pos = frames.last().contacts.single().position
            assertTrue(pos.x in 0f..3199f && pos.y in 0f..1439f)
            assertTrue(pad.change(code,false))
        }
        for (bad in listOf(Int.MIN_VALUE,-5,9999,1012001,Int.MAX_VALUE)) {
            val invalid = preset.wire().also { it[0] = bad }
            assertTrue(runCatching { PadBindings.fromWire(invalid) }.isFailure)
        }
        assertTrue(runCatching { PadTouch.point(Float.NaN,1f) }.isFailure)
    }

    @Test fun meizuLabelsWithHeldMovementRunAndPan() {
        val keyboard = mutableListOf<Pair<Int,Boolean>>()
        val keys = DualSenseKeys(preset) { code, down ->
            if (PadTouch.isTouch(code)) pad.change(code,down) else keyboard.add(code to down)
        }
        for (line in listOf("EV_ABS ABS_Y 00000000","EV_KEY BTN_GAMEPAD DOWN",
            "EV_ABS ABS_RX 000000ff","EV_ABS ABS_RY 00000000")) assertTrue(keys.accept(line))
        val run = frames.first().contacts.single()
        assertEquals(2521f,run.position.x,2f)
        assertEquals(1177f,run.position.y,2f)
        repeat(60) {
            assertTrue(pad.step())
            assertEquals(run, frames.last().contacts.first())
        }
        assertTrue(keys.accept("EV_KEY BTN_GAMEPAD UP"))
        assertEquals(Phase.LEAVE,frames.last().phase)
        assertTrue(keys.accept("EV_ABS ABS_RX 00000080"))
        assertTrue(keys.accept("EV_ABS ABS_RY 00000080"))
        assertTrue(keys.accept("EV_ABS ABS_Y 00000080"))
        assertFalse(pad.moving)
        assertEquals(Phase.UP,frames.last().phase)
        assertEquals(listOf(51 to true,51 to false),keyboard)
    }

    @Test fun sharedTouchAndDisconnect() {
        val keys = DualSenseKeys(preset.assign(R1, preset[CROSS]),pad::change)
        for (line in listOf("EV_KEY BTN_A 00000001","EV_KEY BTN_TR DOWN","EV_KEY BTN_A 00000000",
            "EV_KEY BTN_WEST DOWN")) assertTrue(keys.accept(line))
        assertTrue(pointers.cancel())
        assertEquals(listOf(Phase.DOWN,Phase.JOIN,Phase.CANCEL),frames.map { it.phase })
        assertEquals(2,frames.last().contacts.size)
    }

    @Test fun restingStickSamplesDoNotSendAnything() {
        val input = DualSenseKeys(preset) { _, _ -> fail("unexpected event"); false }
        repeat(10000) {
            assertTrue(input.accept("[  260181.314604] EV_ABS       ABS_X                00000081   "))
            assertTrue(input.accept("EV_ABS ABS_RY 00000080"))
            assertTrue(input.accept("EV_SYN SYN_REPORT 00000000"))
        }
        assertFalse(input.accept("EV_SYN SYN_DROPPED 00000000"))
    }
}
