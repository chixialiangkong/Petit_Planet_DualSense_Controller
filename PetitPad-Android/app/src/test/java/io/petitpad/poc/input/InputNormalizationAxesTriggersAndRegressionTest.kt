package io.petitpad.poc.input

import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import io.petitpad.poc.backend.EvdevAxisRange
import io.petitpad.poc.backend.EvdevDeviceDescriptor
import io.petitpad.poc.backend.EvdevLineParser
import io.petitpad.poc.backend.EvdevNormalizedEvent
import io.petitpad.poc.controller.ControllerDeviceRegistry
import io.petitpad.poc.controller.ControllerTransport
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.input.bridge.GameRuntimeInputBridge
import io.petitpad.poc.input.diagnostic.InputDiagnostics
import io.petitpad.poc.input.model.AxisRangeInfo
import io.petitpad.poc.input.model.AxisSampleFrame
import io.petitpad.poc.input.model.ButtonPhase
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.InputDeviceClass
import io.petitpad.poc.input.model.NormalizedInputEvent
import io.petitpad.poc.input.model.PipelineStageStatus
import io.petitpad.poc.input.model.RawInputEvent
import io.petitpad.poc.input.model.StandardButton
import io.petitpad.poc.input.normalize.AxisNormalizerEngine
import io.petitpad.poc.input.normalize.DeadzoneConfig
import io.petitpad.poc.input.normalize.DeadzoneProcessor
import io.petitpad.poc.input.normalize.InputNormalizer
import io.petitpad.poc.input.profile.AxisBinding
import io.petitpad.poc.input.profile.AxisMappingConfig
import io.petitpad.poc.input.profile.ButtonBinding
import io.petitpad.poc.input.profile.DeviceProfile
import io.petitpad.poc.input.profile.DeviceProfileCodec
import io.petitpad.poc.input.profile.DeviceProfileFileStore
import io.petitpad.poc.input.profile.StickCalibrationConfig
import io.petitpad.poc.input.profile.TriggerCalibrationConfig
import io.petitpad.poc.mapping.GameMappingRuntime
import io.petitpad.poc.mapping.GameRuntimeConfig
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.MappingTuning
import java.io.File
import kotlin.io.path.createTempDirectory
import kotlin.math.hypot
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Tests Sections 12.3 (Sticks, asymmetric ranges, deadzone, history, drift),
 * 12.4 (Triggers [-1,1]/[0,1]/BRAKE-GAS/digital/hysteresis, HAT diagonal & dedup),
 * 12.5 (End-to-end Petit Planet gameplay regression via GameRuntimeInputBridge),
 * Section 10 (DeviceProfile persistence/isolation/corruption fallback), and
 * Section 11 (5-stage diagnostic classification).
 */
class InputNormalizationAxesTriggersAndRegressionTest {

