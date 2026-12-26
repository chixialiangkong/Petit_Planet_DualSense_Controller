package io.petitpad.poc.touch

import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.profile.ContentRect
import kotlin.math.*
import org.junit.Assert.*
import org.junit.Test

class LeftStickMovementTest {
    private var now = 100L
    private val frames = mutableListOf<Frame>()
    private var reject: Phase? = null
    private var foreground = true
    private val rect = ContentRect(0f, 0f, 2400f, 1080f, 1)
    private fun session(ramp: Long = 8L, curve: Float = 1f) = TouchExecutionSession(
        TouchGeometryConfig(stickEngageRampMs = ramp, responseCurve = curve),
        rect, { now }, { frames.add(it); it.phase != reject }, { foreground },
    )
    private fun tick(s: TouchExecutionSession, ms: Long = 8L): Boolean {
        now += ms
        return s.stepPendingWork(now)
    }
    private fun pos() = frames.last().contacts.single().position

    @Test fun quietControllerSettlesThenHoldsUntilRelease() {
        for (ramp in listOf(0L, 8L)) {
            val s = session(ramp)
            frames.clear()
            assertTrue(s.updateMoveStick(.15f, 0f))
            val origin = frames.first().contacts.single().position
            tick(s)
            assertTrue(pos().x - origin.x >= 22f)
            repeat(7500) { assertTrue(tick(s)) }
            assertEquals(4.79f, pos().x - origin.x, .05f)
            assertTrue(frames.size in 300..1100)
            assertEquals(1, frames.count { it.phase == Phase.DOWN })
            assertTrue(frames.drop(1).all { it.phase == Phase.MOVE })
            assertTrue(s.updateMoveStick(0f, 0f))
            assertEquals(origin, pos())
            assertEquals(Phase.UP, frames.last().phase)
            assertFalse(s.hasPendingTouchWork)
        }
    }

    @Test fun hysteresisStopsMovementAndDoesNotExtendForever() {
        val s = session()
        s.updateMoveStick(1f, 0f)
        val origin = pos()
        tick(s)
        s.updateMoveStick(.11f, 0f)
        assertEquals(origin, pos())
        assertEquals(1, s.activeTouchCount)
        repeat(12) { tick(s); s.updateMoveStick(.11f, 0f) }
        assertEquals(0, s.activeTouchCount)
        assertEquals(1, frames.count { it.phase == Phase.UP })
    }

    @Test fun nearThresholdAndNonlinearCurvePreserveAllDirections() {
        val s = session(8, 3f)
        for (degree in 0 until 360) {
            frames.clear()
            val a = Math.toRadians(degree.toDouble())
            s.updateMoveStick((.121 * cos(a)).toFloat(), (.121 * sin(a)).toFloat())
            val origin = pos()
            tick(s)
            val dx = pos().x - origin.x
            val dy = pos().y - origin.y
            assertTrue("short launch at $degree", hypot(dx, dy) >= 22f)
            val error = atan2(dy.toDouble(), dx.toDouble()) - a
            assertTrue("angle at $degree", abs(atan2(sin(error), cos(error))) < Math.toRadians(.1))
            s.updateMoveStick(0f, 0f)
            now += 10
        }
    }

    @Test fun continuousSweepTracksOneDegreeChangesAtWalkingAndFullSpeed() {
        for (strength in listOf(.15, .55, 1.0)) {
            val s = session()
            frames.clear()
            s.updateMoveStick(strength.toFloat(), 0f)
            val origin = pos()
            tick(s)
            tick(s)
            for (degree in 1..360) {
                val a = Math.toRadians(degree.toDouble())
                now += 4
                assertTrue(s.updateMoveStick((cos(a) * strength).toFloat(), (sin(a) * strength).toFloat()))
                val error = atan2((pos().y - origin.y).toDouble(), (pos().x - origin.x).toDouble()) - a
                assertTrue("direction lag at $degree, strength $strength",
                    abs(atan2(sin(error), cos(error))) < Math.toRadians(.1))
            }
            assertEquals(1, frames.count { it.phase == Phase.DOWN })
            assertEquals(0, frames.count { it.phase == Phase.UP })
            s.updateMoveStick(0f, 0f)
        }
    }

    @Test fun rapidReversalNeverPausesAtCenterOrLifts() {
        val s = session()
        s.updateMoveStick(1f, 0f)
        val origin = pos()
        tick(s)
        repeat(100) {
            val sign = if (it % 2 == 0) -1f else 1f
            frames.clear()
            now += 4
            assertTrue(s.updateMoveStick(sign, 0f))
            assertTrue(frames.isNotEmpty())
            assertTrue(frames.all { f -> f.phase == Phase.MOVE && (f.contacts.single().position.x - origin.x) * sign > 0 })
            assertEquals(140.4f, abs(pos().x - origin.x), .1f)
        }
    }

    @Test fun rejectedDownMoveAndUpRecoverWithoutFurtherSamples() {
        val s = session()
        reject = Phase.DOWN
        assertFalse(s.updateMoveStick(.7f, 0f))
        reject = null
        repeat(5) { tick(s, 16) }
        assertEquals(1, s.activeTouchCount)
        val origin = frames.first().contacts.single().position
        reject = Phase.MOVE
        assertFalse(s.updateMoveStick(.7f, .1f))
        repeat(6) { tick(s, 16) }
        assertTrue(frames.any { it.phase == Phase.CANCEL })
        reject = null
        repeat(10) { tick(s, 16) }
        assertEquals(1, s.activeTouchCount)
        assertEquals(origin, frames.last { it.phase == Phase.DOWN }.contacts.single().position)
        assertTrue(pos().y > origin.y)
        reject = Phase.UP
        assertFalse(s.updateMoveStick(0f, 0f))
        reject = null
        repeat(4) { tick(s, 16) }
        assertEquals(0, s.activeTouchCount)
        assertFalse(s.hasPendingTouchWork)
    }

    @Test fun releaseOrFocusLossCancelsPendingRecovery() {
        val s = session()
        s.updateMoveStick(1f, 0f)
        tick(s)
        foreground = false
        repeat(12) { tick(s, 16) }
        foreground = true
        val afterLoss = frames.size
        repeat(20) { tick(s, 16) }
        assertEquals(0, s.activeTouchCount)
        assertEquals(afterLoss, frames.size)
        reject = Phase.DOWN
        s.updateMoveStick(1f, 0f)
        s.releaseAllTouches()
        reject = null
        repeat(20) { tick(s, 16) }
        assertEquals(0, s.activeTouchCount)
    }
}
