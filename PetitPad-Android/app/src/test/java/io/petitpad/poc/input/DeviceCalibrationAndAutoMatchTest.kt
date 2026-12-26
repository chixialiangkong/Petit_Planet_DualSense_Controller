package io.petitpad.poc.input

import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import io.petitpad.poc.backend.GamepadTargetSpec
import io.petitpad.poc.controller.ButtonLayoutFamily
import io.petitpad.poc.input.bridge.GameRuntimeInputBridge
import io.petitpad.poc.input.model.AxisRangeInfo
import io.petitpad.poc.input.model.AxisSampleFrame
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.InputDisposition
import io.petitpad.poc.input.model.NormalizedInputEvent
import io.petitpad.poc.input.model.RawInputEvent
import io.petitpad.poc.input.model.StandardButton
import io.petitpad.poc.input.normalize.AxisNormalizerEngine
import io.petitpad.poc.input.normalize.InputNormalizer
import io.petitpad.poc.input.profile.AutoMatchConfidence
import io.petitpad.poc.input.profile.AxisBinding
import io.petitpad.poc.input.profile.AxisMappingConfig
import io.petitpad.poc.input.profile.ButtonBinding
import io.petitpad.poc.input.profile.DeviceAutoProfileMatcher
import io.petitpad.poc.input.profile.DeviceProfile
import io.petitpad.poc.input.profile.DeviceProfileCodec
import io.petitpad.poc.input.profile.DeviceProfileFileStore
import io.petitpad.poc.input.profile.DeviceProfileSource
import io.petitpad.poc.input.profile.SensitivityPreset
import io.petitpad.poc.input.profile.StickCalibrationConfig
import io.petitpad.poc.input.profile.StickCenterCalibrationResult
import io.petitpad.poc.input.profile.StickCenterCalibrator
import io.petitpad.poc.input.profile.TriggerCalibrationConfig
import io.petitpad.poc.input.profile.TriggerTravelCalibrationResult
import io.petitpad.poc.input.profile.TriggerTravelCalibrator
import io.petitpad.poc.mapping.GameRuntimeConfig
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.MappingTuning
import java.io.File
import java.nio.file.Files
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * End-to-end verification of the Device Compatibility & Auto-Calibration System:
 * 1. Auto brand & model recognition across mainstream/third-party controllers + keyboard safety.
 * 2. Automatic device profile matching (axes, layout, Hall-effect vs standard defaults, user precedence).
 * 3. Stick center calibration (asymmetric zeroing without losing [-1, 1] reach, hold rejection, uncalibrated telemetry).
 * 4. Deadzone, sensitivity, response curve, and Y-axis invert calibration (without double-inversion).
 * 5. Trigger travel calibration (hair-trigger lock / worn trigger remapping + digital-only Switch Pro handling).
 * 6. Custom button remapping & keyboard-mode button learning with system key protection.
 * 7. Independent per-device profile persistence, reconnect recovery, isolated reset, and v1/v2 compatibility.
 */
class DeviceCalibrationAndAutoMatchTest {

    private fun standardRanges(
        includeBrakeGas: Boolean = false,
        includeAnalogTriggers: Boolean = true,
    ): List<AxisRangeInfo> = buildList {
        add(AxisRangeInfo(MotionEvent.AXIS_X, InputDevice.SOURCE_JOYSTICK, -1f, 1f))
        add(AxisRangeInfo(MotionEvent.AXIS_Y, InputDevice.SOURCE_JOYSTICK, -1f, 1f))
        add(AxisRangeInfo(MotionEvent.AXIS_Z, InputDevice.SOURCE_JOYSTICK, -1f, 1f))
        add(AxisRangeInfo(MotionEvent.AXIS_RZ, InputDevice.SOURCE_JOYSTICK, -1f, 1f))
        if (includeAnalogTriggers) {
            if (includeBrakeGas) {
                add(AxisRangeInfo(MotionEvent.AXIS_BRAKE, InputDevice.SOURCE_JOYSTICK, 0f, 1f))
                add(AxisRangeInfo(MotionEvent.AXIS_GAS, InputDevice.SOURCE_JOYSTICK, 0f, 1f))
            } else {
                add(AxisRangeInfo(MotionEvent.AXIS_LTRIGGER, InputDevice.SOURCE_JOYSTICK, 0f, 1f))
                add(AxisRangeInfo(MotionEvent.AXIS_RTRIGGER, InputDevice.SOURCE_JOYSTICK, 0f, 1f))
            }
        }
        add(AxisRangeInfo(MotionEvent.AXIS_HAT_X, InputDevice.SOURCE_JOYSTICK, -1f, 1f))
        add(AxisRangeInfo(MotionEvent.AXIS_HAT_Y, InputDevice.SOURCE_JOYSTICK, -1f, 1f))
    }

