package io.petitpad.poc.touch

import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.input.Point
import io.petitpad.poc.mapping.CameraTouchAction
import io.petitpad.poc.mapping.MenuCursorAction
import io.petitpad.poc.mapping.MenuCursorController
import io.petitpad.poc.mapping.RightStickCameraConfig
import io.petitpad.poc.mapping.RightStickCameraProcessor
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.ScreenCoordMapper
import io.petitpad.poc.profile.ScreenPoint
import kotlin.math.abs
import kotlin.math.hypot
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Verifies all 6 Touch Execution Engine optimizations:
 * 1. Multi-touch conflict prevention, SAFE_SEPARATED collision recovery & atomic tap batching.
 * 2. Continuous left-stick stability (release hysteresis, 180-deg midpoint easing, jitter deadband, edge safety).
 * 3. Fast camera turning smoothness (smart recenter lead, dt spike damping, adaptive segment pacing).
 * 4. Press/release synchronization (UP retry safety, minimum tap dwell, monotonic UP > DOWN timestamps).
 * 5. Menu cursor precision curve & multi-waypoint ease-out list scrolling.
 * 6. Multi-aspect-ratio (16:9..21:9, tablets, foldables) adaptive HUD coordinates & gesture-edge margins.
 */
class TouchExecutionOptimizationTest {

    private val rect20x9 = ContentRect(0f, 0f, 2400f, 1080f, rotation = 1)

    // 1. Multi-touch conflicts, monotonic timestamps, SAFE_SEPARATED recovery & atomic tap batching
    @Test
    fun multiTouchIsolationSafeRecoveryAndAtomicTapAlongsideStick() {
        var now = 100L
        val frames = mutableListOf<Frame>()
        var failNext = 0
        val dispatcher = TouchEventDispatcher(
            clockMs = { now },
            maxPointers = 10,
            mixedTouchMode = MixedTouchMode.SAFE_SEPARATED,
            emit = { frame ->
                if (failNext > 0 && frame.phase != Phase.CANCEL) {
                    failNext--
                    false
                } else {
                    frames.add(frame)
                    true
                }
            },
        )

        // Rapid synchronous tap at identical clock must still produce strictly UP.time > DOWN.time
        dispatcher.enqueue(TouchCommand.Down(1, Point(500f, 500f)))
        dispatcher.enqueue(TouchCommand.Up(1))
        assertTrue(dispatcher.flush())
        assertEquals(listOf(Phase.DOWN, Phase.UP), frames.map { it.phase })
        assertTrue("UP eventTime (${frames[1].time}) must be > DOWN downTime (${frames[0].start})", frames[1].time > frames[0].start)

        // 6 concurrent pointers with out-of-order releases & strictly non-decreasing eventTime
        frames.clear()
        for (slot in 1..6) {
            now += 2L
            assertTrue(dispatcher.dispatchImmediate(TouchCommand.Down(slot, Point(200f * slot, 500f))))
        }
        assertEquals(6, dispatcher.activePointerCount)
        for (slot in listOf(4, 1, 6, 2, 5, 3)) {
            now += 2L
            assertTrue(dispatcher.dispatchImmediate(TouchCommand.Up(slot)))
        }
        assertEquals(0, dispatcher.activePointerCount)
        for (i in 1 until frames.size) {
            assertTrue("Event timestamps must never move backward", frames[i].time >= frames[i - 1].time)
        }

        // SAFE_SEPARATED recovery: 3 consecutive injection rejections trigger automatic CANCEL cleanup
        frames.clear()
        assertTrue(dispatcher.dispatchImmediate(TouchCommand.Down(10, Point(300f, 700f))))
        failNext = 3
        assertFalse(dispatcher.dispatchImmediate(TouchCommand.Move(10, Point(320f, 700f))))
        assertFalse(dispatcher.dispatchImmediate(TouchCommand.Move(10, Point(340f, 700f))))
        assertFalse(dispatcher.dispatchImmediate(TouchCommand.Move(10, Point(360f, 700f))))
        assertEquals("SAFE_SEPARATED should auto-cancel after 3 consecutive collision failures", 0, dispatcher.activePointerCount)
        assertEquals(Phase.CANCEL, frames.last().phase)
        // Fresh gamepad touch immediately rebuilds cleanly
        assertTrue(dispatcher.dispatchImmediate(TouchCommand.Down(10, Point(300f, 700f))))
        assertEquals(1, dispatcher.activePointerCount)

        // AccessibilityGestureScheduler atomic tap merge: brand-new tap merges into OneShot in SAME batch as moving stick!
        val bridge = FakeStrokeBridge()
        val scheduler = AccessibilityGestureScheduler(bridge, segmentMs = 16L, tapMs = 28L)
        scheduler.updateSegmentMs(12L)
        // Open stick slot 0 first
        scheduler.setContact(0, 300f, 800f, pressed = true)
        bridge.complete(true)
        assertEquals(1, scheduler.activeSystemPointerCount)
        // While batch 2 is in flight, stick moves AND brand-new button slot 9 taps (Down + Up)
        scheduler.setContact(0, 340f, 780f, pressed = true)
        scheduler.setContact(9, 1900f, 650f, pressed = true)
        scheduler.setContact(9, 1900f, 650f, pressed = false)
        // Complete batch 2 -> batch 3 runs stick continuation + slot 9 OneShot tap atomically together!
        bridge.complete(true)
        val batch3 = bridge.batches.last()
        assertEquals("Stick + atomic OneShot tap must share ONE batch", 2, batch3.size)
        val stickStroke = batch3.first { it.parentId != null }
        val tapStroke = batch3.first { it.parentId == null }
        assertTrue(stickStroke.willContinue)
        assertEquals(12L, stickStroke.durationMs)
        assertFalse("Atomic tap must complete with willContinue=false in single batch", tapStroke.willContinue)
        assertEquals(28L, tapStroke.durationMs)
    }

