package io.petitpad.poc.touch

import android.view.InputDevice
import android.view.MotionEvent
import io.petitpad.poc.backend.EvdevAxisRange
import io.petitpad.poc.backend.EvdevDeviceDescriptor
import io.petitpad.poc.backend.EvdevLineParser
import io.petitpad.poc.backend.EvdevNormalizedEvent
import io.petitpad.poc.backend.GamepadTargetSpec
import io.petitpad.poc.controller.ControllerDeviceRegistry
import io.petitpad.poc.controller.ControllerTransport
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.input.Point
import io.petitpad.poc.input.bridge.GameRuntimeInputBridge
import io.petitpad.poc.input.model.AxisRangeInfo
import io.petitpad.poc.input.model.AxisSampleFrame
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.RawInputEvent
import io.petitpad.poc.input.normalize.InputNormalizer
import io.petitpad.poc.mapping.GameMappingRuntime
import io.petitpad.poc.mapping.GameRuntimeConfig
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.PadButton
import io.petitpad.poc.profile.PadTouch
import io.petitpad.poc.profile.PetitPlanetGameRuleSet
import io.petitpad.poc.profile.ResolvedActionOutput
import io.petitpad.poc.profile.ScreenCoordMapper
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.sin
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Focused regression suite for multi-touch synthesis stability under simultaneous gameplay:
 * walking (left stick) + turning camera (right stick) + sprinting (LB) + using tool (RT) + interacting (A).
 */
class MultiTouchSynthesisEngineTest {

    private val rect20x9 = ContentRect(0f, 0f, 2400f, 1080f, rotation = 1)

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

    private class RecordingBridge : GestureStrokeBridge<RecordedStroke> {
        private var nextId = 1
        val batches = mutableListOf<List<RecordedStroke>>()
        var pending: ((Boolean) -> Unit)? = null
        var reject = false
        var concurrentDispatch = false

        override fun createStroke(
            startX: Float,
            startY: Float,
            endX: Float,
            endY: Float,
            durationMs: Long,
            willContinue: Boolean,
        ): RecordedStroke = RecordedStroke(nextId++, startX, startY, endX, endY, durationMs, willContinue, parentId = null)

        override fun continueStroke(
            prev: RecordedStroke,
            startX: Float,
            startY: Float,
            endX: Float,
            endY: Float,
            durationMs: Long,
            willContinue: Boolean,
        ): RecordedStroke {
            assertEquals("Continuation startX must match prev.endX", prev.endX, startX, 0.01f)
            assertEquals("Continuation startY must match prev.endY", prev.endY, startY, 0.01f)
            return RecordedStroke(nextId++, startX, startY, endX, endY, durationMs, willContinue, parentId = prev.id)
        }