    private fun gamepadCaps(
        deviceId: Int,
        name: String,
        vid: Int,
        pid: Int,
        descriptor: String,
        includeBrakeGas: Boolean = false,
        includeAnalogTriggers: Boolean = true,
    ): DeviceCapabilities = DeviceCapabilities(
        deviceId = deviceId,
        name = name,
        vendorId = vid,
        productId = pid,
        descriptor = descriptor,
        sources = InputDevice.SOURCE_GAMEPAD or InputDevice.SOURCE_JOYSTICK or InputDevice.SOURCE_DPAD,
        hasGamepadKeys = true,
        hasDpadKeys = true,
        hasJoystickAxes = true,
        hasHatAxes = true,
        motionRanges = standardRanges(includeBrakeGas, includeAnalogTriggers),
    )

    @Test
    fun autoIdentifiesMajorControllerBrandsAndModelsSafely() {
        val ds = DeviceAutoProfileMatcher.match(
            gamepadCaps(1, "Wireless Controller", 0x054C, 0x0CE6, "desc_ds5"),
        )
        assertEquals("Sony", ds.controllerProfile.brand)
        assertEquals("PS5 DualSense", ds.controllerProfile.modelName)
        assertEquals(AutoMatchConfidence.EXACT_MODEL, ds.confidence)
        assertTrue(ds.profile.confirmedAsGamepad)

        val xbox = DeviceAutoProfileMatcher.match(
            gamepadCaps(2, "Xbox Wireless Controller", 0x045E, 0x0B13, "desc_xbox", includeBrakeGas = true),
        )
        assertEquals("Microsoft", xbox.controllerProfile.brand)
        assertEquals(AutoMatchConfidence.EXACT_MODEL, xbox.confidence)
        assertEquals(MotionEvent.AXIS_BRAKE, xbox.profile.axes.leftTrigger?.axis)
        assertEquals(MotionEvent.AXIS_GAS, xbox.profile.axes.rightTrigger?.axis)

        val switchPro = DeviceAutoProfileMatcher.match(
            gamepadCaps(3, "Pro Controller", 0x057E, 0x2009, "desc_swpro", includeAnalogTriggers = false),
        )
        assertEquals("Nintendo", switchPro.controllerProfile.brand)
        assertEquals(ButtonLayoutFamily.NINTENDO, switchPro.controllerProfile.layout)
        assertEquals(true, switchPro.profile.swapNintendoFace)
        assertTrue(switchPro.controllerProfile.digitalTriggersOnly)
        assertNull(switchPro.profile.axes.leftTrigger)
        assertEquals(AutoMatchConfidence.EXACT_MODEL, switchPro.confidence)

        val razer = DeviceAutoProfileMatcher.match(
            gamepadCaps(4, "Razer Kishi Ultra", 0x1532, 0x070B, "desc_razer"),
        )
        assertEquals("Razer", razer.controllerProfile.brand)
        assertEquals(AutoMatchConfidence.EXACT_MODEL, razer.confidence)

        val backbone = DeviceAutoProfileMatcher.match(
            gamepadCaps(5, "Backbone One PlayStation", 0x358A, 0x0101, "desc_bb"),
        )
        assertEquals("Backbone", backbone.controllerProfile.brand)
        assertEquals(ButtonLayoutFamily.PLAYSTATION, backbone.controllerProfile.layout)

        val gulikit = DeviceAutoProfileMatcher.match(
            gamepadCaps(6, "GuliKit KK3 Max", 0x045E, 0x028E, "desc_kk3"),
        )
        assertEquals("GuliKit", gulikit.controllerProfile.brand)
        assertEquals(0.08f, gulikit.profile.deadzone.leftDeadzone, 1e-4f)
        assertEquals(0.10f, gulikit.profile.deadzone.rightDeadzone, 1e-4f)

        val bigbig = DeviceAutoProfileMatcher.match(
            gamepadCaps(7, "BIGBIG WON Rainbow 2 Pro", 0x1234, 0x5678, "desc_bbw"),
        )
        assertEquals("BIGBIG WON", bigbig.controllerProfile.brand)

        val mobapad = DeviceAutoProfileMatcher.match(
            gamepadCaps(8, "Mobapad M6 HD", 0x2F24, 0x0010, "desc_moba"),
        )
        assertEquals("Mobapad", mobapad.controllerProfile.brand)

        val genericHid = DeviceAutoProfileMatcher.match(
            gamepadCaps(9, "Generic USB Gamepad", 0x9999, 0x0001, "desc_hid"),
        )
        assertEquals(AutoMatchConfidence.STANDARD_HID_AUTO, genericHid.confidence)
        assertEquals(0.12f, genericHid.profile.deadzone.leftDeadzone, 1e-4f)

        // Suspected keyboard gamepad must NEVER be auto-confirmed
        val suspectedKbPad = DeviceAutoProfileMatcher.match(
            DeviceCapabilities(
                deviceId = 10,
                name = "MOCUTE-050 Gamepad",
                vendorId = 0x1949,
                productId = 0x0402,
                descriptor = "desc_mocute_kb",
                sources = InputDevice.SOURCE_KEYBOARD,
                keyboardType = InputDevice.KEYBOARD_TYPE_ALPHABETIC,
                hasAlphaNumericKeys = true,
            ),
        )
        assertEquals(AutoMatchConfidence.NEEDS_USER_LEARNING, suspectedKbPad.confidence)
        assertFalse(suspectedKbPad.profile.confirmedAsGamepad)

        // Plain keyboard must NEVER be matched as a gamepad
        val plainKeyboard = DeviceAutoProfileMatcher.match(
            DeviceCapabilities(
                deviceId = 11,
                name = "Logitech MX Keys Keyboard",
                vendorId = 0x046D,
                productId = 0xB35B,
                descriptor = "desc_mx_keys",
                sources = InputDevice.SOURCE_KEYBOARD,
                keyboardType = InputDevice.KEYBOARD_TYPE_ALPHABETIC,
                hasAlphaNumericKeys = true,
            ),
        )
        assertEquals(AutoMatchConfidence.NOT_APPLICABLE, plainKeyboard.confidence)
        assertFalse(plainKeyboard.profile.confirmedAsGamepad)
    }