    // 2. Continuous left-stick stability: release hysteresis, 180-degree midpoint interpolation, jitter filter & edge clamp
    @Test
    fun leftStickReleaseHysteresisMidpointEasingJitterFilterAndEdgeSafety() {
        var now = 100L
        val frames = mutableListOf<Frame>()
        val session = TouchExecutionSession(
            geometry = TouchGeometryConfig(
                leftCenterU = 0.04f, // Deliberately very close to left edge to verify safe-center clamping!
                leftCenterV = 0.92f,
                leftRadiusFraction = 0.13f,
                leftDeadZone = 0.12f,
            ),
            initialRect = rect20x9,
            clockMs = { now += 4L; now },
            emitTouchFrame = { frames.add(it); true },
        )

        // Engage left stick at full left (-1, 0) -> must stay strictly clear of Android system edge-back zone!
        assertTrue(session.updateMoveStick(-1f, 0f))
        val edgeMargin = ScreenCoordMapper.systemGestureEdgeMarginPx(rect20x9)
        for (f in frames) {
            for (c in f.contacts) {
                assertTrue("Stick X=${c.position.x} must stay >= edgeMargin ($edgeMargin)", c.position.x >= rect20x9.left + edgeMargin - 0.5f)
                assertTrue("Stick Y=${c.position.y} must stay <= bottom - edgeMargin", c.position.y <= rect20x9.bottom - edgeMargin + 0.5f)
            }
        }

        // Deadzone-edge tremor (0.115 -> 0.110 -> 0.125) must NOT cause UP/DOWN chatter!
        frames.clear()
        assertTrue(session.updateMoveStick(-0.115f, 0f))
        assertTrue(session.updateMoveStick(-0.105f, 0f))
        assertTrue("Stick must stay engaged inside hysteresis band (0.78*0.12 .. 0.12)", session.activeTouchCount == 1)
        assertTrue("No UP/DOWN chatter expected in hysteresis band", frames.none { it.phase == Phase.UP || it.phase == Phase.DOWN })

        // Tiny micro-jitter below DPI deadband is filtered without spamming MOVE
        assertTrue(session.updateMoveStick(-1.0f, 0f))
        frames.clear()
        assertTrue(session.updateMoveStick(-0.999f, 0.001f))
        assertTrue("Micro-jitter below pixel deadband must not emit redundant MOVE", frames.isEmpty())

        // Sudden 180-degree reversal (-1, 0) -> (+1, 0) inserts smooth midpoint MOVE before target!
        frames.clear()
        assertTrue(session.updateMoveStick(1.0f, 0f))
        val moveFrames = frames.filter { it.phase == Phase.MOVE }
        assertEquals("Sudden 180-deg flick must insert midpoint + target MOVE", 2, moveFrames.size)
        assertTrue(moveFrames[0].contacts.single().position.x < moveFrames[1].contacts.single().position.x)

        // True return to center (0, 0) releases immediately
        frames.clear()
        assertTrue(session.updateMoveStick(0f, 0f))
        assertEquals(0, session.activeTouchCount)
        assertEquals(Phase.UP, frames.last().phase)
    }