    @Test
    fun asymmetricAxisRangesNonFiniteOutOfBoundsAndInversionNormalizeCorrectly() {
        // Asymmetric signed range: min = -0.8, max = 1.0
        assertEquals(-1.0f, AxisNormalizerEngine.normalizeBidirectional(-0.8f, -0.8f, 1.0f), 0.001f)
        assertEquals(-0.5f, AxisNormalizerEngine.normalizeBidirectional(-0.4f, -0.8f, 1.0f), 0.001f)
        assertEquals(0.0f, AxisNormalizerEngine.normalizeBidirectional(0.0f, -0.8f, 1.0f), 0.001f)
        assertEquals(0.5f, AxisNormalizerEngine.normalizeBidirectional(0.5f, -0.8f, 1.0f), 0.001f)
        assertEquals(1.0f, AxisNormalizerEngine.normalizeBidirectional(1.0f, -0.8f, 1.0f), 0.001f)

        // Unsigned 8-bit [0, 255]
        assertEquals(-1.0f, AxisNormalizerEngine.normalizeBidirectional(0f, 0f, 255f), 0.001f)
        assertEquals(0.0f, AxisNormalizerEngine.normalizeBidirectional(127.5f, 0f, 255f), 0.001f)
        assertEquals(1.0f, AxisNormalizerEngine.normalizeBidirectional(255f, 0f, 255f), 0.001f)

        // Out-of-bounds clamped strictly to [-1, 1]
        assertEquals(1.0f, AxisNormalizerEngine.normalizeBidirectional(999f, -1f, 1f), 0.001f)
        assertEquals(-1.0f, AxisNormalizerEngine.normalizeBidirectional(-999f, -1f, 1f), 0.001f)

        // Non-finite & invalid ranges safely return 0
        assertEquals(0.0f, AxisNormalizerEngine.normalizeBidirectional(Float.NaN, -1f, 1f), 0.001f)
        assertEquals(0.0f, AxisNormalizerEngine.normalizeBidirectional(Float.POSITIVE_INFINITY, -1f, 1f), 0.001f)
        assertEquals(0.0f, AxisNormalizerEngine.normalizeBidirectional(Float.NEGATIVE_INFINITY, -1f, 1f), 0.001f)
        assertEquals(0.0f, AxisNormalizerEngine.normalizeBidirectional(0.5f, 1f, 1f), 0.001f)

        // Inversion flips sign
        assertEquals(-0.75f, AxisNormalizerEngine.normalizeBidirectional(0.75f, -1f, 1f, invert = true), 0.001f)

        // Trigger unidirectional normalization across [-1, 1] AND [0, 1]
        assertEquals(0.0f, AxisNormalizerEngine.normalizeUnidirectional(-1f, -1f, 1f), 0.001f)
        assertEquals(0.5f, AxisNormalizerEngine.normalizeUnidirectional(0f, -1f, 1f), 0.001f)
        assertEquals(1.0f, AxisNormalizerEngine.normalizeUnidirectional(1f, -1f, 1f), 0.001f)
        assertEquals(0.0f, AxisNormalizerEngine.normalizeUnidirectional(Float.NaN, 0f, 1f), 0.001f)
    }

    @Test
    fun radialDeadzoneEdgeContinuityDiagonalClampingAndDriftGuard() {
        val dz = DeadzoneProcessor(DeadzoneConfig(deadZone = 0.12f, responseCurve = 1.0f, sensitivity = 1.0f))

        // Inside radial deadzone -> strictly zero
        val inside = dz.process(0.08f, 0.08f) // r ~ 0.113 <= 0.12
        assertFalse(inside.active)
        assertEquals(0f, inside.x, 0f)
        assertEquals(0f, inside.y, 0f)

        // Continuity right outside deadzone edge (no sudden jump!)
        val justOutside = dz.process(0.121f, 0f)
        assertTrue(justOutside.active)
        assertTrue("Expected smooth near-zero onset at edge, got ${justOutside.x}", justOutside.x in 0.0005f..0.005f)

        // Diagonal radial clamping: (1, 1) has magnitude 1.0 (NOT 1.414!)
        val diag = dz.process(1f, 1f)
        assertTrue(diag.active)
        assertEquals(1.0f, hypot(diag.x, diag.y), 0.001f)
        assertEquals(diag.x, diag.y, 0.001f)

        // Return to center -> zero
        val center = dz.process(0f, 0f)
        assertFalse(center.active)
        assertEquals(0f, center.x, 0f)
        assertEquals(0f, center.y, 0f)

        // Drift guard compensates tiny 0.02 stationary drift without suppressing real 0.25 deflection
        val driftDz = DeadzoneProcessor(
            DeadzoneConfig(deadZone = 0.12f, enableDriftGuard = true, driftGuardThreshold = 0.03f),
        )
        repeat(15) { driftDz.process(0.02f, -0.015f) }
        assertFalse(driftDz.process(0.02f, -0.015f).active)
        val realInput = driftDz.process(0.25f, 0f)
        assertTrue("Real small input outside deadzone must survive drift guard", realInput.active && realInput.x > 0.10f)
    }