    @Test
    fun stickCenterCalibrationRemapsDriftToZeroPreservesFullReachAndRejectsUserHold() {
        // 1. Reject when user is holding stick off-center
        val badCalib = StickCenterCalibrator()
        badCalib.recordSample(0.55f, 0.0f, 0.0f, 0.0f)
        badCalib.recordSample(0.52f, 0.0f, 0.0f, 0.0f)
        val rejected = badCalib.finish()
        assertTrue(rejected is StickCenterCalibrationResult.Rejected)

        // 2. Successful center + resting jitter calibration
        val calib = StickCenterCalibrator()
        val samples = listOf(
            floatArrayOf(0.08f, -0.06f, -0.05f, 0.07f),
            floatArrayOf(0.10f, -0.08f, -0.07f, 0.09f),
            floatArrayOf(0.09f, -0.07f, -0.06f, 0.08f),
        )
        samples.forEach { s -> calib.recordSample(s[0], s[1], s[2], s[3]) }
        val res = calib.finish() as StickCenterCalibrationResult.Success
        assertEquals(0.09f, res.leftCenterX, 1e-3f)
        assertEquals(-0.07f, res.leftCenterY, 1e-3f)
        assertEquals(-0.06f, res.rightCenterX, 1e-3f)
        assertEquals(0.08f, res.rightCenterY, 1e-3f)
        assertTrue(res.recommendedLeftDeadzone in 0.06f..0.15f)
        assertTrue(res.recommendedRightDeadzone in 0.08f..0.18f)

        // 3. Verify asymmetric range normalization keeps full [-1, +1] reach
        assertEquals(0f, AxisNormalizerEngine.normalizeBidirectional(0.09f, -1f, 1f, centerOffset = 0.09f), 1e-4f)
        assertEquals(1f, AxisNormalizerEngine.normalizeBidirectional(1.0f, -1f, 1f, centerOffset = 0.09f), 1e-4f)
        assertEquals(-1f, AxisNormalizerEngine.normalizeBidirectional(-1.0f, -1f, 1f, centerOffset = 0.09f), 1e-4f)

        // 4. End-to-end inside InputNormalizer
        val caps = gamepadCaps(20, "Wireless Controller", 0x054C, 0x0CE6, "desc_drift_ds5")
        val auto = DeviceAutoProfileMatcher.match(caps).profile
        val calibrated = StickCenterCalibrator.applyToProfile(auto, res, applyRecommendedDeadzone = true, nowMs = 5000L)
        val normalizer = InputNormalizer(profileLookup = { if (it == caps.deviceSignature) calibrated else null })
        normalizer.registerOrUpdateDevice(caps)

        // Resting noisy hardware sample (0.09, -0.07) / (-0.06, 0.08) -> exact 0.0 normalized!
        val restOutcome = normalizer.process(
            RawInputEvent.RawMotionEvent(
                deviceId = 20,
                deviceSignature = caps.deviceSignature,
                source = InputDevice.SOURCE_JOYSTICK,
                actionMasked = MotionEvent.ACTION_MOVE,
                eventTimeMs = 100L,
                samples = listOf(
                    AxisSampleFrame.of(
                        100L,
                        MotionEvent.AXIS_X to 0.09f,
                        MotionEvent.AXIS_Y to -0.07f,
                        MotionEvent.AXIS_Z to -0.06f,
                        MotionEvent.AXIS_RZ to 0.08f,
                    ),
                ),
            ),
        )
        assertEquals(0f, restOutcome.state.rawLeftX, 1e-3f)
        assertEquals(0f, restOutcome.state.rawLeftY, 1e-3f)
        assertEquals(0f, restOutcome.state.rawRightX, 1e-3f)
        assertEquals(0f, restOutcome.state.rawRightY, 1e-3f)

        // Uncalibrated telemetry MUST still reflect true hardware rest values so re-calibration works cleanly!
        val uncalib = normalizer.uncalibratedTelemetryFor(20)
        assertNotNull(uncalib)
        assertEquals(0.09f, uncalib!!.leftX, 1e-3f)
        assertEquals(-0.07f, uncalib.leftY, 1e-3f)
        assertEquals(-0.06f, uncalib.rightX, 1e-3f)
        assertEquals(0.08f, uncalib.rightY, 1e-3f)

        // Full negative & positive throw still reaches exact -1.0 / +1.0
        val fullLeft = normalizer.process(
            RawInputEvent.RawMotionEvent(
                deviceId = 20,
                deviceSignature = caps.deviceSignature,
                source = InputDevice.SOURCE_JOYSTICK,
                actionMasked = MotionEvent.ACTION_MOVE,
                eventTimeMs = 120L,
                samples = listOf(AxisSampleFrame.of(120L, MotionEvent.AXIS_X to -1f, MotionEvent.AXIS_Y to 1f)),
            ),
        )
        assertEquals(-1f, fullLeft.state.rawLeftX, 1e-4f)
        assertEquals(1f, fullLeft.state.rawLeftY, 1e-4f)
    }