    // 3. Fast camera turning smoothness: smart recenter lead cuts recenter frequency & dt spike damping prevents snaps
    @Test
    fun fastCameraPanSmartRecenterReducesInterruptionsAndDampsDtSpikes() {
        fun countRecenters(smartLead: Boolean): Int {
            val cam = RightStickCameraProcessor(
                RightStickCameraConfig(
                    originX = 1600f,
                    originY = 540f,
                    boundLeft = 1150f,
                    boundTop = 200f,
                    boundRight = 2100f,
                    boundBottom = 880f,
                    basePixelsPerSecond = 1100f,
                    deadZone = 0.15f,
                    sensitivityX = 1.5f,
                    sensitivityY = 1.0f,
                    responseCurve = 1.0f,
                    smartRecenterLead = smartLead,
                ),
            )
            var recenters = 0
            var t = 100L
            repeat(90) {
                if (cam.step(1.0f, 0f, t) is CameraTouchAction.Recenter) recenters++
                t += 16L
            }
            return recenters
        }

        val naiveRecenters = countRecenters(smartLead = false)
        val smartRecenters = countRecenters(smartLead = true)
        assertTrue(
            "Smart recenter lead ($smartRecenters) must significantly reduce recenter interruptions vs naive ($naiveRecenters)",
            smartRecenters < naiveRecenters,
        )

        // Verify dt spike damping: sudden 50ms scheduler spike after steady 16ms ticks does not jump full 50ms delta
        val cam = RightStickCameraProcessor(
            RightStickCameraConfig(
                originX = 1600f,
                originY = 540f,
                boundLeft = 1150f,
                boundTop = 200f,
                boundRight = 2100f,
                boundBottom = 880f,
                basePixelsPerSecond = 1000f,
                deadZone = 0.15f,
                responseCurve = 1.0f,
            ),
        )
        cam.step(1.0f, 0f, 100L) // Start
        val steady1 = cam.step(1.0f, 0f, 116L) as CameraTouchAction.Move
        val steady2 = cam.step(1.0f, 0f, 132L) as CameraTouchAction.Move
        val steadyStep = steady2.point.x - steady1.point.x
        // Inject 50ms scheduler stall (3.125x steady dt) -> damped to <= 2.0x steadyStep!
        val spiked = cam.step(1.0f, 0f, 182L) as CameraTouchAction.Move
        val spikeStep = spiked.point.x - steady2.point.x
        assertTrue(
            "Damped spike step ($spikeStep) should stay strictly capped well below raw 50ms jump (${steadyStep * 3.1f})",
            spikeStep <= steadyStep * 2.0f,
        )
    }