        override fun dispatch(strokes: List<RecordedStroke>, onResult: (Boolean) -> Unit): Boolean {
            if (pending != null) concurrentDispatch = true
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

    // 1. PointerAllocator keeps pointerId strictly within 0..maxPointers-1 without immediate reuse thrash,
    //    and TouchEventDispatcher keeps strictly increasing timestamps across JOIN and consecutive gestures.
    @Test
    fun pointerIdsStayWithinTenFingerTableAndTimestampsNeverCollideAcrossGestures() {
        var now = 100L
        val frames = mutableListOf<Frame>()
        val dispatcher = TouchEventDispatcher(
            clockMs = { now }, // intentionally frozen clock to prove monotonic timestamp guards
            maxPointers = 10,
            emit = { frames.add(it); true },
        )

        // Repeatedly cycle 60 taps + concurrent multi-touch allocations -> pointerId must ALWAYS stay in 0..9!
        var lastSingleId = -1
        for (i in 0 until 60) {
            assertTrue(dispatcher.dispatchImmediate(TouchCommand.Down(200 + (i % 4), Point(1800f, 700f))))
            val id = frames.last().contacts.single().id
            assertTrue("Pointer ID $id must stay in 0..9 for Unity/touchscreen compatibility", id in 0..9)
            if (lastSingleId >= 0) {
                assertTrue("Must not immediately reuse just-released pointer ID $id when others are free", id != lastSingleId)
            }
            lastSingleId = id
            assertTrue(dispatcher.dispatchImmediate(TouchCommand.Up(200 + (i % 4))))
        }

        // Simultaneous 5-finger JOIN burst at the exact same clock tick must still produce strictly increasing timestamps!
        assertTrue(dispatcher.dispatchImmediate(TouchCommand.Down(-1, Point(360f, 810f)))) // walk
        assertTrue(dispatcher.dispatchImmediate(TouchCommand.Down(-10, Point(1200f, 360f)))) // camera
        assertTrue(dispatcher.dispatchImmediate(TouchCommand.Down(201, Point(2124f, 778f)))) // use_tool
        assertTrue(dispatcher.dispatchImmediate(TouchCommand.Down(205, Point(2028f, 610f)))) // interact
        assertTrue(dispatcher.dispatchImmediate(TouchCommand.Down(202, Point(1891f, 883f)))) // sprint
        assertTrue(dispatcher.dispatchImmediate(TouchCommand.CancelAll))

        for (i in 1 until frames.size) {
            assertTrue(
                "Frame $i time (${frames[i].time}) must be strictly > frame ${i - 1} time (${frames[i - 1].time})",
                frames[i].time > frames[i - 1].time,
            )
            assertTrue(
                "Every pointer ID in frame $i must stay in 0..9",
                frames[i].contacts.all { it.id in 0..9 },
            )
        }
    }

    // 2. Spatial non-overlap: camera safe swipe box NEVER collides with interact, use_tool, sprint,
    //    tool_wheel, stow_tool, bag, or left stick across all phone & tablet aspect ratios; AND custom
    //    buttons calibrated inside the camera zone trigger dynamic active-contact avoidance!
    @Test
    fun cameraSafeBoundsNeverCollideWithGameplayButtonsAndDynamicallyAvoidsCustomOverlap() {
        val screens = listOf(
            1920 to 1080, // 16:9
            2160 to 1080, // 18:9
            2340 to 1080, // 19.5:9
            2400 to 1080, // 20:9
            3200 to 1440, // 20:9 QHD+
            2520 to 1080, // 21:9
            2560 to 1600, // 16:10 tablet
            2160 to 1440, // 3:2 tablet
            2048 to 1536, // 4:3 tablet
        )
        val rightClusterActions = listOf("use_tool", "interact", "sprint", "tool_wheel", "stow_tool", "bag")
        val planet = GameProfile.planet()

        for ((w, h) in screens) {
            val rect = ContentRect(0f, 0f, w.toFloat(), h.toFloat(), rotation = 1)
            val cam = ScreenCoordMapper.cameraSafeBounds(rect)
            val stickRadius = ScreenCoordMapper.circularStickRadiusPx(rect, planet.radius)
            val stickCenter = ScreenCoordMapper.stickCenter(
                planet.centerX,
                planet.centerY,
                planet.radius,
                rect,
                PetitPlanetGameRuleSet.resolveDefaultLeftStickAnchor(planet.centerX, planet.centerY, true),
            )
            assertTrue(
                "Camera left (${cam.left}) must clear left stick right edge (${stickCenter.x + stickRadius}) on ${w}x$h",
                cam.left >= stickCenter.x + stickRadius,
            )
            for (actionId in rightClusterActions) {
                val out = PetitPlanetGameRuleSet.resolveOutput(actionId, planet.buttons, fullTouch = true, hybridTouch = true)
                assertTrue(out is ResolvedActionOutput.Touch)
                val target = (out as ResolvedActionOutput.Touch).target
                val pt = ScreenCoordMapper.resolveAdaptiveHudPoint(target.u, target.v, rect)
                val insideCamera = pt.x in cam.left..cam.right && pt.y in cam.top..cam.bottom
                assertFalse(
                    "Action '$actionId' at (${pt.x}, ${pt.y}) must NOT overlap camera box [${cam.left}..${cam.right}, ${cam.top}..${cam.bottom}] on ${w}x$h",
                    insideCamera,
                )
            }
        }

        // Dynamic active-contact avoidance: user drags Interact right onto the camera's preferred start point!
        val camBox = ScreenCoordMapper.cameraSafeBounds(rect20x9)
        val customInteractU = (camBox.left + camBox.width * 0.22f) / rect20x9.width
        val customInteractV = (camBox.top + camBox.height * 0.50f) / rect20x9.height
        val customProfile = GameProfile.planet().copy(
            buttons = GameProfile.planet().buttons.assign(PadButton.CROSS, PadTouch.point(customInteractU, customInteractV)),
        )
        var now = 100L
        val frames = mutableListOf<Frame>()
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(customProfile, GamepadTargetSpec()),
            initialRect = rect20x9,
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frames.add(it); true },
            supportsKeyEmission = false,
            adaptiveHudPoints = true,
        )
        // Hold custom Interact first, then start turning right stick rightwards (whose smart-lead anchor aims near left side of camBox)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, now)))
        val interactPos = frames.last().contacts.single().position
        now += 8L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(1.0f, 0.0f, now)))
        val joinFrame = frames.last { it.phase == Phase.JOIN }
        val camPos = joinFrame.contacts[joinFrame.index].position
        val dist = hypot(camPos.x - interactPos.x, camPos.y - interactPos.y)
        assertTrue("Camera start must dynamically separate from active custom button (dist=$dist px)", dist >= 48f)
        assertTrue(camPos.x in camBox.left..camBox.right && camPos.y in camBox.top..camBox.bottom)
    }

    // 3. Atomic multi-slot MOVE batching: simultaneous walk + camera + tool + interact merges MOVE frames
    //    inside tick() and batched MotionEvent history / EV_SYN reports without dropping any edge.
    @Test
    fun atomicBatchingMergesSimultaneousWalkAndCameraMovesIntoSingleFrame() {
        var now = 200L
        val frames = mutableListOf<Frame>()
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = rect20x9,
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frames.add(it); true },
            supportsKeyEmission = false,
            minTapDwellMs = 40L,
            recenterGapMs = 8L,
            stickEngageRampMs = 8L,
        )

        // Start walk + camera + RT tool + A interact simultaneously
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(0.8f, 0f, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(0.9f, 0.1f, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 0.95f, timestampMs = now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, now)))
        assertEquals(4, runtime.activeTouchCount)

        // At t+8ms, BOTH LeftStick ramp MOVE and RightStick camera MOVE fire in ONE tick -> MUST merge into 1 MOVE frame!
        frames.clear()
        now += 8L
        assertTrue(runtime.tick(now))
        assertEquals("Simultaneous walk + camera move in one tick must emit ONE merged MOVE frame", 1, frames.size)
        assertEquals(Phase.MOVE, frames.single().phase)
        assertEquals(4, frames.single().contacts.size)

        // Batched Android MotionEvent with 4 historical LeftStick samples via GameRuntimeInputBridge coalesces to 1 MOVE!
        val caps = DeviceCapabilities(
            deviceId = 7,
            name = "DualSense Wireless Controller",
            vendorId = 0x054C,
            productId = 0x0CE6,
            descriptor = "bt:ds5:batch",
            sources = InputDevice.SOURCE_GAMEPAD or InputDevice.SOURCE_JOYSTICK,
            hasGamepadKeys = true,
            hasJoystickAxes = true,
            motionRanges = listOf(
                AxisRangeInfo(MotionEvent.AXIS_X, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
                AxisRangeInfo(MotionEvent.AXIS_Y, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
                AxisRangeInfo(MotionEvent.AXIS_Z, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
                AxisRangeInfo(MotionEvent.AXIS_RZ, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            ),
        )
        val norm = InputNormalizer()
        norm.registerOrUpdateDevice(caps)
        frames.clear()
        now += 16L
        val batchedMotion = RawInputEvent.RawMotionEvent(
            deviceId = 7,
            deviceSignature = caps.deviceSignature,
            source = InputDevice.SOURCE_JOYSTICK,
            eventTimeMs = now,
            historySize = 3,
            samples = listOf(
                AxisSampleFrame.of(now - 6L, MotionEvent.AXIS_X to 0.85f, MotionEvent.AXIS_Y to -0.10f),
                AxisSampleFrame.of(now - 4L, MotionEvent.AXIS_X to 0.90f, MotionEvent.AXIS_Y to -0.20f),
                AxisSampleFrame.of(now - 2L, MotionEvent.AXIS_X to 0.95f, MotionEvent.AXIS_Y to -0.30f),
                AxisSampleFrame.of(now, MotionEvent.AXIS_X to 1.00f, MotionEvent.AXIS_Y to -0.40f),
            ),
        )
        assertTrue(GameRuntimeInputBridge.dispatchAll(norm.process(batchedMotion).events, runtime))
        assertEquals("4 batched historical stick samples must coalesce into ONE MOVE frame", 1, frames.size)
        assertEquals(Phase.MOVE, frames.single().phase)

        // Evdev SYN_REPORT batching invokes runBatch once when multiple controls update in the same kernel frame
        var batchCalls = 0
        val profile = ControllerDeviceRegistry.resolve(0x054C, 0x0CE6, "Wireless Controller")
        val desc = EvdevDeviceDescriptor(
            node = "/dev/input/event8",
            busHex = "0005",
            vendorId = 0x054C,
            productId = 0x0CE6,
            name = "Wireless Controller",
            transport = ControllerTransport.BLUETOOTH,
            profile = profile,
            hasGamepadKeys = true,
            absRanges = mapOf(
                "ABS_X" to EvdevAxisRange(0, 255),
                "ABS_Y" to EvdevAxisRange(0, 255),
                "ABS_RX" to EvdevAxisRange(0, 255),
                "ABS_RY" to EvdevAxisRange(0, 255),
            ),
        )
        val synEvents = mutableListOf<EvdevNormalizedEvent>()
        val parser = EvdevLineParser(
            descriptor = desc,
            syncOnSynReport = true,
            runBatch = { block -> batchCalls++; block() },
            clockMs = { now },
        )
        assertTrue(parser.parse("EV_ABS ABS_X 000000ff") { synEvents.add(it); true })
        assertTrue(parser.parse("EV_ABS ABS_RX 000000ff") { synEvents.add(it); true })
        assertTrue(parser.parse("EV_SYN SYN_REPORT 00000000") { synEvents.add(it); true })
        assertEquals(1, batchCalls)
        assertEquals(2, synEvents.size)
    }

    // 4. Held action auto-recovery & failed-UP automatic retry & double-tap leak prevention:
    //    walking + turning camera + holding use_tool + holding interact survive SAFE_SEPARATED cancel
    //    AND transient DOWN/UP rejections with ZERO dropped holds and ZERO stuck fingers!
    @Test
    fun heldToolInteractAndDoubleTapSprintSurviveRejectionsAndSafeSeparatedCancel() {
        var now = 100L
        val frames = mutableListOf<Frame>()
        var failMode: (Frame) -> Boolean = { false }
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = rect20x9,
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frame ->
                val reject = failMode(frame)
                if (!reject) frames.add(frame)
                !reject
            },
            supportsKeyEmission = false,
            minTapDwellMs = 40L,
            recenterGapMs = 8L,
            stickEngageRampMs = 8L,
        )

        // Start walking + camera + holding RT (use_tool) + holding A (interact)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(0.9f, -0.2f, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(0.8f, 0f, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 0.95f, timestampMs = now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, now)))
        now += 8L
        assertTrue(runtime.tick(now))
        assertEquals(4, runtime.activeTouchCount)

        // Trigger 3 consecutive MOVE rejections -> SAFE_SEPARATED emits CANCEL clearing all 4 active pointers!
        failMode = { it.phase == Phase.MOVE }
        repeat(3) {
            now += 16L
            runtime.tick(now)
        }
        assertTrue("SAFE_SEPARATED must emit CANCEL", frames.any { it.phase == Phase.CANCEL })
        assertEquals(0, runtime.activeTouchCount)

        // Clear fault -> ticks MUST automatically rebuild ALL 4 contacts (walk + camera + tool + interact)!
        failMode = { false }
        repeat(4) {
            now += 16L
            assertTrue(runtime.tick(now))
        }
        assertEquals("Walk + Camera + Tool + Interact must ALL auto-recover after CANCEL", 4, runtime.activeTouchCount)

        // Simulate transient UP failure when releasing RT (use_tool) -> automatic tick retry releases cleanly!
        failMode = { it.phase == Phase.LEAVE }
        assertFalse(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 0.0f, timestampMs = now)))
        assertEquals(4, runtime.activeTouchCount)
        failMode = { false }
        now += 16L
        assertTrue(runtime.tick(now))
        assertEquals("Failed RT release must auto-retry and clean up on next tick", 3, runtime.activeTouchCount)

        // Simulate rapid double-tap Sprint (LB) while walking + camera + holding RT (use_tool)
        // (release SOUTH first so LB+SOUTH doesn't intentionally trigger the sow_seed chord)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, false, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 0.95f, timestampMs = now)))
        assertEquals(3, runtime.activeTouchCount) // walk + camera + use_tool
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.LB, true, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.LB, false, now + 10L)))
        assertEquals(4, runtime.activeTouchCount) // Sprint tap #1 down (40ms dwell) alongside walk + camera + tool
        // Press A (interact) while Sprint dwell is still active -> all 5 simultaneous fingers!
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, now + 12L)))
        assertEquals(5, runtime.activeTouchCount)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, false, now + 14L)))
        assertEquals(4, runtime.activeTouchCount)
        failMode = { it.phase == Phase.LEAVE }
        now += 20L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.LB, true, now)))
        assertFalse(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.LB, false, now + 4L)))
        failMode = { false }
        // Advance past tap #1 dwell window -> tap #1 STILL cleanly releases instead of leaking!
        now += 40L
        assertTrue(runtime.tick(now))
        assertEquals("Tap #1 must NOT leak after failed double-tap close", 3, runtime.activeTouchCount)

        // Verify nextWorkDelayMs wakes right on time for 8ms recenter/ramp deadlines even at 60Hz (16ms)!
        assertTrue(runtime.releaseAll())
        assertEquals(0, runtime.activeTouchCount)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(0.8f, 0f, now)))
        assertEquals("60Hz runtime must wake at 8ms stickEngageRampMs instead of waiting 16ms", 8L, runtime.nextWorkDelayMs(now, 16L))
    }

    // 5. AccessibilityGestureScheduler:
    //    (a) Zero head-of-line blocking when another button does rapid UP -> DOWN while walk/camera move
    //    (b) Active multi-touch batches harmonize stationary keep-alive duration to segmentMs (NOT 48ms!)
    //    (c) Camera recenter strictly separates OldCamera UP and NewCamera DOWN across batches (zero 2-finger pinch!)
    //    (d) Synchronous rejection exposes needsRecoveryDispatch & recovers via retryPendingDispatch()
    @Test
    fun accessibilitySchedulerEliminatesKeepAliveStallHeadOfLineBlockingAndCameraRecenterOverlap() {
        val bridge = RecordingBridge()
        val scheduler = AccessibilityGestureScheduler(
            bridge = bridge,
            segmentMs = 16L,
            tapMs = 36L,
            releaseMs = 8L,
            holdKeepAliveMs = 48L,
        )

        // Open 4 simultaneous contacts: walk(0), camera(1, relative), tool(2), interact(3)
        var now = 100L
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = rect20x9,
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = scheduler::applyTouchFrame,
            supportsKeyEmission = false,
            minTapDwellMs = 0L,
            adaptiveHudPoints = true,
        )

        assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(0.9f, 0f, now)))
        bridge.finish(true) // completes Batch 1 (left stick) -> dispatches keep-alive Batch 2
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(1.0f, 0f, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 0.95f, timestampMs = now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, now)))
        bridge.finish(true) // completes Batch 2 -> dispatches Batch 3 (walk + camera + tool + interact)
        assertEquals(4, bridge.batches.last().size)
        bridge.finish(true) // completes Batch 3 -> all 4 strokes now open on system
        assertEquals(4, scheduler.activeSystemPointerCount)

        // (a) Keep-alive duration harmonization: while tool(2) & interact(3) & walk(0) are steady and ONLY camera(1) moves,
        //     stationary held pointers MUST use segmentMs (16ms), NOT holdKeepAliveMs (48ms)!
        now += 16L
        assertTrue(runtime.tick(now))
        bridge.finish(true)
        val activeBatch = bridge.batches.last()
        assertEquals(4, activeBatch.size)
        assertTrue(
            "Every stroke in active walk+camera+tool+interact batch must stay at 16ms (durations=${activeBatch.map { it.durationMs }})",
            activeBatch.all { it.durationMs == 16L },
        )

        // (b) Camera recenter separation: pan continuously until boundary recenter fires while holding walk+tool+interact!
        var sawLiftBatch = false
        var sawRestartAfterLift = false
        for (i in 0 until 120) {
            now += 16L
            assertTrue(runtime.tick(now))
            bridge.finish(true)
            val batch = bridge.batches.last()
            val closingStrokes = batch.filter { !it.willContinue }
            val newlyCreatedStrokes = batch.filter { it.parentId == null && it.willContinue }
            if (closingStrokes.isNotEmpty()) {
                sawLiftBatch = true
                // CRITICAL: Old camera UP and new camera DOWN must NEVER appear in the SAME batch!
                assertTrue(
                    "Recenter lift batch must NOT start a second overlapping camera finger in the same batch!",
                    newlyCreatedStrokes.isEmpty(),
                )
                // Complete lift batch -> very next batch cleanly starts the new camera finger!
                bridge.finish(true)
                val nextBatch = bridge.batches.last()
                assertTrue(
                    "Next batch after recenter lift must cleanly start new camera finger",
                    nextBatch.any { it.parentId == null && it.willContinue },
                )
                sawRestartAfterLift = true
                break
            }
        }
        assertTrue("Expected camera pan to reach recenter boundary", sawLiftBatch)
        assertTrue("Expected new camera finger to start cleanly in the batch after lift", sawRestartAfterLift)
        assertFalse("Scheduler must never dispatch overlapping gestures", bridge.concurrentDispatch)

        // (c) Zero head-of-line blocking: while batch is in-flight, rapid button UP -> DOWN on slot 9
        //     must NOT block independent stick slot 0 Move from executing in the very next batch!
        val holBridge = RecordingBridge()
        val holSched = AccessibilityGestureScheduler(holBridge, segmentMs = 16L, tapMs = 36L, holdKeepAliveMs = 48L)
        holSched.setContact(0, 360f, 810f, pressed = true)
        holSched.setContact(9, 2028f, 610f, pressed = true)
        holBridge.finish(true) // opens 0 & 9
        holBridge.finish(true) // steady batch in flight
        // Queue rapid UP(9) -> DOWN(9) BEFORE Move(0) while batch is in flight!
        holSched.setContact(9, 2028f, 610f, pressed = false)
        holSched.setContact(9, 2028f, 610f, pressed = true)
        holSched.setContact(0, 460f, 810f, pressed = true)
        holBridge.finish(true)
        val unblockedBatch = holBridge.batches.last()
        val walkMoved = unblockedBatch.any { it.startX == 360f && it.endX == 460f && it.willContinue }
        val buttonClosed = unblockedBatch.any { it.endX == 2028f && !it.willContinue }
        assertTrue("Walk Move(0) must NOT be head-of-line blocked behind button UP->DOWN!", walkMoved)
        assertTrue("Button UP(9) must still execute in strict boundary order", buttonClosed)

        // (d) Synchronous dispatch rejection with ONLY a held button exposes needsRecoveryDispatch & recovers!
        val rejBridge = RecordingBridge()
        val rejSched = AccessibilityGestureScheduler(rejBridge, segmentMs = 16L)
        rejBridge.reject = true
        rejSched.setContact(2, 2124f, 778f, pressed = true)
        assertFalse(rejSched.isInFlight)
        assertTrue("Sync rejection with desired held button must flag needsRecoveryDispatch", rejSched.needsRecoveryDispatch)
        rejBridge.reject = false
        assertTrue("retryPendingDispatch must recover held button cleanly", rejSched.retryPendingDispatch())
        assertTrue(rejSched.isInFlight)
        rejBridge.finish(true)
        assertEquals(1, rejSched.activeSystemPointerCount)
    }

    // 6. Full 5-finger gameplay stress test (both UID 2000 direct frames AND Accessibility scheduler):
    //    continuous 360-degree walking + camera panning + repeated sprinting + tool holds + interact holds.
    @Test
    fun fullFiveFingerGameplayStressOnBothEnginesLeavesZeroDropsOrStuckPointers() {
        val bridge = RecordingBridge()
        val scheduler = AccessibilityGestureScheduler(bridge, segmentMs = 16L, tapMs = 36L, holdKeepAliveMs = 48L)
        var now = 1_000L
        val frames = mutableListOf<Frame>()
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = rect20x9,
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frame ->
                frames.add(frame)
                scheduler.applyTouchFrame(frame)
            },
            supportsKeyEmission = false,
            minTapDwellMs = 0L,
            adaptiveHudPoints = true,
        )

        for (step in 0 until 400) {
            now += 16L
            val angle = step * 0.09
            assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(cos(angle).toFloat(), sin(angle).toFloat(), now)))
            assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(0.85f, if (step % 60 < 30) 0.15f else -0.15f, now)))
            // Toggle RT (use_tool), A (interact), and tap LB (sprint) while continuously walking & turning camera
            if (step % 20 == 0) assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(false, 0.95f, now)))
            if (step % 20 == 14) assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(false, 0.0f, now)))
            if (step % 25 == 2) assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, now)))
            if (step % 25 == 18) assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, false, now)))
            if (step % 30 == 5) assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.LB, true, now)))
            if (step % 30 == 7) assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.LB, false, now)))
            assertTrue(runtime.tick(now))
            // Simulate periodic system cancellations mid-combo!
            bridge.finish(completed = step % 75 != 40)
            if (scheduler.needsRecoveryDispatch) scheduler.retryPendingDispatch()
        }

        assertTrue(runtime.releaseAll())
        repeat(4) { bridge.finish(true) }
        assertEquals(0, runtime.activeTouchCount)
        assertEquals(0, scheduler.desiredPointerCount)
        assertEquals(0, scheduler.activeSystemPointerCount)
        assertFalse(bridge.concurrentDispatch)
        assertEquals(0L, runtime.metricsSnapshot().droppedEvents)
        for (i in 1 until frames.size) {
            assertTrue("Timestamps must never decrease", frames[i].time > frames[i - 1].time)
            assertTrue("All pointer IDs must stay in 0..9", frames[i].contacts.all { it.id in 0..9 })
        }
    }
}