    @Test
    fun deadzoneSensitivityCurveAndInvertPropagateWithoutDoubleInversion() {
        val baseCfg = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec())

        // 1. Auto-matched Hall-effect controller upgrades default 12%/15% deadzone to 8%/10%
        val vaderCaps = gamepadCaps(30, "Flydigi Vader 4 Pro", 0x2E24, 0x0001, "desc_vader4")
        val vaderAuto = DeviceAutoProfileMatcher.match(vaderCaps).profile
        val autoApplied = GameRuntimeInputBridge.applyDeviceCalibration(baseCfg, vaderAuto, normalizerAppliesAxisInvert = true)
        assertEquals(0.08f, autoApplied.tuning.leftDeadZone, 1e-4f)
        assertEquals(0.10f, autoApplied.tuning.rightDeadZone, 1e-4f)

        // 2. Auto-matched profile NEVER clobbers an explicit non-default GameProfile deadzone
        val customGameCfg = baseCfg.copy(tuning = baseCfg.tuning.copy(leftDeadZone = 0.24f, rightDeadZone = 0.26f))
        val preserved = GameRuntimeInputBridge.applyDeviceCalibration(customGameCfg, vaderAuto, normalizerAppliesAxisInvert = true)
        assertEquals(0.24f, preserved.tuning.leftDeadZone, 1e-4f)
        assertEquals(0.26f, preserved.tuning.rightDeadZone, 1e-4f)