    // 4. Button press/release sync: timed tap dwell & transient UP failure retry never sticks
    @Test
    fun buttonTapDwellAndUpFailureRetryKeepPressAndReleaseSynchronized() {
        var now = 500L
        var rejectUpOnce = false
        val frames = mutableListOf<Frame>()
        val session = TouchExecutionSession(
            geometry = TouchGeometryConfig(minTapDwellMs = 32L),
            initialRect = rect20x9,
            clockMs = { now },
            emitTouchFrame = { frame ->
                if (rejectUpOnce && (frame.phase == Phase.UP || frame.phase == Phase.LEAVE)) {
                    rejectUpOnce = false
                    false
                } else {
                    frames.add(frame)
                    true
                }
            },
        )

        // Timed tap holds pointer for >= 32ms before releasing cleanly on tick
        assertTrue(session.tapActionSlot(slotId = 204, u = 0.95f, v = 0.072f))
        assertEquals(1, session.activeTouchCount)
        assertTrue(session.hasPendingTaps)
        now += 16L
        assertTrue(session.stepPendingTaps(now))
        assertEquals("Tap must stay down before minTapDwellMs elapses", 1, session.activeTouchCount)
        now += 20L
        assertTrue(session.stepPendingTaps(now))
        assertEquals("Tap must release cleanly once minTapDwellMs elapses", 0, session.activeTouchCount)
        assertFalse(session.hasPendingTaps)

        // Rapid double-tap on same slot closes first tap cleanly before starting second tap
        frames.clear()
        assertTrue(session.tapActionSlot(slotId = 204, u = 0.95f, v = 0.072f))
        now += 10L
        assertTrue(session.tapActionSlot(slotId = 204, u = 0.95f, v = 0.072f))
        assertEquals(listOf(Phase.DOWN, Phase.UP, Phase.DOWN), frames.map { it.phase })
        now += 40L
        assertTrue(session.stepPendingTaps(now))
        assertEquals(0, session.activeTouchCount)

        // Transient UP rejection must NOT desync activeActionSlots -> retry succeeds cleanly!
        assertTrue(session.setActionSlot(slotId = 201, u = 0.885f, v = 0.720f, down = true))
        rejectUpOnce = true
        assertFalse("Transient UP failure should report false", session.setActionSlot(slotId = 201, u = 0.885f, v = 0.720f, down = false))
        assertEquals("Pointer remains tracked while UP failed", 1, session.activeTouchCount)
        assertTrue("Retry UP must succeed and clean slot", session.setActionSlot(slotId = 201, u = 0.885f, v = 0.720f, down = false))
        assertEquals(0, session.activeTouchCount)
    }

    // 5. Menu cursor precision curve & smooth ease-out multi-waypoint scrolling
    @Test
    fun menuCursorFineAimingCurveAndMultiWaypointEaseOutSwipe() {
        val menu = MenuCursorController(deadZone = 0.15f)
        menu.toggle(rect20x9, nowMs = 100L)
        val startX = menu.cursorX

        // Small deflection (0.35) moves much slower than full tilt (1.0) thanks to precision curve
        val fineMove = menu.stepLeftStick(0.35f, 0f, nowMs = 116L) as MenuCursorAction.MoveCursor
        val fineDelta = fineMove.x - startX

        val menuFull = MenuCursorController(deadZone = 0.15f)
        menuFull.toggle(rect20x9, nowMs = 100L)
        val fullMove = menuFull.stepLeftStick(1.0f, 0f, nowMs = 116L) as MenuCursorAction.MoveCursor
        val fullDelta = fullMove.x - startX
        assertTrue("Low deflection delta ($fineDelta) must be fine-grained (< 20% of full $fullDelta)", fineDelta > 0f && fineDelta < fullDelta * 0.20f)

        // Right stick swipe generates smooth ease-out waypoints scaled by deflection
        val gentleSwipe = menu.stepRightStickSwipe(0f, 0.50f, nowMs = 400L) as MenuCursorAction.Swipe
        val strongSwipe = menu.stepRightStickSwipe(0f, 1.00f, nowMs = 700L) as MenuCursorAction.Swipe
        assertTrue("Swipe should produce >= 5 smooth ease-out waypoints", gentleSwipe.waypoints.size >= 5)
        assertTrue(
            "Strong push scroll distance must exceed gentle push",
            abs(strongSwipe.toY - strongSwipe.fromY) > abs(gentleSwipe.toY - gentleSwipe.fromY),
        )
        // Verify ease-out deceleration (first segment travels further than final settle segment)
        val firstSeg = abs(gentleSwipe.waypoints[0].y - gentleSwipe.fromY)
        val lastSeg = abs(gentleSwipe.waypoints.last().y - gentleSwipe.waypoints[gentleSwipe.waypoints.size - 2].y)
        assertTrue("Ease-out swipe should decelerate smoothly toward stop", firstSeg > lastSeg)

        // Verify TouchExecutionSession actually emits all ease-out MOVE waypoints without coalescing them away!
        var tNow = 1000L
        val swipeFrames = mutableListOf<Frame>()
        val session = TouchExecutionSession(
            geometry = TouchGeometryConfig(smoothMenuSwipe = true),
            initialRect = rect20x9,
            clockMs = { tNow += 4L; tNow },
            emitTouchFrame = { swipeFrames.add(it); true },
        )
        assertTrue(session.setMenuMode(true, 1000L))
        assertTrue(session.stepMenuSwipe(0f, 0.9f, 1300L))
        val emittedMoves = swipeFrames.count { it.phase == Phase.MOVE }
        assertTrue("All ease-out menu swipe waypoints must be emitted (got $emittedMoves)", emittedMoves >= 5)
        assertEquals(Phase.DOWN, swipeFrames.first().phase)
        assertEquals(Phase.UP, swipeFrames.last().phase)
    }

