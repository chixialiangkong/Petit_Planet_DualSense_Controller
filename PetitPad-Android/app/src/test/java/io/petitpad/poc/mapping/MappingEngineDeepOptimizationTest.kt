package io.petitpad.poc.mapping

import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import io.petitpad.poc.backend.EvdevAxisRange
import io.petitpad.poc.backend.EvdevBinaryPacketDecoder
import io.petitpad.poc.backend.EvdevCalibrationConfig
import io.petitpad.poc.backend.EvdevDeviceDescriptor
import io.petitpad.poc.backend.EvdevLineParser
import io.petitpad.poc.backend.EvdevNormalizedEvent
import io.petitpad.poc.backend.GamepadTargetSpec
import io.petitpad.poc.controller.ControllerDeviceRegistry
import io.petitpad.poc.controller.ControllerTransport
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.input.bridge.GameRuntimeInputBridge
import io.petitpad.poc.input.model.AxisRangeInfo
import io.petitpad.poc.input.model.AxisSampleFrame
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.RawInputEvent
import io.petitpad.poc.input.normalize.InputNormalizer
import io.petitpad.poc.input.profile.DeviceProfile
import io.petitpad.poc.input.profile.StickCalibrationConfig
import io.petitpad.poc.input.profile.TriggerCalibrationConfig
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.touch.TouchCommand
import io.petitpad.poc.touch.TouchEventDispatcher
import io.petitpad.poc.input.Point
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.hypot
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Regression test suite for the Deep Mapping Engine Audit & Optimization pass:
 * 1. Dual-source (digital L2/R2 + analog trigger) stuck-trigger bug eliminated in BOTH release orders.
 * 2. Native Linux binary `struct input_event` decoder (64-bit 24B & 32-bit 16B) + EvdevCalibrationConfig
 *    (stick center offset, hair-trigger travel remap, Nintendo swap, Xbox vs PlayStation 0x133/0x134).
 * 3. Camera recenter clean lift-gap (`recenterGapMs`) preventing single-frame whip-snap.
 * 4. Left-stick 2-step smooth engage ramp (`stickEngageRampMs`) preventing same-frame MOVE drop.
 * 5. Radial Tool Wheel (`LT + Right Stick`) smoothly aiming sectors without colliding with camera.
 * 6. TouchEventDispatcher injection success/failure telemetry counters.
 */
class MappingEngineDeepOptimizationTest {
    @Test
    fun rapidSamplesKeepFirstDragThresholdAndLatestDirection() {
        for (delay in listOf(1L, 4L, 7L, 8L, 10L)) {
            var now = 100L
            val frames = mutableListOf<Frame>()
            val rt = GameMappingRuntime(
                config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
                initialRect = rect, clockMs = { now }, emitKey = { _, _ -> false },
                emitTouchFrame = { frames.add(it); true }, supportsKeyEmission = false,
                stickEngageRampMs = 8L,
            )
            fun stick(x: Float, y: Float) = assertTrue(rt.onEvent(EvdevNormalizedEvent.LeftStick(x, y, now)))
            stick(0.15f, 0f)
            now += delay
            stick(0f, -0.151f)
            if (delay < 8L) assertEquals(1, frames.size)
            now = maxOf(now, 108L)
            assertTrue(rt.tick(now))
            assertEquals(listOf(Phase.DOWN, Phase.MOVE), frames.map { it.phase })
            val origin = frames.first().contacts.single().position
            val moved = frames.last().contacts.single().position
            assertEquals(origin.x, moved.x, 0.01f)
            assertTrue(origin.y - moved.y >= 22f)
            now += 10
            stick(0f, -0.151f)
            assertTrue(origin.y - frames.last().contacts.single().position.y < 22f)
            stick(0f, 0f)
            stick(0.15f, 0f)
            now += 3
            stick(0f, 0f)
            val released = frames.size
            assertTrue(rt.tick(now + 20))
            assertEquals(released, frames.size)
            assertEquals(0, rt.activeTouchCount)
        }
    }


    private val rect = ContentRect(0f, 0f, 2400f, 1080f, rotation = 1)