        // 3. User-calibrated profile applies preset sensitivity/curve/deadzone/triggers cleanly
        val userProfile = vaderAuto.copy(
            source = DeviceProfileSource.USER_CALIBRATED,
            axes = vaderAuto.axes.copy(rightY = AxisBinding(MotionEvent.AXIS_RZ, invert = true)),
            deadzone = StickCalibrationConfig(
                leftDeadzone = 0.07f,
                rightDeadzone = 0.09f,
                leftSensitivity = SensitivityPreset.FAST.leftSensitivity,
                rightSensitivity = SensitivityPreset.FAST.rightSensitivity,
                leftCurve = SensitivityPreset.FAST.leftCurve,
                rightCurve = SensitivityPreset.FAST.rightCurve,
            ),
            trigger = TriggerCalibrationConfig(
                leftActivation = 0.25f,
                leftRelease = 0.12f,
                rightActivation = 0.25f,
                rightRelease = 0.12f,
            ),
        )

        // Accessibility/Normalizer path: invertRightY is already done in AxisNormalizerEngine -> NOT duplicated!
        val a11yCfg = GameRuntimeInputBridge.applyDeviceCalibration(baseCfg, userProfile, normalizerAppliesAxisInvert = true)
        assertEquals(0.07f, a11yCfg.tuning.leftDeadZone, 1e-4f)
        assertEquals(0.09f, a11yCfg.tuning.rightDeadZone, 1e-4f)
        assertEquals(SensitivityPreset.FAST.leftSensitivity, a11yCfg.leftSensitivity, 1e-4f)
        assertEquals(baseCfg.tuning.rightSensX * SensitivityPreset.FAST.rightSensitivity, a11yCfg.tuning.rightSensX, 1e-4f)
        assertEquals(SensitivityPreset.FAST.rightCurve, a11yCfg.tuning.responseCurve, 1e-4f)
        assertEquals(0.25f, a11yCfg.tuning.triggerPressThreshold, 1e-4f)
        assertEquals(0.12f, a11yCfg.tuning.triggerReleaseThreshold, 1e-4f)
        assertFalse("Must NOT double-invert when InputNormalizer already inverts rightY", a11yCfg.tuning.invertRightY)

