package io.petitpad.poc.mapping

import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import io.petitpad.poc.backend.EvdevDeviceDescriptor
import io.petitpad.poc.backend.EvdevLineParser
import io.petitpad.poc.backend.EvdevNormalizedEvent
import io.petitpad.poc.backend.GamepadTargetSpec
import io.petitpad.poc.controller.ControllerDeviceRegistry
import io.petitpad.poc.controller.ControllerTransport
import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.input.bridge.GameRuntimeInputBridge
import io.petitpad.poc.input.model.AxisRangeInfo
import io.petitpad.poc.input.model.AxisSampleFrame
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.RawInputEvent
import io.petitpad.poc.input.normalize.InputNormalizer
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.PadBindings
import io.petitpad.poc.profile.PadButton
import io.petitpad.poc.profile.PadTouch
import io.petitpad.poc.touch.AccessibilityGestureScheduler
import io.petitpad.poc.touch.GestureStrokeBridge
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.sin
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Full end-to-end verification from raw controller input -> InputNormalizer -> GameRuntimeInputBridge
 * -> MappingSession -> TouchExecutionSession -> AccessibilityGestureScheduler / MotionEvent frames.
 *
 * Specifically guards every real-device gameplay regression reported in《星布谷地》:
 * 1. X (bag) vs B (close_ui / context_exit): B must trigger SystemBack, NEVER opening Bag unless custom-mapped.
 * 2. Left Stick 360-degree movement: all 8 directions produce distinct drag vectors exceeding drag threshold
 *    with strictly increasing timestamps AND Accessibility single-stroke Down+Move + origin-preserving cancel recovery.
 * 3. Every gameplay button in Full-Touch mode reaches valid in-bounds screen targets (or SystemBack / mode toggle)
 *    with zero dropped taps and atomic OneShot Accessibility taps.
 * 4. Multi-touch concurrency (left stick + right camera + RT hold + A tap) leaves zero stuck pointers.
 * 5. Portrait -> Landscape rotation updates all coordinates cleanly into landscape bounds.
 * 6. Evdev missing-range unsigned 0..65535 Bluetooth controller auto-adapts instead of pegging to one direction.
 */
class EndToEndGameActionPipelineTest {

    private data class RecordedStroke(
        val id: Int,
        val startX: Float,
        val startY: Float,
        val endX: Float,
        val endY: Float,
        val durationMs: Long,
        val willContinue: Boolean,
        val parentId: Int?,
    )

    private class RecordingStrokeBridge : GestureStrokeBridge<RecordedStroke> {
        private var nextId = 1
        val batches = mutableListOf<List<RecordedStroke>>()
        var pending: ((Boolean) -> Unit)? = null
        var reject = false

        override fun createStroke(startX: Float, startY: Float, endX: Float, endY: Float, durationMs: Long, willContinue: Boolean) =
            RecordedStroke(nextId++, startX, startY, endX, endY, durationMs, willContinue, parentId = null)

        override fun continueStroke(prev: RecordedStroke, startX: Float, startY: Float, endX: Float, endY: Float, durationMs: Long, willContinue: Boolean) =
            RecordedStroke(nextId++, startX, startY, endX, endY, durationMs, willContinue, parentId = prev.id)

        override fun dispatch(strokes: List<RecordedStroke>, onResult: (Boolean) -> Unit): Boolean {
            batches.add(strokes)
            if (reject) return false
            pending = onResult
            return true
        }

        fun finish(completed: Boolean = true) {
            val cb = pending ?: return
            pending = null
            cb(completed)
        }
    }