    private fun dualSenseCaps(deviceId: Int = 12): DeviceCapabilities = DeviceCapabilities(
        deviceId = deviceId,
        name = "Wireless Controller",
        vendorId = 0x054C,
        productId = 0x0CE6,
        descriptor = "bt:ds5:trigger-test",
        sources = InputDevice.SOURCE_GAMEPAD or InputDevice.SOURCE_JOYSTICK,
        hasGamepadKeys = true,
        hasJoystickAxes = true,
        motionRanges = listOf(
            AxisRangeInfo(MotionEvent.AXIS_X, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            AxisRangeInfo(MotionEvent.AXIS_Y, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            AxisRangeInfo(MotionEvent.AXIS_Z, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            AxisRangeInfo(MotionEvent.AXIS_RZ, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            AxisRangeInfo(MotionEvent.AXIS_LTRIGGER, InputDevice.SOURCE_JOYSTICK, 0f, 1f),
            AxisRangeInfo(MotionEvent.AXIS_RTRIGGER, InputDevice.SOURCE_JOYSTICK, 0f, 1f),
        ),
    )

    @Test
    fun dualSourceDigitalAndAnalogTriggersNeverStickInEitherReleaseOrder() {
        val caps = dualSenseCaps()
        val normalizer = InputNormalizer()
        normalizer.registerOrUpdateDevice(caps)

        var now = 100L
        val frames = mutableListOf<Frame>()
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = rect,
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frames.add(it); true },
            supportsKeyEmission = false,
        )

        fun sendKey(keyCode: Int, action: Int) {
            val out = normalizer.process(
                RawInputEvent.RawKeyEvent(12, caps.deviceSignature, keyCode, 0, action, source = InputDevice.SOURCE_GAMEPAD, eventTimeMs = now),
            )
            assertTrue(GameRuntimeInputBridge.dispatchAll(out.events, runtime))
        }

        fun sendRt(value: Float) {
            val out = normalizer.process(
                RawInputEvent.RawMotionEvent(
                    12, caps.deviceSignature, InputDevice.SOURCE_JOYSTICK, eventTimeMs = now,
                    samples = listOf(AxisSampleFrame.of(now, MotionEvent.AXIS_RTRIGGER to value)),
                ),
            )
            assertTrue(GameRuntimeInputBridge.dispatchAll(out.events, runtime))
        }

        // Order A: Digital R2 DOWN -> Analog rises to 0.90 -> Digital R2 UP (while analog=0.50) -> Analog drops to 0.0
        sendKey(KeyEvent.KEYCODE_BUTTON_R2, KeyEvent.ACTION_DOWN)
        assertEquals("RT digital DOWN must press use_tool", 1, runtime.activeTouchCount)
        now += 10L
        sendRt(0.90f)
        assertEquals(1, runtime.activeTouchCount)
        now += 10L
        sendRt(0.50f)
        sendKey(KeyEvent.KEYCODE_BUTTON_R2, KeyEvent.ACTION_UP)
        assertEquals("Analog is still active (0.50), must keep holding use_tool", 1, runtime.activeTouchCount)
        now += 10L
        sendRt(0.0f)
        assertEquals("Order A: RT must release cleanly with ZERO stuck touch!", 0, runtime.activeTouchCount)

        // Order B: Analog rises to 0.90 FIRST -> Digital R2 DOWN -> Analog drops to 0.0 -> Digital R2 UP
        now += 20L
        sendRt(0.90f)
        assertEquals("RT analog pull must press use_tool", 1, runtime.activeTouchCount)
        now += 10L
        sendKey(KeyEvent.KEYCODE_BUTTON_R2, KeyEvent.ACTION_DOWN)
        assertEquals(1, runtime.activeTouchCount)
        now += 10L
        sendRt(0.0f)
        assertEquals("Digital R2 is still down, must stay held", 1, runtime.activeTouchCount)
        now += 10L
        sendKey(KeyEvent.KEYCODE_BUTTON_R2, KeyEvent.ACTION_UP)
        assertEquals("Order B: RT must release cleanly with ZERO stuck touch!", 0, runtime.activeTouchCount)
    }

    @Test
    fun evdevBinaryDecoder64And32BitWithCalibrationAndBrandFaceLayout() {
        fun encodeEvent(packetSize: Int, type: Int, code: Int, value: Int): ByteArray {
            val buf = ByteBuffer.allocate(packetSize).order(ByteOrder.LITTLE_ENDIAN)
            if (packetSize == 24) {
                buf.putLong(1234L) // tv_sec
                buf.putLong(5678L) // tv_usec
            } else {
                buf.putInt(1234)
                buf.putInt(5678)
            }
            buf.putShort(type.toShort())
            buf.putShort(code.toShort())
            buf.putInt(value)
            return buf.array()
        }

        // 1) Xbox Series (64-bit 24B packets) with stick center offset + hair-trigger calibration + 0x133/0x134 check
        val xboxProfile = ControllerDeviceRegistry.resolve(0x045E, 0x0B13, "Xbox Wireless Controller")
        val xboxDesc = EvdevDeviceDescriptor(
            node = "/dev/input/event7",
            busHex = "0005",
            vendorId = 0x045E,
            productId = 0x0B13,
            name = "Xbox Wireless Controller",
            transport = ControllerTransport.BLUETOOTH,
            profile = xboxProfile,
            hasGamepadKeys = true,
            absRanges = mapOf(
                "ABS_X" to EvdevAxisRange(0, 65535),
                "ABS_Y" to EvdevAxisRange(0, 65535),
                "ABS_GAS" to EvdevAxisRange(0, 1023),
            ),
        )
        // Forward calibration via DeviceProfile -> GameRuntimeInputBridge -> GameRuntimeConfig JSON round-trip!
        val devProfile = DeviceProfile(
            deviceSignature = "045e:0b13:xbox",
            confirmedAsGamepad = true,
            deadzone = StickCalibrationConfig(leftCenterX = 0.10f, leftCenterY = -0.05f),
            trigger = TriggerCalibrationConfig(rightMinTravel = 0.10f, rightMaxTravel = 0.60f),
        )
        val wiredCfg = GameRuntimeConfig.fromJson(
            GameRuntimeInputBridge.applyDeviceCalibration(
                baseConfig = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
                deviceProfile = devProfile,
                normalizerAppliesAxisInvert = false,
            ).toJson(),
        )
        assertEquals(0.10f, wiredCfg.evdevCalibration.leftCenterX, 0.001f)
        assertEquals(0.60f, wiredCfg.evdevCalibration.rightMaxTravel, 0.001f)

        val xboxParser = EvdevLineParser(xboxDesc, syncOnSynReport = true, calibration = wiredCfg.evdevCalibration) { 500L }
        val decoder64 = EvdevBinaryPacketDecoder(EvdevBinaryPacketDecoder.PACKET_SIZE_64)
        val xboxEvents = mutableListOf<EvdevNormalizedEvent>()

        // Drifted resting ABS_X (+0.10 above center = 36044), hair-trigger ABS_GAS at 60% (=614), Xbox X (0x133), Xbox Y (0x134)
        val stream64 = encodeEvent(24, EvdevLineParser.EV_ABS, 0x00, 36044) +
            encodeEvent(24, EvdevLineParser.EV_ABS, 0x09, 614) +
            encodeEvent(24, EvdevLineParser.EV_SYN, EvdevLineParser.SYN_REPORT, 0) +
            encodeEvent(24, EvdevLineParser.EV_KEY, 0x133, 1) +
            encodeEvent(24, EvdevLineParser.EV_KEY, 0x134, 1)
        assertTrue(decoder64.decodeBuffer(stream64, stream64.size) { t, c, v ->
            xboxParser.parseRawEvent(t, c, v) { xboxEvents.add(it); true }
        })

        val stick = xboxEvents.filterIsInstance<EvdevNormalizedEvent.LeftStick>().single()
        assertEquals("Calibrated +0.10 resting drift must zero out cleanly", 0f, stick.x, 0.02f)
        val trigger = xboxEvents.filterIsInstance<EvdevNormalizedEvent.TriggerChange>().single()
        assertEquals("Hair-trigger at 60% maxTravel must remap to 1.0", 1.0f, trigger.value, 0.02f)
        val btns = xboxEvents.filterIsInstance<EvdevNormalizedEvent.ButtonChange>().map { it.button }
        assertEquals("Xbox Linux 0x133->WEST(X) and 0x134->NORTH(Y)", listOf(GamepadButton.WEST, GamepadButton.NORTH), btns)

        // 2) PlayStation DualSense (32-bit 16B packets): 0x133 -> NORTH (Triangle), 0x134 -> WEST (Square)
        val dsProfile = ControllerDeviceRegistry.resolve(0x054C, 0x0CE6, "Wireless Controller")
        val dsDesc = EvdevDeviceDescriptor(
            node = "/dev/input/event8",
            busHex = "0005",
            vendorId = 0x054C,
            productId = 0x0CE6,
            name = "Wireless Controller",
            transport = ControllerTransport.BLUETOOTH,
            profile = dsProfile,
            hasGamepadKeys = true,
        )
        val dsParser = EvdevLineParser(dsDesc, syncOnSynReport = true) { 600L }
        val decoder32 = EvdevBinaryPacketDecoder(EvdevBinaryPacketDecoder.PACKET_SIZE_32)
        val dsEvents = mutableListOf<EvdevNormalizedEvent>()
        val stream32 = encodeEvent(16, EvdevLineParser.EV_KEY, 0x133, 1) +
            encodeEvent(16, EvdevLineParser.EV_KEY, 0x134, 1)
        assertTrue(decoder32.decodeBuffer(stream32, stream32.size) { t, c, v ->
            dsParser.parseRawEvent(t, c, v) { dsEvents.add(it); true }
        })
        assertEquals(
            "DualSense Linux 0x133->NORTH(Triangle) and 0x134->WEST(Square)",
            listOf(GamepadButton.NORTH, GamepadButton.WEST),
            dsEvents.filterIsInstance<EvdevNormalizedEvent.ButtonChange>().map { it.button },
        )

        // 3) Nintendo Switch Pro face button swap via EvdevCalibrationConfig + SYN_DROPPED abort
        val nsProfile = ControllerDeviceRegistry.resolve(0x057E, 0x2009, "Pro Controller")
        val nsDesc = EvdevDeviceDescriptor(
            node = "/dev/input/event9",
            busHex = "0005",
            vendorId = 0x057E,
            productId = 0x2009,
            name = "Pro Controller",
            transport = ControllerTransport.BLUETOOTH,
            profile = nsProfile,
            hasGamepadKeys = true,
        )
        val nsParser = EvdevLineParser(nsDesc, syncOnSynReport = true, calibration = EvdevCalibrationConfig()) { 700L }
        val nsEvents = mutableListOf<EvdevNormalizedEvent>()
        assertTrue(nsParser.parseRawEvent(EvdevLineParser.EV_KEY, 0x131, 1) { nsEvents.add(it); true }) // B -> SOUTH
        assertTrue(nsParser.parseRawEvent(EvdevLineParser.EV_KEY, 0x130, 1) { nsEvents.add(it); true }) // A -> EAST
        assertEquals(listOf(GamepadButton.SOUTH, GamepadButton.EAST), nsEvents.filterIsInstance<EvdevNormalizedEvent.ButtonChange>().map { it.button })
        assertFalse("SYN_DROPPED must return false", nsParser.parseRawEvent(EvdevLineParser.EV_SYN, EvdevLineParser.SYN_DROPPED, 0) { true })
    }

    @Test
    fun cameraRecenterLiftGapAndLeftStickTwoStepRampPreventSameFrameDropAndWhipSnap() {
        var now = 1000L
        val frames = mutableListOf<Frame>()
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = rect,
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frames.add(it); true },
            supportsKeyEmission = false,
            recenterGapMs = 8L,
            stickEngageRampMs = 8L,
        )

        // 1) Left Stick 2-step ramp: t=1000 emits ONLY DOWN(origin), then t=1008 emits MOVE(engagePos)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(0.8f, 0f, now)))
        assertEquals("t=0 must emit ONLY DOWN at origin", listOf(Phase.DOWN), frames.map { it.phase })
        assertTrue("Runtime must require tick while stick ramp is pending", runtime.needsTick)

        now += 4L
        assertTrue(runtime.tick(now))
        assertEquals("At t+4ms (<8ms), MOVE must not fire yet", 1, frames.size)

        now += 4L
        assertTrue(runtime.tick(now))
        assertEquals("At t+8ms, MOVE must ramp outward cleanly", listOf(Phase.DOWN, Phase.MOVE), frames.map { it.phase })
        val downPos = frames[0].contacts.single().position
        val movePos = frames[1].contacts.single().position
        assertTrue("Ramp-out MOVE must travel >= 22px right", movePos.x - downPos.x >= 22f)

        // Release left stick cleanly before testing camera recenter gap
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(0f, 0f, now + 8L)))
        assertEquals(0, runtime.activeTouchCount)

        // 2) Camera Recenter lift-gap: pan right until boundary recenter triggers (~1.2s with smartRecenterLead)
        frames.clear()
        now = 2000L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(1.0f, 0f, now)))
        var recenterUpIdx = -1
        for (step in 1..140) {
            now += 16L
            val prevSize = frames.size
            assertTrue(runtime.tick(now))
            val newPhases = frames.subList(prevSize, frames.size).map { it.phase }
            if (Phase.UP in newPhases) {
                recenterUpIdx = frames.size - 1
                // Crucially, DOWN must NOT be emitted in the exact same tick as UP!
                assertFalse("Recenter with recenterGapMs=8 must NOT emit DOWN in the same frame as UP", Phase.DOWN in newPhases)
                assertEquals("Pointer must be lifted during the 8ms recenter gap", 0, runtime.activeTouchCount)
                break
            }
        }
        assertTrue("Camera pan must reach boundary and trigger recenter", recenterUpIdx >= 0)

        // Advance 4ms (< 8ms): finger stays cleanly lifted
        now += 4L
        assertTrue(runtime.tick(now))
        assertEquals(0, runtime.activeTouchCount)

        // Advance another 4ms (= 8ms): finger restarts cleanly at fresh DOWN position!
        now += 4L
        assertTrue(runtime.tick(now))
        assertEquals(1, runtime.activeTouchCount)
        assertEquals(Phase.DOWN, frames.last().phase)
    }

    @Test
    fun radialToolWheelUsesRightStickWithoutOpeningCameraAndReleasesCleanly() {
        var now = 100L
        val frames = mutableListOf<Frame>()
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = rect,
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frames.add(it); true },
            supportsKeyEmission = false,
            adaptiveHudPoints = true,
        )

        // 1. Hold LT -> presses tool_wheel finger at its HUD anchor
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = true, value = 0.95f, timestampMs = now)))
        assertEquals(1, runtime.activeTouchCount)
        val wheelCenter = frames.last().contacts.single().position

        // 2. Push Right Stick up-left (-0.8, -0.6) -> moves the SAME single finger radially (NEVER opens a 2nd camera finger!)
        now += 16L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(-0.8f, -0.6f, now)))
        assertEquals("Tool wheel must reuse its own finger without opening camera pointer", 1, runtime.activeTouchCount)
        val aimed = frames.last().contacts.single().position
        assertTrue("Aimed X=${aimed.x} must move left from center ${wheelCenter.x}", aimed.x < wheelCenter.x - 40f)
        assertTrue("Aimed Y=${aimed.y} must move up from center ${wheelCenter.y}", aimed.y < wheelCenter.y - 30f)
        assertTrue("Radial drag distance should be >= 60px", hypot(aimed.x - wheelCenter.x, aimed.y - wheelCenter.y) >= 60f)

        // 3. Release LT -> lifts finger cleanly at the chosen tool sector
        now += 16L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = true, value = 0.0f, timestampMs = now)))
        assertEquals(0, runtime.activeTouchCount)
        assertEquals(Phase.UP, frames.last().phase)
    }

    @Test
    fun touchDispatcherTracksInjectionSuccessAndFailureTelemetryCounters() {
        var now = 10L
        var shouldFail = false
        val dispatcher = TouchEventDispatcher(
            clockMs = { now += 5L; now },
            emit = { !shouldFail },
        )
        assertTrue(dispatcher.dispatchImmediate(TouchCommand.Down(1, Point(100f, 100f))))
        assertTrue(dispatcher.dispatchImmediate(TouchCommand.Move(1, Point(150f, 100f))))
        shouldFail = true
        assertFalse(dispatcher.dispatchImmediate(TouchCommand.Move(1, Point(200f, 100f))))
        shouldFail = false
        assertTrue(dispatcher.dispatchImmediate(TouchCommand.Up(1)))

        val snap = dispatcher.metrics.snapshot(dispatcher.activePointerCount)
        assertEquals(3L, snap.injectSuccessCount)
        assertEquals(1L, snap.injectFailureCount)
        assertEquals(1L, snap.droppedEvents)
        assertEquals(0, snap.activePointers)
    }
}