    @Test
    fun missingAxesNeverOverwriteValidStickAndHistorySamplesConsumeInChronologicalOrder() {
        val caps = DeviceCapabilities(
            deviceId = 5,
            name = "DualSense Wireless Controller",
            vendorId = 0x054C,
            productId = 0x0CE6,
            descriptor = "desc-ds5",
            sources = InputDevice.SOURCE_GAMEPAD or InputDevice.SOURCE_JOYSTICK,
            hasGamepadKeys = true,
            hasJoystickAxes = true,
            hasHatAxes = true,
            motionRanges = listOf(
                AxisRangeInfo(MotionEvent.AXIS_X, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
                AxisRangeInfo(MotionEvent.AXIS_Y, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
                AxisRangeInfo(MotionEvent.AXIS_Z, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
                AxisRangeInfo(MotionEvent.AXIS_RZ, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
                AxisRangeInfo(MotionEvent.AXIS_HAT_X, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
                AxisRangeInfo(MotionEvent.AXIS_HAT_Y, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            ),
        )

        val profile = DeviceProfile(
            deviceSignature = caps.deviceSignature,
            confirmedAsGamepad = true,
            axes = AxisMappingConfig(
                leftY = AxisBinding(MotionEvent.AXIS_Y, invert = true),
            ),
            deadzone = StickCalibrationConfig(leftDeadzone = 0.10f, rightDeadzone = 0.25f),
        )
        val normalizer = InputNormalizer(profileLookup = { profile })
        normalizer.registerOrUpdateDevice(caps)

        // Send a batched MotionEvent with 3 historical samples + 1 current sample
        val batch = RawInputEvent.RawMotionEvent(
            deviceId = 5,
            deviceSignature = caps.deviceSignature,
            source = InputDevice.SOURCE_JOYSTICK,
            eventTimeMs = 130L,
            historySize = 3,
            samples = listOf(
                AxisSampleFrame.of(100L, MotionEvent.AXIS_X to 0.2f, MotionEvent.AXIS_Y to 0.5f, MotionEvent.AXIS_Z to 0.20f, MotionEvent.AXIS_RZ to 0f),
                AxisSampleFrame.of(110L, MotionEvent.AXIS_X to 0.5f, MotionEvent.AXIS_Y to 0.5f, MotionEvent.AXIS_Z to 0.20f, MotionEvent.AXIS_RZ to 0f),
                AxisSampleFrame.of(120L, MotionEvent.AXIS_X to 0.8f, MotionEvent.AXIS_Y to 0.5f, MotionEvent.AXIS_Z to 0.20f, MotionEvent.AXIS_RZ to 0f),
                AxisSampleFrame.of(130L, MotionEvent.AXIS_X to 1.0f, MotionEvent.AXIS_Y to 0.5f, MotionEvent.AXIS_Z to 0.20f, MotionEvent.AXIS_RZ to 0f),
            ),
        )
        val out = normalizer.process(batch)
        val leftStickEvents = out.events.filterIsInstance<NormalizedInputEvent.StickEvent>().filter { it.isLeft }
        assertEquals("All 4 chronological samples must be processed", 4, leftStickEvents.size)
        assertEquals(listOf(100L, 110L, 120L, 130L), leftStickEvents.map { it.eventTimeMs })
        // Left Y inversion verified
        assertEquals(-0.5f, out.state.rawLeftY, 0.001f)
        // Independent L/R deadzone verified: right stick at 0.20 is inside 0.25 deadzone -> 0, while left is active!
        assertEquals(0f, out.state.rightX, 0.001f)
        assertTrue(out.state.leftX > 0.7f)

        // Duplicate replay of exact last sample timestamp must be skipped
        val dupReplay = normalizer.process(
            RawInputEvent.RawMotionEvent(
                deviceId = 5,
                deviceSignature = caps.deviceSignature,
                source = InputDevice.SOURCE_JOYSTICK,
                eventTimeMs = 130L,
                samples = listOf(batch.samples.last()),
            ),
        )
        assertTrue("Duplicate historical sample must not be re-emitted", dupReplay.events.isEmpty())

        // Motion event carrying ONLY HAT axes must NOT overwrite left stick with fake 0!
        val hatOnly = normalizer.process(
            RawInputEvent.RawMotionEvent(
                deviceId = 5,
                deviceSignature = caps.deviceSignature,
                source = InputDevice.SOURCE_JOYSTICK,
                eventTimeMs = 150L,
                samples = listOf(AxisSampleFrame.of(150L, MotionEvent.AXIS_HAT_X to -0.7f, MotionEvent.AXIS_HAT_Y to 0.65f)),
            ),
        )
        assertEquals("Missing X axis must NOT zero out active left stick", 1.0f, hatOnly.state.rawLeftX, 0.001f)
        assertTrue("Intermediate HAT values must map diagonal (LEFT+DOWN)", hatOnly.state.dpadLeft && hatOnly.state.dpadDown)
    }

    @Test
    fun triggersSupportMinusOneToOneBrakeGasDedupHysteresisAndDigitalFallback() {
        val caps = DeviceCapabilities(
            deviceId = 8,
            name = "Xbox Series Controller",
            vendorId = 0x045E,
            productId = 0x0B13,
            descriptor = "desc-xbox-tr",
            sources = InputDevice.SOURCE_GAMEPAD or InputDevice.SOURCE_JOYSTICK,
            hasGamepadKeys = true,
            hasJoystickAxes = true,
            motionRanges = listOf(
                // Both LTRIGGER and BRAKE present (common on Android Xbox driver!) plus [-1, 1] RTRIGGER
                AxisRangeInfo(MotionEvent.AXIS_LTRIGGER, InputDevice.SOURCE_JOYSTICK, 0f, 1f),
                AxisRangeInfo(MotionEvent.AXIS_BRAKE, InputDevice.SOURCE_JOYSTICK, 0f, 1f),
                AxisRangeInfo(MotionEvent.AXIS_RTRIGGER, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            ),
        )
        val profile = DeviceProfile(
            deviceSignature = caps.deviceSignature,
            confirmedAsGamepad = true,
            trigger = TriggerCalibrationConfig(
                leftActivation = 0.55f,
                leftRelease = 0.45f,
                rightActivation = 0.55f,
                rightRelease = 0.45f,
            ),
        )
        val normalizer = InputNormalizer(profileLookup = { profile })
        normalizer.registerOrUpdateDevice(caps)

        // Multi-axis candidate deduplication: LTRIGGER=0.60 and BRAKE=0.60 together produce ONE TriggerEvent (active=true)
        val t1 = normalizer.process(
            RawInputEvent.RawMotionEvent(
                8, caps.deviceSignature, InputDevice.SOURCE_JOYSTICK, eventTimeMs = 100L,
                samples = listOf(AxisSampleFrame.of(100L, MotionEvent.AXIS_LTRIGGER to 0.60f, MotionEvent.AXIS_BRAKE to 0.60f, MotionEvent.AXIS_RTRIGGER to -1f)),
            ),
        )
        val leftTrEvents = t1.events.filterIsInstance<NormalizedInputEvent.TriggerEvent>().filter { it.isLeft }
        assertEquals("LTRIGGER + BRAKE must deduplicate to a single trigger event", 1, leftTrEvents.size)
        assertTrue(leftTrEvents.single().active)
        assertEquals(0f, t1.state.rightTrigger, 0.001f) // -1 in [-1, 1] normalizes to 0!

        // Hysteresis band: 0.48 stays active (> 0.45 releaseThreshold); 0.44 releases!
        val t2 = normalizer.process(
            RawInputEvent.RawMotionEvent(
                8, caps.deviceSignature, InputDevice.SOURCE_JOYSTICK, eventTimeMs = 110L,
                samples = listOf(AxisSampleFrame.of(110L, MotionEvent.AXIS_LTRIGGER to 0.48f, MotionEvent.AXIS_BRAKE to 0.48f)),
            ),
        )
        assertTrue(t2.state.leftTriggerActive)
        val t3 = normalizer.process(
            RawInputEvent.RawMotionEvent(
                8, caps.deviceSignature, InputDevice.SOURCE_JOYSTICK, eventTimeMs = 120L,
                samples = listOf(AxisSampleFrame.of(120L, MotionEvent.AXIS_LTRIGGER to 0.44f, MotionEvent.AXIS_BRAKE to 0.44f)),
            ),
        )
        assertFalse(t3.state.leftTriggerActive)

        // [-1, 1] RTRIGGER at +0.20 => (0.2 - (-1))/2 = 0.60 >= 0.55 => active!
        val t4 = normalizer.process(
            RawInputEvent.RawMotionEvent(
                8, caps.deviceSignature, InputDevice.SOURCE_JOYSTICK, eventTimeMs = 130L,
                samples = listOf(AxisSampleFrame.of(130L, MotionEvent.AXIS_RTRIGGER to 0.20f)),
            ),
        )
        assertEquals(0.60f, t4.state.rightTrigger, 0.01f)
        assertTrue(t4.state.rightTriggerActive)

        // Digital trigger fallback via KEYCODE_BUTTON_L2
        val digDown = normalizer.process(
            RawInputEvent.RawKeyEvent(8, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_L2, 0, KeyEvent.ACTION_DOWN, eventTimeMs = 140L),
        )
        assertTrue(digDown.state.leftTriggerActive)
        assertEquals(1.0f, digDown.state.leftTrigger, 0.01f)
    }

    @Test
    fun evdevLineParserArbitratesDpadKeyAndHatWithoutDoubleTriggerOrStick() {
        val desc = EvdevDeviceDescriptor(
            node = "/dev/input/event9",
            busHex = "0005",
            vendorId = 0x054C,
            productId = 0x0CE6,
            name = "DualSense",
            transport = ControllerTransport.BLUETOOTH,
            profile = ControllerDeviceRegistry.resolve(0x054C, 0x0CE6, "DualSense"),
            hasGamepadKeys = true,
            absRanges = mapOf("ABS_X" to EvdevAxisRange(0, 255)),
        )
        val emitted = mutableListOf<EvdevNormalizedEvent>()
        val parser = EvdevLineParser(desc, syncOnSynReport = false) { 100L }

        assertTrue(parser.parse("EV_KEY BTN_DPAD_UP DOWN") { emitted.add(it); true })
        assertTrue(parser.parse("EV_ABS ABS_HAT0Y ffffffff") { emitted.add(it); true }) // -1 = UP
        assertEquals("Simultaneous BTN_DPAD_UP + ABS_HAT0Y=-1 must emit ONE UP DOWN", 1, emitted.size)

        assertTrue(parser.parse("EV_ABS ABS_HAT0Y 00000000") { emitted.add(it); true })
        assertEquals("HAT center while BTN_DPAD_UP still held must not release early", 1, emitted.size)

        assertTrue(parser.parse("EV_KEY BTN_DPAD_UP UP") { emitted.add(it); true })
        assertEquals(2, emitted.size)
        val rel = emitted.last() as EvdevNormalizedEvent.ButtonChange
        assertEquals(GamepadButton.DPAD_UP, rel.button)
        assertFalse(rel.down)
    }

    @Test
    fun endToEndPetitPlanetGameplayRegressionThroughUnifiedPipelineAndBridge() {
        val caps = DeviceCapabilities(
            deviceId = 30,
            name = "Xbox Wireless Controller",
            vendorId = 0x045E,
            productId = 0x0B13,
            descriptor = "desc-planet-e2e",
            sources = InputDevice.SOURCE_GAMEPAD or InputDevice.SOURCE_JOYSTICK,
            hasGamepadKeys = true,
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
        val normalizer = InputNormalizer()
        normalizer.registerOrUpdateDevice(caps)

        var now = 1000L
        var foreground = true
        val frames = mutableListOf<Frame>()
        val cfg = GameRuntimeConfig.fromProfile(GameProfile.planet(), io.petitpad.poc.backend.GamepadTargetSpec())
        val runtime = GameMappingRuntime(
            config = cfg,
            initialRect = ContentRect(0f, 0f, 2400f, 1080f, 1),
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frames.add(it); true },
            supportsKeyEmission = false,
            isForegroundGameActive = { foreground },
        )

        fun feed(raw: RawInputEvent) {
            val out = normalizer.process(raw)
            GameRuntimeInputBridge.dispatchAll(out.events, runtime)
        }

        // 1) LT takes over the right stick in the same report, replacing the camera contact.
        feed(
            RawInputEvent.RawMotionEvent(
                30, caps.deviceSignature, InputDevice.SOURCE_JOYSTICK, eventTimeMs = now,
                samples = listOf(
                    AxisSampleFrame.of(
                        now,
                        MotionEvent.AXIS_X to 0.85f,
                        MotionEvent.AXIS_Y to -0.30f,
                        MotionEvent.AXIS_Z to 0.75f,
                        MotionEvent.AXIS_RZ to 0.10f,
                        MotionEvent.AXIS_GAS to 0.90f,
                        MotionEvent.AXIS_BRAKE to 0.90f,
                    ),
                ),
            ),
        )
        now += 16L
        runtime.tick(now)
        assertEquals("Left stick + RT + LT wheel, no leftover camera", 3, runtime.activeTouchCount)
        val wheel = frames.last().contacts.first { it.position.x in 1800f..2050f && it.position.y in 680f..760f }
        assertTrue("Already-held right axis should aim the wheel", wheel.position.x > 0.755f * 2400f + 40f)
        feed(RawInputEvent.RawKeyEvent(30, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_A, 0,
            KeyEvent.ACTION_DOWN, eventTimeMs = now))
        assertEquals("Left stick + A + RT + LT = 4 concurrent touches", 4, runtime.activeTouchCount)
        feed(RawInputEvent.RawKeyEvent(30, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_A, 0,
            KeyEvent.ACTION_UP, eventTimeMs = now + 1L))
        assertEquals(3, runtime.activeTouchCount)

        // 2) LB + D-pad UP chord (starbay) without firing sprint/map
        now += 20L
        feed(RawInputEvent.RawKeyEvent(30, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_L1, 0, KeyEvent.ACTION_DOWN, eventTimeMs = now))
        now += 10L
        feed(
            RawInputEvent.RawMotionEvent(
                30, caps.deviceSignature, InputDevice.SOURCE_JOYSTICK, eventTimeMs = now,
                samples = listOf(AxisSampleFrame.of(now, MotionEvent.AXIS_HAT_Y to -1f)),
            ),
        )
        now += 20L
        feed(RawInputEvent.RawKeyEvent(30, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_L1, 0, KeyEvent.ACTION_UP, eventTimeMs = now))
        feed(
            RawInputEvent.RawMotionEvent(
                30, caps.deviceSignature, InputDevice.SOURCE_JOYSTICK, eventTimeMs = now + 5L,
                samples = listOf(AxisSampleFrame.of(now + 5L, MotionEvent.AXIS_HAT_Y to 0f)),
            ),
        )

        // 3) R3 enters Menu Virtual Cursor mode -> releases gameplay touches cleanly, A taps, B exits
        now += 30L
        feed(RawInputEvent.RawKeyEvent(30, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_THUMBR, 0, KeyEvent.ACTION_DOWN, eventTimeMs = now))
        assertTrue(runtime.isMenuMode)
        assertEquals(0, runtime.activeTouchCount)
        feed(RawInputEvent.RawKeyEvent(30, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_THUMBR, 0, KeyEvent.ACTION_UP, eventTimeMs = now + 10L))

        // Confirm tap (A/SOUTH) & cancel exit (B/EAST)
        feed(RawInputEvent.RawKeyEvent(30, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_A, 0, KeyEvent.ACTION_DOWN, eventTimeMs = now + 20L))
        feed(RawInputEvent.RawKeyEvent(30, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_A, 0, KeyEvent.ACTION_UP, eventTimeMs = now + 30L))
        feed(RawInputEvent.RawKeyEvent(30, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_B, 0, KeyEvent.ACTION_DOWN, eventTimeMs = now + 40L))
        feed(RawInputEvent.RawKeyEvent(30, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_B, 0, KeyEvent.ACTION_UP, eventTimeMs = now + 50L))
        assertFalse(runtime.isMenuMode)

        // 4) Window resize releases old contacts cleanly & updates coordinate mapper
        feed(
            RawInputEvent.RawMotionEvent(
                30, caps.deviceSignature, InputDevice.SOURCE_JOYSTICK, eventTimeMs = now + 60L,
                samples = listOf(AxisSampleFrame.of(now + 60L, MotionEvent.AXIS_X to 0.9f, MotionEvent.AXIS_Y to 0f)),
            ),
        )
        assertEquals(1, runtime.activeTouchCount)
        assertTrue(runtime.updateContentRect(ContentRect(0f, 0f, 2560f, 1600f, 1)))
        assertEquals(0, runtime.activeTouchCount)

        // 5) Backgrounding blocks new touches; returning to foreground & disconnect cleans up completely
        foreground = false
        val framesBeforeBg = frames.size
        feed(
            RawInputEvent.RawMotionEvent(
                30, caps.deviceSignature, InputDevice.SOURCE_JOYSTICK, eventTimeMs = now + 80L,
                samples = listOf(AxisSampleFrame.of(now + 80L, MotionEvent.AXIS_X to -0.9f, MotionEvent.AXIS_Y to 0f)),
            ),
        )
        assertEquals("Backgrounded game must block new touches", framesBeforeBg, frames.size)

        foreground = true
        feed(RawInputEvent.RawDeviceDisconnected(30, caps.deviceSignature, "disconnected", now + 100L))
        assertEquals(0, runtime.activeTouchCount)
        assertEquals(0, runtime.activeKeyCount)
    }

    @Test
    fun deviceProfilePersistenceIgnoresUnknownFieldsHandlesCorruptionIsolatesDevicesAndRestoresOnReconnect() {
        val dir = createTempDirectory("petitpad-dev-profiles").toFile()
        try {
            val store = DeviceProfileFileStore(dir)
            val sigA = DeviceCapabilities.computeSignature("bt-mac-AA", 0x054C, 0x0CE6, "DualSense")
            val sigB = DeviceCapabilities.computeSignature("bt-mac-BB", 0x045E, 0x0B13, "Xbox")

            val profA = DeviceProfile(
                deviceSignature = sigA,
                displayName = "DualSense",
                confirmedAsGamepad = true,
                enableLearnedButtons = true,
                buttons = mapOf(StandardButton.SOUTH to ButtonBinding(keyCode = 96, scanCode = 304)),
                axes = AxisMappingConfig(leftY = AxisBinding(MotionEvent.AXIS_Y, invert = true)),
                deadzone = StickCalibrationConfig(leftDeadzone = 0.14f, rightDeadzone = 0.18f),
                trigger = TriggerCalibrationConfig(0.55f, 0.45f, 0.55f, 0.45f),
            )
            store.save(profA)
            assertEquals(profA, store.load(sigA))
            assertNull("Device B must remain isolated from Device A", store.load(sigB))

            // Unknown JSON fields safely ignored
            val futureJson = """
                {
                  "profileVersion": 1,
                  "deviceSignature": "$sigB",
                  "displayName": "Future Pad",
                  "confirmedAsGamepad": true,
                  "unknownFutureObject": { "foo": 123 },
                  "deadzone": { "left": 0.16, "right": 0.20, "futureFlag": true }
                }
            """.trimIndent()
            val decodedFuture = DeviceProfileCodec.decodeOrNull(futureJson)
            assertNotNull(decodedFuture)
            assertEquals(0.16f, decodedFuture!!.deadzone.leftDeadzone, 0.001f)

            // Corrupted JSON falls back cleanly to null without crashing
            val corruptFile = File(dir, "${DeviceProfileFileStore.sha256Hex("corrupt-sig")}.json")
            corruptFile.writeText("{ broken json !!!")
            assertNull(store.load("corrupt-sig"))

            // Reconnect with BRAND-NEW Android deviceId restores exact same DeviceProfile by stable signature!
            val normalizer = InputNormalizer(profileLookup = { store.load(it) })
            val reconnectedCaps = DeviceCapabilities(
                deviceId = 999,
                name = "DualSense",
                vendorId = 0x054C,
                productId = 0x0CE6,
                descriptor = "bt-mac-AA",
                sources = InputDevice.SOURCE_GAMEPAD or InputDevice.SOURCE_JOYSTICK,
                hasGamepadKeys = true,
                hasJoystickAxes = true,
                motionRanges = listOf(AxisRangeInfo(MotionEvent.AXIS_Y, InputDevice.SOURCE_JOYSTICK, -1f, 1f)),
            )
            normalizer.registerOrUpdateDevice(reconnectedCaps)
            assertTrue(normalizer.resolvedAxesFor(999)?.leftY?.invert == true)

            // Reset single device clears ONLY that device
            assertTrue(store.reset(sigA))
            assertNull(store.load(sigA))
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun inputDiagnosticsClearlyDistinguishesAllFivePipelineStages() {
        var now = 100L
        val diagnostics = InputDiagnostics(publishThrottleMs = 0L, clockMs = { now })
        val normalizer = InputNormalizer()

        val kbPad = DeviceCapabilities(
            deviceId = 50,
            name = "Mocute Pad",
            sources = InputDevice.SOURCE_KEYBOARD,
            keyboardType = InputDevice.KEYBOARD_TYPE_NON_ALPHABETIC,
            hasDpadKeys = true,
        )
        val stdPad = DeviceCapabilities(
            deviceId = 51,
            name = "Xbox Controller",
            vendorId = 0x045E,
            productId = 0x0B13,
            sources = InputDevice.SOURCE_GAMEPAD,
            hasGamepadKeys = true,
        )
        val clsKb = normalizer.registerOrUpdateDevice(kbPad)
        val clsStd = normalizer.registerOrUpdateDevice(stdPad)
        diagnostics.syncDevices(
            listOf(Triple(kbPad, clsKb, null), Triple(stdPad, clsStd, null)),
            resolvedAxesProvider = { normalizer.resolvedAxesFor(it) },
        )

        // Stage 1: Unconfirmed suspected keyboard gamepad -> DEVICE_NOT_RECOGNIZED
        assertEquals(PipelineStageStatus.DEVICE_NOT_RECOGNIZED, diagnostics.reportFor(50)?.stageStatus)

        // Stage 2: Confirmed gamepad with zero events so far -> EVENT_NOT_RECEIVED
        assertEquals(PipelineStageStatus.EVENT_NOT_RECEIVED, diagnostics.reportFor(51)?.stageStatus)

        // Stage 3: Unknown keycode received -> NORMALIZATION_FAILED
        val rawUnknown = RawInputEvent.RawKeyEvent(51, stdPad.deviceSignature, 299, 444, KeyEvent.ACTION_DOWN, eventTimeMs = 110L)
        diagnostics.recordKey(rawUnknown, normalizer.process(rawUnknown), touchBackendReady = true, inDiagnosticReadOnly = false, mappingActive = true)
        assertEquals(PipelineStageStatus.NORMALIZATION_FAILED, diagnostics.reportFor(51)?.stageStatus)

        // Stage 4: Valid key normalized, but mapping inactive -> ACTION_NOT_TRIGGERED
        val rawValid = RawInputEvent.RawKeyEvent(51, stdPad.deviceSignature, KeyEvent.KEYCODE_BUTTON_A, 304, KeyEvent.ACTION_DOWN, eventTimeMs = 120L)
        diagnostics.recordKey(rawValid, normalizer.process(rawValid), touchBackendReady = true, inDiagnosticReadOnly = false, mappingActive = false)
        assertEquals(PipelineStageStatus.ACTION_NOT_TRIGGERED, diagnostics.reportFor(51)?.stageStatus)

        // Stage 5: Read-only diagnostic mode (or touch backend not ready) -> TOUCH_NOT_EXECUTED
        val rawValidUp = RawInputEvent.RawKeyEvent(51, stdPad.deviceSignature, KeyEvent.KEYCODE_BUTTON_A, 304, KeyEvent.ACTION_UP, eventTimeMs = 130L)
        diagnostics.recordKey(rawValidUp, normalizer.process(rawValidUp), touchBackendReady = false, inDiagnosticReadOnly = true, mappingActive = false)
        assertEquals(PipelineStageStatus.TOUCH_NOT_EXECUTED, diagnostics.reportFor(51)?.stageStatus)
    }
}
