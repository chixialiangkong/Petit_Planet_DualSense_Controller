package io.petitpad.poc.touch

import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.profile.ContentRect
import org.junit.Assert.*
import org.junit.Test
import kotlin.math.abs

class RightStickCameraTest {
    private var now = 100L
    private val frames = mutableListOf<Frame>()
    private var reject: Phase? = null
    private val rect = ContentRect(0f, 0f, 2400f, 1080f, 1)
    private fun camera(curve: Float = 1f) = TouchExecutionSession(
        TouchGeometryConfig(recenterGapMs = 8L, responseCurve = curve),
        rect, { now }, { frames.add(it); it.phase != reject },
    )
    private fun step(c: TouchExecutionSession, elapsed: Long = 16L): Boolean {
        now += elapsed
        return c.stepCamera(now)
    }
    private fun x() = frames.last().contacts.single().position.x
    private fun y() = frames.last().contacts.single().position.y

    @Test fun duplicatesAndPollingFrequencyDoNotChangeDistance() {
        for (interval in listOf(1, 2, 4, 8, 16)) {
            val c = camera()
            frames.clear()
            val start = now
            c.updateCameraStick(.6f, 0f, now)
            val origin = x()
            for (ms in 1..480) {
                now = start + ms
                if (ms % interval == 0) repeat(2) { c.updateCameraStick(.6f, 0f, now) }
                if (ms % 16 == 0) c.stepCamera(now)
            }
            assertEquals(777.6f * (.45f / .85f) * .48f, x() - origin, .1f)
            assertEquals(30, frames.count { it.phase == Phase.MOVE })
            c.updateCameraStick(0f, 0f, now)
        }
    }

    @Test fun driftNearThresholdDoesNotRepeatedlyLiftOrRotate() {
        val c = camera()
        c.updateCameraStick(.5f, 0f, now)
        step(c)
        val stop = x()
        frames.clear()
        repeat(32) {
            now += 4
            c.updateCameraStick(if (it % 2 == 0) .149f else .151f, 0f, now)
            if (it % 4 == 0) c.stepCamera(now)
        }
        assertTrue(frames.none { it.phase == Phase.DOWN })
        assertTrue(frames.all { abs(it.contacts.single().position.x - stop) < .01f })
        c.updateCameraStick(0f, 0f, now)
        assertEquals(0, c.activeTouchCount)
    }

    @Test fun verySlowDiagonalAccumulatesFractionsWithoutRepeatedStationaryMoves() {
        val c = camera(3f)
        val axis = .17f / kotlin.math.sqrt(2f)
        c.updateCameraStick(axis, axis, now)
        val x0 = x()
        val y0 = y()
        repeat(4000) { step(c, 8) }
        assertEquals(.229f, x() - x0, .04f)
        assertEquals(x() - x0, y() - y0, .001f)
        assertTrue(frames.size < 20)
        assertTrue(frames.zipWithNext().all { (a,b) -> b.contacts.single().position.x > a.contacts.single().position.x })
    }

    @Test fun reversalAndQuarterTurnDoNotCarryPreviousVelocity() {
        val c = camera()
        c.updateCameraStick(1f, 0f, now)
        step(c)
        val before = x()
        c.updateCameraStick(-1f, 0f, now)
        step(c)
        assertEquals(777.6f * .016f, before - x(), .01f)
        val turn = x()
        c.updateCameraStick(0f, 1f, now)
        step(c)
        assertEquals(turn, x(), .01f)
    }

    @Test fun restartUsesLatestHeadingAndExcludesLiftTime() {
        val c = camera()
        c.updateCameraStick(1f, 0f, now)
        val first = x()
        repeat(150) { if (c.activeTouchCount > 0) step(c) }
        assertEquals(Phase.UP, frames.last().phase)
        now += 4
        c.updateCameraStick(-1f, 0f, now)
        assertEquals(0, c.activeTouchCount)
        step(c, 100)
        assertEquals(Phase.DOWN, frames.last().phase)
        val restarted = x()
        assertTrue(restarted > first + 100f)
        step(c, 8)
        assertEquals(777.6f * .008f, restarted - x(), .01f)
        c.updateCameraStick(0f, 0f, now)
        assertEquals(0, c.activeTouchCount)
    }

    @Test fun minuteLongPanNeverMovesBackwardsOrCrossesLiftGap() {
        for (interval in listOf(8L, 11L, 16L)) {
            val c = camera()
            frames.clear()
            c.updateCameraStick(1f, 0f, now)
            repeat((60000 / interval).toInt()) { assertTrue(step(c, interval)) }
            c.updateCameraStick(0f, 0f, now)
            var distance = 0f
            for ((a,b) in frames.zipWithNext()) {
                if (b.phase == Phase.DOWN) {
                    assertEquals(Phase.UP, a.phase)
                    assertTrue(b.time - a.time >= 8L)
                } else if (b.phase == Phase.MOVE) {
                    val dx = b.contacts.single().position.x - a.contacts.single().position.x
                    assertTrue("bad camera delta $dx at $interval ms", dx > 0f && dx <= .7776f * interval + .01f)
                    distance += dx
                }
            }
            assertTrue(distance in 44000f..46700f)
            assertEquals(0, c.activeTouchCount)
        }
    }

    @Test fun flickShorterThanOneTickStillProducesOneBoundedSwipe() {
        val c = camera()
        c.updateCameraStick(1f, 0f, now)
        now += 6L
        c.updateCameraStick(0f, 0f, now)
        assertEquals(listOf(Phase.DOWN, Phase.MOVE, Phase.UP), frames.map { it.phase })
        assertEquals(.7776f * 6f, x() - frames.first().contacts.single().position.x, .01f)
        assertFalse(c.isCameraTouching)
    }

    @Test fun releaseDuringRecenterPreventsDelayedRestart() {
        val c = camera()
        c.updateCameraStick(1f, 0f, now)
        repeat(100) { if (c.activeTouchCount > 0) step(c) }
        assertEquals(Phase.UP, frames.last().phase)
        now += 2
        c.updateCameraStick(0f, 0f, now)
        frames.clear()
        repeat(10) { step(c) }
        assertTrue(frames.isEmpty())
        assertFalse(c.isCameraTouching)
    }

    @Test fun failedCameraEdgesRetryAndReleaseCannotRestart() {
        val c = camera()
        reject = Phase.DOWN
        assertFalse(c.updateCameraStick(1f, 0f, now))
        reject = null
        repeat(3) { step(c) }
        assertEquals(1, c.activeTouchCount)
        reject = Phase.MOVE
        assertFalse(step(c))
        reject = null
        repeat(4) { step(c) }
        assertEquals(Phase.MOVE, frames.last().phase)
        reject = Phase.UP
        assertFalse(c.updateCameraStick(0f, 0f, now))
        reject = null
        repeat(4) { step(c) }
        assertEquals(0, c.activeTouchCount)
        assertFalse(c.isCameraTouching)
    }
}