    // 6. Multi-aspect-ratio adaptation across phones, tablets, ultrawides & square foldables
    @Test
    fun adaptiveHudAndSafeStickGeometryWorkAcrossTenScreenAspectRatios() {
        val screens = listOf(
            1920 to 1080, // 16:9
            2160 to 1080, // 18:9
            2340 to 1080, // 19.5:9
            2400 to 1080, // 20:9
            3200 to 1440, // Meizu 18 Pro 20:9 QHD+
            2520 to 1080, // 21:9 ultrawide
            2560 to 1600, // 16:10 tablet
            2160 to 1440, // 3:2 tablet
            2732 to 2048, // 4:3 tablet
            2200 to 2000, // Square foldable inner screen
        )
        for ((w, h) in screens) {
            val rect = ScreenCoordMapper.computeContentRect(w, h, insetLeft = 48, insetTop = 0, insetRight = 48, insetBottom = 24, rotation = 1)
            val edge = ScreenCoordMapper.systemGestureEdgeMarginPx(rect)
            val radius = ScreenCoordMapper.circularStickRadiusPx(rect, 0.13f)
            val rawCenter = ScreenCoordMapper.toScreen(0.16f, 0.74f, rect)
            val safeCenter = ScreenCoordMapper.clampStickCenterForRadius(rawCenter, radius, rect)

            // Entire circular stick must remain strictly inside safe area
            assertTrue("Stick left edge escaped on ${w}x$h", safeCenter.x - radius >= rect.left + edge - 1f)
            assertTrue("Stick bottom edge escaped on ${w}x$h", safeCenter.y + radius <= rect.bottom - edge + 1f)

            // Adaptive right-side HUD button (use_tool at u=0.885, v=0.720) & left-side HUD button (u=0.053, v=0.064)
            val rightBtn = ScreenCoordMapper.resolveAdaptiveHudPoint(0.885f, 0.720f, rect)
            val leftBtn = ScreenCoordMapper.resolveAdaptiveHudPoint(0.053f, 0.064f, rect)
            assertTrue("Right HUD btn out of safe bounds on ${w}x$h", rightBtn.x in (rect.left + edge)..(rect.right - edge))
            assertTrue("Left HUD btn out of safe bounds on ${w}x$h", leftBtn.x in (rect.left + edge)..(rect.right - edge))
            assertTrue("Right HUD btn should stay on right half on ${w}x$h", rightBtn.x > rect.left + rect.width * 0.5f)
            assertTrue("Left HUD btn should stay on left half on ${w}x$h", leftBtn.x < rect.left + rect.width * 0.5f)
        }
    }

    private data class FakeStroke(
        val id: Int,
        val endX: Float,
        val endY: Float,
        val durationMs: Long,
        val willContinue: Boolean,
        val parentId: Int?,
    )

    private class FakeStrokeBridge : GestureStrokeBridge<FakeStroke> {
        private var nextId = 1
        val batches = mutableListOf<List<FakeStroke>>()
        private var pending: ((Boolean) -> Unit)? = null

        override fun createStroke(startX: Float, startY: Float, endX: Float, endY: Float, durationMs: Long, willContinue: Boolean) =
            FakeStroke(nextId++, endX, endY, durationMs, willContinue, parentId = null)

        override fun continueStroke(prev: FakeStroke, startX: Float, startY: Float, endX: Float, endY: Float, durationMs: Long, willContinue: Boolean) =
            FakeStroke(nextId++, endX, endY, durationMs, willContinue, parentId = prev.id)

        override fun dispatch(strokes: List<FakeStroke>, onResult: (Boolean) -> Unit): Boolean {
            batches.add(strokes)
            pending = onResult
            return true
        }

        fun complete(ok: Boolean) {
            val cb = pending ?: return
            pending = null
            cb(ok)
        }
    }
}
