package io.petitpad.poc

import io.petitpad.poc.controller.AxisNormalizer
import io.petitpad.poc.touch.Action
import io.petitpad.poc.touch.Point
import io.petitpad.poc.touch.Sample
import io.petitpad.poc.touch.TouchCase
import io.petitpad.poc.touch.TouchTrace
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ProbeTest {
    @Test fun stickHandlesDeadZoneAndAsymmetricRanges() {
        assertEquals(0f, AxisNormalizer.stick(.02f, -2f, 1f, .04f), 0f)
        assertEquals(-.5f, AxisNormalizer.stick(-1f, -2f, 1f, .04f), 0f)
        assertEquals(1f, AxisNormalizer.stick(1.2f, -2f, 1f, .04f), 0f)
        assertEquals(0f, AxisNormalizer.stick(127.5f, 0f, 255f, 1f), 0f)
    }

    @Test fun triggerNormalizesNonzeroMinimumAndRejectsBadRanges() {
        assertEquals(.5f, AxisNormalizer.trigger(5f, 3f, 7f), 0f)
        assertEquals(0f, AxisNormalizer.trigger(Float.NaN, 0f, 1f), 0f)
        assertEquals(0f, AxisNormalizer.trigger(1f, 1f, 1f), 0f)
    }

    @Test fun stationaryStrokeDistinguishesTapAndHold() {
        val point = listOf(Sample(9, Point(.26f, .25f)))
        val tap = TouchTrace().apply {
            record(Action.DOWN, 9, point, 0)
            record(Action.UP, 9, point, 80)
        }
        val hold = TouchTrace().apply {
            record(Action.DOWN, 9, point, 0)
            record(Action.UP, 9, point, 850)
        }
        assertTrue(tap.matches(TouchCase.TAP))
        assertFalse(tap.matches(TouchCase.HOLD))
        assertTrue(hold.matches(TouchCase.HOLD))
    }

    @Test fun bothPointersMoveAndSurvivorContinuesAfterRelease() {
        assertTrue(multiTrace(moveSurvivor = true).matches(TouchCase.MULTI))
        assertFalse(multiTrace(moveSurvivor = false).matches(TouchCase.MULTI))
    }

    @Test fun cancelledTraceDoesNotPass() {
        val trace = multiTrace(moveSurvivor = true)
        trace.record(Action.CANCEL, 5, emptyList(), 1200)
        assertFalse(trace.matches(TouchCase.MULTI))
    }

    private fun multiTrace(moveSurvivor: Boolean): TouchTrace = TouchTrace().apply {
        fun first(x: Float) = Sample(5, Point(x, .25f))
        fun second(x: Float) = Sample(12, Point(x, .75f))
        record(Action.DOWN, 5, listOf(first(.26f)), 0)
        record(Action.POINTER_DOWN, 12, listOf(first(.33f), second(.74f)), 230)
        record(Action.MOVE, 5, listOf(first(.52f), second(.45f)), 600)
        record(Action.POINTER_UP, 12, listOf(first(.57f), second(.30f)), 850)
        if (moveSurvivor) record(Action.MOVE, 5, listOf(first(.66f)), 1080)
        record(Action.UP, 5, listOf(Sample(5, Point(.70f, .43f))), 1180)
    }
}