    @Test
    fun quietLowSpeedStickSurvivesRepeatedSystemCancellationAndRejectedDispatch() {
        var now = 100L
        val bridge = RecordingStrokeBridge()
        val scheduler = AccessibilityGestureScheduler(bridge)
        val rt = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = ContentRect(0f, 0f, 2400f, 1080f, 1),
            clockMs = { now }, emitKey = { _, _ -> false }, emitTouchFrame = scheduler::applyTouchFrame,
        )
        fun stick(x: Float) = assertTrue(rt.onEvent(EvdevNormalizedEvent.LeftStick(x, 0f, now)))
        stick(.15f)
        val first = bridge.batches.single().single()
        assertTrue(first.endX - first.startX >= 22f)
        now += 32L
        assertTrue(rt.tick(now))
        bridge.finish()
        val settled = bridge.batches.last().single().endX
        assertEquals(4.79f, settled - first.startX, .1f)
        repeat(4) {
            bridge.finish(false)
            val recovery = bridge.batches.last().single()
            assertEquals(first.startX, recovery.startX, .01f)
            assertEquals(first.endX, recovery.endX, .01f)
            bridge.finish()
            assertEquals(settled, bridge.batches.last().single().endX, .01f)
        }
        bridge.reject = true
        bridge.finish(false)
        assertFalse(scheduler.isInFlight)
        bridge.reject = false
        now += 96L
        assertTrue(rt.hasWorkDue(now))
        assertTrue(rt.tick(now))
        assertTrue(scheduler.isInFlight)
        assertEquals(first.startX, bridge.batches.last().single().startX, .01f)
        bridge.reject = true
        bridge.finish(false)
        val attempts = bridge.batches.size
        stick(0f)
        bridge.reject = false
        now += 500L
        rt.tick(now)
        assertEquals(attempts, bridge.batches.size)
        assertEquals(0, scheduler.pendingEventCount)
        assertEquals(0, scheduler.desiredPointerCount)
        assertFalse(rt.needsTick)
    }

    @Test
    fun cameraCancellationDoesNotReplayPanWhileLeftStickReanchors() {
        var now = 100L
        val bridge = RecordingStrokeBridge()
        val scheduler = AccessibilityGestureScheduler(bridge)
        val rt = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = ContentRect(0f, 0f, 2400f, 1080f, 1),
            clockMs = { now }, emitKey = { _, _ -> false }, emitTouchFrame = scheduler::applyTouchFrame,
        )
        rt.onEvent(EvdevNormalizedEvent.LeftStick(1f, 0f, now))
        rt.onEvent(EvdevNormalizedEvent.RightStick(1f, 0f, now))
        bridge.finish()
        repeat(20) {
            now += 16L
            assertTrue(rt.tick(now))
            bridge.finish()
        }
        val previousEnd = bridge.batches.last().maxOf { it.endX }
        repeat(3) {
            bridge.finish(false)
            val batch = bridge.batches.last()
            assertEquals(2, batch.size)
            val camera = batch.maxBy { it.endX }
            val walk = batch.minBy { it.endX }
            assertTrue(walk.endX - walk.startX > 100f)
            assertEquals(previousEnd, camera.startX, .01f)
            assertEquals(camera.startX, camera.endX, .01f)
        }
        now += 16L
        rt.tick(now)
        bridge.finish()
        val continued = bridge.batches.last().maxBy { it.endX }
        assertEquals(previousEnd, continued.startX, .01f)
        assertEquals(12.4416f, continued.endX - continued.startX, .01f)
        assertTrue(rt.releaseAll())
        bridge.finish()
        assertEquals(0, scheduler.activeSlotCount)
    }

    @Test
    fun wheelTakesOverActivePanWithoutRestoringStaleDirection() {
        var now = 100L
        val frames = mutableListOf<Frame>()
        val rt = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = ContentRect(0f, 0f, 2400f, 1080f, 1),
            clockMs = { now }, emitKey = { _, _ -> false }, emitTouchFrame = { frames.add(it); true },
        )
        rt.onEvent(EvdevNormalizedEvent.RightStick(1f, 0f, now))
        now += 16L
        rt.tick(now)
        assertTrue(rt.onEvent(EvdevNormalizedEvent.TriggerChange(true, 1f, now)))
        assertEquals(1, rt.activeTouchCount)
        rt.onEvent(EvdevNormalizedEvent.RightStick(0f, 1f, now))
        now += 16L
        assertTrue(rt.onEvent(EvdevNormalizedEvent.TriggerChange(true, 0f, now)))
        frames.clear()
        repeat(10) { now += 16L; rt.tick(now) }
        assertEquals(0, rt.activeTouchCount)
        assertTrue(frames.isEmpty())
    }

    @Test
    fun rejectedPanCannotReplayAsASwipeOrTapAfterRelease() {
        var now = 100L
        val bridge = RecordingStrokeBridge()
        val scheduler = AccessibilityGestureScheduler(bridge)
        val rt = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = ContentRect(0f, 0f, 2400f, 1080f, 1),
            clockMs = { now }, emitKey = { _, _ -> false }, emitTouchFrame = scheduler::applyTouchFrame,
        )
        bridge.reject = true
        rt.onEvent(EvdevNormalizedEvent.RightStick(1f, 0f, now))
        repeat(5) { now += 16L; rt.tick(now) }
        bridge.reject = false
        now += 16L
        rt.tick(now)
        val accepted = bridge.batches.last().single()
        assertEquals(accepted.startX, accepted.endX, .01f)
        bridge.reject = true
        bridge.finish(false)
        val attempts = bridge.batches.size
        bridge.reject = false
        rt.onEvent(EvdevNormalizedEvent.RightStick(0f, 0f, now))
        assertEquals(attempts, bridge.batches.size)
        assertEquals(0, scheduler.pendingEventCount)
        assertFalse(rt.needsTick)
    }

    private fun xboxCaps(deviceId: Int = 7): DeviceCapabilities = DeviceCapabilities(
        deviceId = deviceId,
        name = "Xbox Wireless Controller",
        vendorId = 0x045E,
        productId = 0x0B13,
        descriptor = "e2e_xbox_bt",
        sources = InputDevice.SOURCE_GAMEPAD or InputDevice.SOURCE_JOYSTICK or InputDevice.SOURCE_DPAD,
        hasGamepadKeys = true,
        hasDpadKeys = true,
        hasJoystickAxes = true,
        hasHatAxes = true,
        motionRanges = listOf(
            AxisRangeInfo(MotionEvent.AXIS_X, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            AxisRangeInfo(MotionEvent.AXIS_Y, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            AxisRangeInfo(MotionEvent.AXIS_Z, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            AxisRangeInfo(MotionEvent.AXIS_RZ, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            AxisRangeInfo(MotionEvent.AXIS_BRAKE, InputDevice.SOURCE_JOYSTICK, 0f, 1f),
            AxisRangeInfo(MotionEvent.AXIS_GAS, InputDevice.SOURCE_JOYSTICK, 0f, 1f),
            AxisRangeInfo(MotionEvent.AXIS_HAT_X, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            AxisRangeInfo(MotionEvent.AXIS_HAT_Y, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
        ),
    )

    @Test
    fun buttonBTriggersSystemBackAndNeverHitsBagWhileButtonXOpensBag() {
        var now = 100L
        val frames = mutableListOf<Frame>()
        var backCalls = 0
        val normalizer = InputNormalizer()
        val caps = xboxCaps()
        normalizer.registerOrUpdateDevice(caps)

        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = ContentRect(0f, 0f, 2400f, 1080f, rotation = 1),
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frames.add(it); true },
            minTapDwellMs = 0L,
            adaptiveHudPoints = true,
            onSystemBack = { backCalls++; true },
        )

        fun pressKey(keyCode: Int, holdMs: Long = 50L) {
            val down = normalizer.process(
                RawInputEvent.RawKeyEvent(7, caps.deviceSignature, keyCode, 0, KeyEvent.ACTION_DOWN, source = InputDevice.SOURCE_GAMEPAD, eventTimeMs = now),
            )
            assertTrue(GameRuntimeInputBridge.dispatchAll(down.events, runtime))
            now += holdMs
            if (runtime.needsTick) runtime.tick(now)
            val up = normalizer.process(
                RawInputEvent.RawKeyEvent(7, caps.deviceSignature, keyCode, 0, KeyEvent.ACTION_UP, source = InputDevice.SOURCE_GAMEPAD, eventTimeMs = now),
            )
            assertTrue(GameRuntimeInputBridge.dispatchAll(up.events, runtime))
            now += 30L
        }

        // 1. Press X (WEST) -> taps top-right Bag (~2280, ~78), zero SystemBack
        pressKey(KeyEvent.KEYCODE_BUTTON_X)
        assertEquals(0, backCalls)
        assertTrue("X must emit touch tap for Bag", frames.any { it.phase == Phase.DOWN })
        val bagPt = frames.first { it.phase == Phase.DOWN }.contacts.single().position
        assertTrue("Bag X=${bagPt.x} must be near top-right", bagPt.x > 2150f && bagPt.y < 140f)

        // 2. Short tap B (EAST) -> triggers SystemBack, ZERO touches (never opens Bag!)
        frames.clear()
        pressKey(KeyEvent.KEYCODE_BUTTON_B, holdMs = 80L)
        assertEquals("Short B must trigger SystemBack", 1, backCalls)
        assertTrue("Short B must NOT tap Bag or any screen coordinate by default", frames.isEmpty())

        // 3. Long hold B (EAST >= 350ms) -> triggers SystemBack, ZERO touches (never opens Bag!)
        frames.clear()
        pressKey(KeyEvent.KEYCODE_BUTTON_B, holdMs = 420L)
        assertEquals("Long B must trigger SystemBack", 2, backCalls)
        assertTrue("Long B must NOT tap Bag", frames.isEmpty())

        // 4. If user explicitly calibrates custom touch point for CIRCLE (B), honor their custom target
        val customBackProfile = GameProfile.planet().copy(
            buttons = PadBindings().assign(PadButton.CIRCLE, PadTouch.point(0.10f, 0.10f)),
        )
        val customRuntime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(customBackProfile, GamepadTargetSpec()),
            initialRect = ContentRect(0f, 0f, 2400f, 1080f, rotation = 1),
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frames.add(it); true },
            onSystemBack = { backCalls++; true },
        )
        frames.clear()
        val bDown = normalizer.process(
            RawInputEvent.RawKeyEvent(7, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_B, 0, KeyEvent.ACTION_DOWN, source = InputDevice.SOURCE_GAMEPAD, eventTimeMs = now),
        )
        GameRuntimeInputBridge.dispatchAll(bDown.events, customRuntime)
        now += 60L
        val bUp = normalizer.process(
            RawInputEvent.RawKeyEvent(7, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_B, 0, KeyEvent.ACTION_UP, source = InputDevice.SOURCE_GAMEPAD, eventTimeMs = now),
        )
        GameRuntimeInputBridge.dispatchAll(bUp.events, customRuntime)
        assertTrue("User-calibrated CIRCLE coordinate must still be respected", frames.any { it.phase == Phase.DOWN })
        val customPt = frames.first { it.phase == Phase.DOWN }.contacts.single().position
        assertEquals(240f, customPt.x, 5f)
        assertEquals(108f, customPt.y, 5f)
    }

    @Test
    fun leftStickMovesAccuratelyInAllEightDirectionsWithDragThresholdAndCancelRecovery() {
        var now = 1000L
        val frames = mutableListOf<Frame>()
        val bridge = RecordingStrokeBridge()
        val scheduler = AccessibilityGestureScheduler(bridge, segmentMs = 24L, tapMs = 48L, holdKeepAliveMs = 48L)
        val normalizer = InputNormalizer()
        val caps = xboxCaps()
        normalizer.registerOrUpdateDevice(caps)

        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = ContentRect(0f, 0f, 2400f, 1080f, rotation = 1),
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frame ->
                frames.add(frame)
                scheduler.applyTouchFrame(frame)
            },
            minTapDwellMs = 0L,
            adaptiveHudPoints = true,
        )

        // Test all 8 compass directions even with gentle initial deflection (0.20 just past 0.12 deadzone!)
        for (deg in listOf(0, 45, 90, 135, 180, 225, 270, 315)) {
            frames.clear()
            bridge.batches.clear()
            val rad = Math.toRadians(deg.toDouble())
            val sx = (cos(rad) * 0.22).toFloat()
            val sy = (sin(rad) * 0.22).toFloat()

            now += 20L
            val moveOutcome = normalizer.process(
                RawInputEvent.RawMotionEvent(
                    deviceId = 7,
                    deviceSignature = caps.deviceSignature,
                    source = InputDevice.SOURCE_JOYSTICK,
                    eventTimeMs = now,
                    samples = listOf(AxisSampleFrame.of(now, MotionEvent.AXIS_X to sx, MotionEvent.AXIS_Y to sy)),
                ),
            )
            assertTrue(GameRuntimeInputBridge.dispatchAll(moveOutcome.events, runtime))

            // 1. TouchEventDispatcher emitted DOWN then MOVE with strictly increasing timestamp!
            assertEquals("Expected DOWN then MOVE on stick engage", listOf(Phase.DOWN, Phase.MOVE), frames.map { it.phase })
            assertTrue("MOVE time (${frames[1].time}) must be > DOWN time (${frames[0].time})", frames[1].time > frames[0].time)

            val origin = frames[0].contacts.single().position
            val target = frames[1].contacts.single().position
            val dx = target.x - origin.x
            val dy = target.y - origin.y
            val dist = hypot(dx, dy)
            assertTrue("Initial drag distance ($dist px) must clear drag threshold (>= 20px) for deg=$deg", dist >= 20f)

            val actualRad = atan2(dy.toDouble(), dx.toDouble())
            var angleDiff = Math.abs(Math.toDegrees(actualRad - rad)) % 360.0
            if (angleDiff > 180.0) angleDiff = 360.0 - angleDiff
            assertTrue("Direction mismatch for deg=$deg: diff=$angleDiff deg", angleDiff < 3.0)

            // 2. AccessibilityGestureScheduler merged/started cleanly and recovers from cancel by re-dragging from origin!
            // Push stick further out so batch 2 runs, then simulate Android cancelling gesture mid-walk!
            bridge.finish(completed = true)
            now += 20L
            val fullOut = normalizer.process(
                RawInputEvent.RawMotionEvent(
                    deviceId = 7,
                    deviceSignature = caps.deviceSignature,
                    source = InputDevice.SOURCE_JOYSTICK,
                    eventTimeMs = now,
                    samples = listOf(AxisSampleFrame.of(now, MotionEvent.AXIS_X to cos(rad).toFloat(), MotionEvent.AXIS_Y to sin(rad).toFloat())),
                ),
            )
            GameRuntimeInputBridge.dispatchAll(fullOut.events, runtime)
            // Simulate Android system cancelling the in-flight gesture!
            bridge.finish(completed = false)
            val recoveryStroke = bridge.batches.last().single()
            assertEquals("Cancel recovery must re-anchor at stick center X", origin.x, recoveryStroke.startX, 1f)
            assertEquals("Cancel recovery must re-anchor at stick center Y", origin.y, recoveryStroke.startY, 1f)
            assertTrue(
                "Cancel recovery must drag back to outer target instead of tapping dead at edge",
                hypot(recoveryStroke.endX - recoveryStroke.startX, recoveryStroke.endY - recoveryStroke.startY) > 60f,
            )

            // Release stick back to center before next direction
            bridge.finish(completed = true)
            now += 20L
            val centerOut = normalizer.process(
                RawInputEvent.RawMotionEvent(
                    deviceId = 7,
                    deviceSignature = caps.deviceSignature,
                    source = InputDevice.SOURCE_JOYSTICK,
                    eventTimeMs = now,
                    samples = listOf(AxisSampleFrame.of(now, MotionEvent.AXIS_X to 0f, MotionEvent.AXIS_Y to 0f)),
                ),
            )
            GameRuntimeInputBridge.dispatchAll(centerOut.events, runtime)
            bridge.finish(completed = true)
            assertEquals(0, runtime.activeTouchCount)
        }
    }

    @Test
    fun portraitToLandscapeRotationAndMultiTouchAtomicTapsStayClean() {
        var now = 200L
        val bridge = RecordingStrokeBridge()
        val scheduler = AccessibilityGestureScheduler(bridge, segmentMs = 24L, tapMs = 48L, holdKeepAliveMs = 48L)

        // Start in PORTRAIT (1080x2400) just like clicking Start from portrait MainActivity
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = ContentRect(0f, 0f, 1080f, 2400f, rotation = 0),
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { scheduler.applyTouchFrame(it) },
            minTapDwellMs = 0L,
            adaptiveHudPoints = true,
        )

        // Rotate to LANDSCAPE (2400x1080) as《星布谷地》enters full-screen gameplay
        assertTrue(runtime.updateContentRect(ContentRect(0f, 0f, 2400f, 1080f, rotation = 1)))

        // Walk with left stick + pan right camera + hold RT (use_tool) + tap X (bag) concurrently!
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(0.9f, 0f, now)))
        bridge.finish(true) // open stick stroke
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(0.8f, 0f, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 0.95f, timestampMs = now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(io.petitpad.poc.controller.GamepadButton.WEST, true, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(io.petitpad.poc.controller.GamepadButton.WEST, false, now + 40L)))

        bridge.finish(true)
        val batch = bridge.batches.last()
        // All coordinates MUST lie strictly inside landscape 2400x1080 bounds!
        for (s in batch) {
            assertTrue("Stroke startX=${s.startX} out of 0..2400", s.startX in 0f..2400f)
            assertTrue("Stroke startY=${s.startY} out of 0..1080", s.startY in 0f..1080f)
            assertTrue("Stroke endX=${s.endX} out of 0..2400", s.endX in 0f..2400f)
            assertTrue("Stroke endY=${s.endY} out of 0..1080", s.endY in 0f..1080f)
        }
        // Atomic OneShot tap for Bag ran inside the SAME batch with 48ms duration and willContinue=false!
        val bagStroke = batch.firstOrNull { !it.willContinue && it.durationMs == 48L }
        assertTrue("Bag tap must execute as single-batch 48ms OneShot stroke", bagStroke != null)

        // Release all cleanly leaves zero open pointers
        assertTrue(runtime.releaseAll())
        bridge.finish(true)
        assertEquals(0, runtime.activeTouchCount)
        assertEquals(0, scheduler.activeSlotCount)
    }

    @Test
    fun evdevUnsigned65535FallbackAutoAdaptsInsteadOfPeggingToFixedDirection() {
        // Simulate an Xbox Bluetooth descriptor where `getevent -i` omitted ABS_X/ABS_Y ranges
        val profile = ControllerDeviceRegistry.resolve(0x045E, 0x0B13, "Xbox Wireless Controller")
        val descriptor = EvdevDeviceDescriptor(
            node = "/dev/input/event7",
            busHex = "0005",
            vendorId = 0x045E,
            productId = 0x0B13,
            name = "Xbox Wireless Controller",
            transport = ControllerTransport.BLUETOOTH,
            profile = profile,
            hasGamepadKeys = true,
            absRanges = emptyMap(), // Missing ranges!
        )
        val parser = EvdevLineParser(descriptor, syncOnSynReport = true) { 100L }
        val events = mutableListOf<EvdevNormalizedEvent>()

        // Unsigned center 0x8000 (32768) -> MUST auto-upgrade to 0..65535 and normalize to ~0.0 (NOT +1.0!)
        assertTrue(parser.parse("EV_ABS ABS_X 00008000") { events.add(it); true })
        assertTrue(parser.parse("EV_ABS ABS_Y 00008000") { events.add(it); true })
        assertTrue(parser.parse("EV_SYN SYN_REPORT 00000000") { events.add(it); true })
        val rest = events.single() as EvdevNormalizedEvent.LeftStick
        assertEquals(0f, rest.x, 0.02f)
        assertEquals(0f, rest.y, 0.02f)

        // Full left (0x0000 = 0) -> -1.0, full up (0x0000 = 0) -> -1.0!
        events.clear()
        assertTrue(parser.parse("EV_ABS ABS_X 00000000") { events.add(it); true })
        assertTrue(parser.parse("EV_ABS ABS_Y 00000000") { events.add(it); true })
        assertTrue(parser.parse("EV_SYN SYN_REPORT 00000000") { events.add(it); true })
        val leftUp = events.single() as EvdevNormalizedEvent.LeftStick
        assertEquals(-1f, leftUp.x, 0.02f)
        assertEquals(-1f, leftUp.y, 0.02f)
    }
}