        // Evdev/ADB path (normalizerAppliesAxisInvert = false): propagates invertRightY cleanly
        val evdevCfg = GameRuntimeInputBridge.applyDeviceCalibration(baseCfg, userProfile, normalizerAppliesAxisInvert = false)
        assertTrue(evdevCfg.tuning.invertRightY)
    }

    @Test
    fun triggerTravelCalibrationRemapsHairTriggerLocksAndHandlesDigitalSwitchPro() {
        // 1. Hair-trigger lock: rests at 0.06, physical stop at 0.52
        val calib = TriggerTravelCalibrator()
        calib.recordRest(0.06f, 0.06f)
        calib.recordPullSample(0.30f, 0.28f)
        calib.recordPullSample(0.52f, 0.52f)
        val res = calib.finish() as TriggerTravelCalibrationResult.Success
        assertTrue(res.leftCalibrated && res.rightCalibrated)
        assertEquals(0.08f, res.leftMinTravel, 1e-3f)
        assertEquals(0.50f, res.leftMaxTravel, 1e-3f)

        val caps = gamepadCaps(40, "Xbox Elite Series 2", 0x045E, 0x0B05, "desc_elite2", includeBrakeGas = true)
        val auto = DeviceAutoProfileMatcher.match(caps).profile
        val calibrated = TriggerTravelCalibrator.applyToProfile(auto, res, nowMs = 9000L)
        val normalizer = InputNormalizer(profileLookup = { if (it == caps.deviceSignature) calibrated else null })
        normalizer.registerOrUpdateDevice(caps)

        // Resting bottom noise (0.06) maps cleanly to 0.0 and stays inactive
        val restOut = normalizer.process(
            RawInputEvent.RawMotionEvent(
                deviceId = 40,
                deviceSignature = caps.deviceSignature,
                source = InputDevice.SOURCE_JOYSTICK,
                actionMasked = MotionEvent.ACTION_MOVE,
                eventTimeMs = 100L,
                samples = listOf(AxisSampleFrame.of(100L, MotionEvent.AXIS_GAS to 0.06f)),
            ),
        )
        assertEquals(0f, restOut.state.rightTrigger, 1e-3f)
        assertFalse(restOut.state.rightTriggerActive)

        // Pulling to the physical hair-trigger lock (0.52) remaps to exact 1.00 and triggers active!
        val lockOut = normalizer.process(
            RawInputEvent.RawMotionEvent(
                deviceId = 40,
                deviceSignature = caps.deviceSignature,
                source = InputDevice.SOURCE_JOYSTICK,
                actionMasked = MotionEvent.ACTION_MOVE,
                eventTimeMs = 120L,
                samples = listOf(AxisSampleFrame.of(120L, MotionEvent.AXIS_GAS to 0.52f)),
            ),
        )
        assertEquals(1f, lockOut.state.rightTrigger, 1e-3f)
        assertTrue(lockOut.state.rightTriggerActive)
        // Raw uncalibrated telemetry still reflects physical 0.52
        assertEquals(0.52f, normalizer.uncalibratedTelemetryFor(40)!!.rightTrigger, 1e-3f)

        // 2. Insufficient pull is rejected
        val tinyCalib = TriggerTravelCalibrator()
        tinyCalib.recordRest(0.05f, 0.05f)
        tinyCalib.recordPullSample(0.12f, 0.10f)
        assertTrue(tinyCalib.finish() is TriggerTravelCalibrationResult.Rejected)

        // 3. Digital-only Switch Pro triggers succeed with honest notice
        val digitalCalib = TriggerTravelCalibrator()
        digitalCalib.recordRest(0f, 0f)
        digitalCalib.recordPullSample(0f, 0f, leftDigital = true, rightDigital = true)
        val digitalRes = digitalCalib.finish() as TriggerTravelCalibrationResult.Success
        assertFalse(digitalRes.leftCalibrated)
        assertTrue(digitalRes.digitalOnlyNotice.isNotEmpty())
    }

    @Test
    fun customButtonRemappingAndKeyboardModeLearningProtectSystemKeys() {
        // 1. Standard controller custom remap (swap SOUTH <-> EAST + extra paddle keycode -> L3)
        val caps = gamepadCaps(50, "Wireless Controller", 0x054C, 0x0CE6, "desc_remap_ds5")
        val auto = DeviceAutoProfileMatcher.match(caps).profile
        val customMapped = auto.copy(
            enableLearnedButtons = true,
            source = DeviceProfileSource.USER_CALIBRATED,
            buttons = mapOf(
                StandardButton.SOUTH to ButtonBinding(keyCode = KeyEvent.KEYCODE_BUTTON_B),
                StandardButton.EAST to ButtonBinding(keyCode = KeyEvent.KEYCODE_BUTTON_A),
                StandardButton.L3 to ButtonBinding(keyCode = KeyEvent.KEYCODE_BUTTON_1, scanCode = 304),
            ),
        )
        val norm = InputNormalizer(profileLookup = { if (it == caps.deviceSignature) customMapped else null })
        norm.registerOrUpdateDevice(caps)

        val btnB = norm.process(
            RawInputEvent.RawKeyEvent(
                deviceId = 50,
                deviceSignature = caps.deviceSignature,
                keyCode = KeyEvent.KEYCODE_BUTTON_B,
                scanCode = 305,
                action = KeyEvent.ACTION_DOWN,
                source = InputDevice.SOURCE_GAMEPAD,
                eventTimeMs = 100L,
            ),
        )
        assertEquals(InputDisposition.ACCEPTED, btnB.disposition)
        assertEquals(StandardButton.SOUTH, (btnB.events.single() as NormalizedInputEvent.ButtonEvent).button)

        val paddle = norm.process(
            RawInputEvent.RawKeyEvent(
                deviceId = 50,
                deviceSignature = caps.deviceSignature,
                keyCode = KeyEvent.KEYCODE_BUTTON_1,
                scanCode = 304,
                action = KeyEvent.ACTION_DOWN,
                source = InputDevice.SOURCE_GAMEPAD,
                eventTimeMs = 110L,
            ),
        )
        assertEquals(InputDisposition.ACCEPTED, paddle.disposition)
        assertEquals(StandardButton.L3, (paddle.events.single() as NormalizedInputEvent.ButtonEvent).button)

        // 2. Keyboard-mode gamepad: blocked until confirmed, then learned J/K work while VOLUME_UP is still protected
        val kbCaps = DeviceCapabilities(
            deviceId = 51,
            name = "ShanWan Gamepad KB",
            vendorId = 0x2563,
            productId = 0x0526,
            descriptor = "desc_kb_pad",
            sources = InputDevice.SOURCE_KEYBOARD,
            keyboardType = InputDevice.KEYBOARD_TYPE_ALPHABETIC,
            hasAlphaNumericKeys = true,
        )
        var savedKbProfile: DeviceProfile? = null
        val kbNorm = InputNormalizer(profileLookup = { if (it == kbCaps.deviceSignature) savedKbProfile else null })
        kbNorm.registerOrUpdateDevice(kbCaps)

        val blockedBeforeConfirm = kbNorm.process(
            RawInputEvent.RawKeyEvent(
                deviceId = 51,
                deviceSignature = kbCaps.deviceSignature,
                keyCode = KeyEvent.KEYCODE_J,
                scanCode = 36,
                action = KeyEvent.ACTION_DOWN,
                source = InputDevice.SOURCE_KEYBOARD,
                eventTimeMs = 200L,
            ),
        )
        assertEquals(InputDisposition.IGNORED_DEVICE_UNCONFIRMED, blockedBeforeConfirm.disposition)

        savedKbProfile = DeviceProfile(
            deviceSignature = kbCaps.deviceSignature,
            displayName = "ShanWan Gamepad KB",
            confirmedAsGamepad = true,
            enableLearnedButtons = true,
            buttons = mapOf(StandardButton.SOUTH to ButtonBinding(keyCode = KeyEvent.KEYCODE_J, scanCode = 36)),
        )
        kbNorm.reloadProfileForSignature(kbCaps.deviceSignature)

        val learnedJ = kbNorm.process(
            RawInputEvent.RawKeyEvent(
                deviceId = 51,
                deviceSignature = kbCaps.deviceSignature,
                keyCode = KeyEvent.KEYCODE_J,
                scanCode = 36,
                action = KeyEvent.ACTION_DOWN,
                source = InputDevice.SOURCE_KEYBOARD,
                eventTimeMs = 220L,
            ),
        )
        assertEquals(InputDisposition.ACCEPTED, learnedJ.disposition)
        assertEquals(StandardButton.SOUTH, (learnedJ.events.single() as NormalizedInputEvent.ButtonEvent).button)

        val volumeProtected = kbNorm.process(
            RawInputEvent.RawKeyEvent(
                deviceId = 51,
                deviceSignature = kbCaps.deviceSignature,
                keyCode = KeyEvent.KEYCODE_VOLUME_UP,
                scanCode = 115,
                action = KeyEvent.ACTION_DOWN,
                source = InputDevice.SOURCE_KEYBOARD,
                eventTimeMs = 230L,
            ),
        )
        assertEquals(InputDisposition.IGNORED_SYSTEM_KEY, volumeProtected.disposition)
    }

    @Test
    fun perDeviceProfilesAreIsolatedPersistedAcrossReconnectAndV1Compatible() {
        val tempDir: File = Files.createTempDirectory("petitpad_device_profiles_test").toFile()
        try {
            val store = DeviceProfileFileStore(tempDir)
            val dsCaps = gamepadCaps(11, "Wireless Controller", 0x054C, 0x0CE6, "bt_mac_dualsense_a")
            val xboxCaps = gamepadCaps(12, "Xbox Wireless Controller", 0x045E, 0x0B13, "bt_mac_xbox_b", includeBrakeGas = true)

            val dsSaved = DeviceAutoProfileMatcher.match(dsCaps).profile.copy(
                source = DeviceProfileSource.USER_CALIBRATED,
                enableLearnedButtons = true,
                buttons = mapOf(StandardButton.L3 to ButtonBinding(keyCode = KeyEvent.KEYCODE_BUTTON_THUMBL)),
                deadzone = StickCalibrationConfig(
                    leftDeadzone = 0.09f,
                    rightDeadzone = 0.11f,
                    leftCenterX = 0.08f,
                    leftCenterY = -0.05f,
                    rightCenterX = -0.04f,
                    rightCenterY = 0.06f,
                    rightSensitivity = 1.30f,
                    rightCurve = 1.25f,
                ),
                trigger = TriggerCalibrationConfig(
                    leftActivation = 0.28f,
                    leftRelease = 0.14f,
                    rightActivation = 0.28f,
                    rightRelease = 0.14f,
                    leftMinTravel = 0.05f,
                    leftMaxTravel = 0.60f,
                    rightMinTravel = 0.04f,
                    rightMaxTravel = 0.58f,
                ),
                updatedAtMs = 123456L,
            )
            val xboxSaved = DeviceAutoProfileMatcher.match(xboxCaps).profile.copy(
                source = DeviceProfileSource.USER_CALIBRATED,
                deadzone = StickCalibrationConfig(
                    leftDeadzone = 0.18f,
                    rightDeadzone = 0.20f,
                    leftSensitivity = 0.85f,
                    rightSensitivity = 0.75f,
                ),
                updatedAtMs = 654321L,
            )

            store.save(dsSaved)
            store.save(xboxSaved)

            // Simulate app restart with a brand-new store instance
            val reloadedStore = DeviceProfileFileStore(tempDir)
            assertEquals(2, reloadedStore.allProfiles().size)

            // Reconnect DualSense under a completely different volatile Android deviceId (11 -> 88)
            val dsReconnectedCaps = dsCaps.copy(deviceId = 88)
            val (resolvedDs, autoDs) = DeviceAutoProfileMatcher.resolveEffectiveProfile(dsReconnectedCaps, reloadedStore)
            assertEquals(AutoMatchConfidence.EXACT_MODEL, autoDs.confidence)
            assertEquals(DeviceProfileSource.USER_CALIBRATED, resolvedDs.source)
            assertEquals(0.08f, resolvedDs.deadzone.leftCenterX, 1e-4f)
            assertEquals(-0.05f, resolvedDs.deadzone.leftCenterY, 1e-4f)
            assertEquals(0.05f, resolvedDs.trigger.leftMinTravel, 1e-4f)
            assertEquals(0.60f, resolvedDs.trigger.leftMaxTravel, 1e-4f)
            assertEquals(1.30f, resolvedDs.deadzone.rightSensitivity, 1e-4f)
            assertEquals(KeyEvent.KEYCODE_BUTTON_THUMBL, resolvedDs.buttons[StandardButton.L3]?.keyCode)

            // Xbox profile remains completely independent
            val (resolvedXbox, _) = DeviceAutoProfileMatcher.resolveEffectiveProfile(xboxCaps, reloadedStore)
            assertEquals(0.18f, resolvedXbox.deadzone.leftDeadzone, 1e-4f)
            assertEquals(0f, resolvedXbox.deadzone.leftCenterX, 1e-4f)
            assertEquals(0f, resolvedXbox.trigger.leftMinTravel, 1e-4f)
            assertEquals(1f, resolvedXbox.trigger.leftMaxTravel, 1e-4f)

            // Resetting DualSense does NOT affect Xbox!
            assertTrue(reloadedStore.reset(dsCaps.deviceSignature))
            assertNull(reloadedStore.load(dsCaps.deviceSignature))
            assertNotNull(reloadedStore.load(xboxCaps.deviceSignature))
            assertEquals(1, reloadedStore.allProfiles().size)

            // Backward compatibility: decode legacy v1 JSON cleanly
            val legacyV1Json = """
                {
                  "profileVersion": 1,
                  "deviceSignature": "legacy_sig_001",
                  "displayName": "Legacy Pad",
                  "confirmedAsGamepad": true,
                  "deadzone": { "left": 0.14, "right": 0.16 },
                  "trigger": { "leftActivation": 0.40, "leftRelease": 0.20 },
                  "futureUnknownField": "ignoredSafely"
                }
            """.trimIndent()
            val decodedV1 = DeviceProfileCodec.decodeOrNull(legacyV1Json)
            assertNotNull(decodedV1)
            assertEquals(1, decodedV1!!.profileVersion)
            assertEquals(0.14f, decodedV1.deadzone.leftDeadzone, 1e-4f)
            assertEquals(0f, decodedV1.deadzone.leftCenterX, 1e-4f)
            assertEquals(0f, decodedV1.trigger.leftMinTravel, 1e-4f)
            assertEquals(1f, decodedV1.trigger.leftMaxTravel, 1e-4f)

            // Corrupted JSON falls back cleanly to null
            assertNull(DeviceProfileCodec.decodeOrNull("{not valid json"))
        } finally {
            tempDir.deleteRecursively()
        }
    }
}
