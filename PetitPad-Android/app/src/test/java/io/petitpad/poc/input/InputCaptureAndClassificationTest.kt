package io.petitpad.poc.input

import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import io.petitpad.poc.input.capture.DeviceClassifier
import io.petitpad.poc.input.capture.InputEventCapture
import io.petitpad.poc.input.model.AxisRangeInfo
import io.petitpad.poc.input.model.AxisSampleFrame
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.InputDeviceClass
import io.petitpad.poc.input.model.InputDisposition
import io.petitpad.poc.input.model.RawInputEvent
import io.petitpad.poc.input.model.StandardButton
import io.petitpad.poc.input.normalize.InputNormalizer
import io.petitpad.poc.input.profile.ButtonBinding
import io.petitpad.poc.input.profile.DeviceProfile
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Tests Section 12.1 (Device discovery, classification, multi-device isolation, system key safety)
 * and bounded release-preserving capture queue behavior (Section 8).
 */
class InputCaptureAndClassificationTest {

    @Test
    fun sourceGamepadAndSourceJoystickDevicesAreRecognizedAsConfirmedGamepads() {
        val gamepadOnly = DeviceCapabilities(
            deviceId = 1,
            name = "Standard BT Controller",
            vendorId = 0x045E,
            productId = 0x0B13,
            descriptor = "desc-xbox",
            sources = InputDevice.SOURCE_GAMEPAD or InputDevice.SOURCE_DPAD,
            hasGamepadKeys = true,
        )
        val clsGamepad = DeviceClassifier.classify(gamepadOnly)
        assertEquals(InputDeviceClass.CONFIRMED_GAMEPAD, clsGamepad.deviceClass)
        assertTrue(clsGamepad.usableByDefault)

        val joystickOnly = DeviceCapabilities(
            deviceId = 2,
            name = "Generic USB Stick",
            vendorId = 0x1234,
            productId = 0x0001,
            descriptor = "desc-stick",
            sources = InputDevice.SOURCE_JOYSTICK,
            hasJoystickAxes = true,
            motionRanges = listOf(
                AxisRangeInfo(MotionEvent.AXIS_X, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
                AxisRangeInfo(MotionEvent.AXIS_Y, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            ),
        )
        val clsJoy = DeviceClassifier.classify(joystickOnly)
        assertEquals(InputDeviceClass.CONFIRMED_GAMEPAD, clsJoy.deviceClass)
        assertTrue(clsJoy.usableByDefault)

        // Capability-based: device reporting gamepad keys + known vendor WITHOUT SOURCE_GAMEPAD bit is NOT dropped
        val capabilityGamepad = DeviceCapabilities(
            deviceId = 3,
            name = "8BitDo Micro",
            vendorId = 0x2DC8,
            productId = 0x9020,
            descriptor = "desc-8bitdo",
            sources = InputDevice.SOURCE_KEYBOARD,
            hasGamepadKeys = true,
        )
        val clsCap = DeviceClassifier.classify(capabilityGamepad)
        assertEquals(InputDeviceClass.CONFIRMED_GAMEPAD, clsCap.deviceClass)
    }

    @Test
    fun suspectedKeyboardGamepadRequiresUserConfirmationWhilePlainKeyboardIsRejected() {
        val keyboardGamepad = DeviceCapabilities(
            deviceId = 10,
            name = "Mocute Mini Gamepad",
            vendorId = 0x04E8,
            productId = 0x7021,
            descriptor = "desc-kb-pad",
            sources = InputDevice.SOURCE_KEYBOARD,
            keyboardType = InputDevice.KEYBOARD_TYPE_NON_ALPHABETIC,
            hasAlphaNumericKeys = false,
            hasDpadKeys = true,
        )
        val clsSuspected = DeviceClassifier.classify(keyboardGamepad)
        assertEquals(InputDeviceClass.SUSPECTED_KEYBOARD_GAMEPAD, clsSuspected.deviceClass)
        assertFalse("Suspected keyboard gamepad must NOT auto-activate without user confirmation", clsSuspected.usableByDefault)
        assertTrue("Suspected keyboard gamepad must be eligible for learning", clsSuspected.canLearnAsGamepad)
        assertFalse(DeviceClassifier.isAuthorizedForMapping(clsSuspected, null))

        // After user explicitly confirms & saves DeviceProfile -> authorized!
        val confirmedProfile = DeviceProfile(
            deviceSignature = keyboardGamepad.deviceSignature,
            displayName = keyboardGamepad.name,
            confirmedAsGamepad = true,
            enableLearnedButtons = true,
            buttons = mapOf(StandardButton.SOUTH to ButtonBinding(keyCode = KeyEvent.KEYCODE_J)),
        )
        assertTrue(DeviceClassifier.isAuthorizedForMapping(clsSuspected, confirmedProfile))

        // Plain QWERTY keyboard must NEVER be recognized as a gamepad or auto-map WASD/Space/Enter
        val plainKeyboard = DeviceCapabilities(
            deviceId = 11,
            name = "Logitech Bluetooth Keyboard K380",
            vendorId = 0x046D,
            productId = 0xB342,
            descriptor = "desc-k380",
            sources = InputDevice.SOURCE_KEYBOARD,
            keyboardType = InputDevice.KEYBOARD_TYPE_ALPHABETIC,
            hasAlphaNumericKeys = true,
            hasDpadKeys = true,
        )
        val clsPlain = DeviceClassifier.classify(plainKeyboard)
        assertEquals(InputDeviceClass.PLAIN_KEYBOARD, clsPlain.deviceClass)
        assertFalse(clsPlain.usableByDefault)
        assertFalse(clsPlain.canLearnAsGamepad)
        assertFalse(DeviceClassifier.isAuthorizedForMapping(clsPlain, confirmedProfile.copy(deviceSignature = plainKeyboard.deviceSignature)))

        val normalizer = InputNormalizer()
        normalizer.registerOrUpdateDevice(plainKeyboard)
        for (code in listOf(KeyEvent.KEYCODE_W, KeyEvent.KEYCODE_A, KeyEvent.KEYCODE_SPACE, KeyEvent.KEYCODE_ENTER)) {
            val out = normalizer.process(
                RawInputEvent.RawKeyEvent(
                    deviceId = 11,
                    deviceSignature = plainKeyboard.deviceSignature,
                    keyCode = code,
                    scanCode = 0,
                    action = KeyEvent.ACTION_DOWN,
                    source = InputDevice.SOURCE_KEYBOARD,
                    eventTimeMs = 100L,
                ),
            )
            assertEquals(InputDisposition.IGNORED_DEVICE_EXCLUDED, out.disposition)
            assertTrue("Plain keyboard key $code must never emit normalized gamepad events", out.events.isEmpty())
        }
    }

    @Test
    fun mouseVirtualAndUnknownDevicesFollowRulesAndSystemKeysAreProtected() {
        val mouse = DeviceCapabilities(
            deviceId = 20,
            name = "USB Optical Mouse",
            sources = InputDevice.SOURCE_MOUSE,
        )
        assertEquals(InputDeviceClass.POINTER_DEVICE, DeviceClassifier.classify(mouse).deviceClass)

        val virtualDev = DeviceCapabilities(
            deviceId = -1,
            name = "Virtual",
            sources = InputDevice.SOURCE_GAMEPAD or InputDevice.SOURCE_KEYBOARD,
            isVirtual = true,
        )
        assertEquals(InputDeviceClass.VIRTUAL_DEVICE, DeviceClassifier.classify(virtualDev).deviceClass)

        val auxTouchpad = DeviceCapabilities(
            deviceId = 21,
            name = "DualSense Wireless Controller Touchpad",
            vendorId = 0x054C,
            productId = 0x0CE6,
            sources = InputDevice.SOURCE_TOUCHPAD,
        )
        assertEquals(InputDeviceClass.POINTER_DEVICE, DeviceClassifier.classify(auxTouchpad).deviceClass)

        // Unknown physical device remains visible in diagnostics and learnable by user
        val unknown = DeviceCapabilities(
            deviceId = 22,
            name = "Custom HID Gadget",
            vendorId = 0xCAFE,
            productId = 0x0042,
            sources = 0x00000001,
        )
        val clsUnknown = DeviceClassifier.classify(unknown)
        assertEquals(InputDeviceClass.UNKNOWN_DEVICE, clsUnknown.deviceClass)
        assertFalse(clsUnknown.usableByDefault)
        assertTrue(clsUnknown.canLearnAsGamepad)

        // System keys are NEVER intercepted even on confirmed gamepads
        for (sysKey in listOf(
            KeyEvent.KEYCODE_VOLUME_UP,
            KeyEvent.KEYCODE_VOLUME_DOWN,
            KeyEvent.KEYCODE_POWER,
            KeyEvent.KEYCODE_HOME,
            KeyEvent.KEYCODE_BACK,
            KeyEvent.KEYCODE_APP_SWITCH,
        )) {
            assertTrue("Key $sysKey must be protected", DeviceClassifier.isSystemProtectedKey(sysKey))
        }
    }

    @Test
    fun multiDeviceInputsAreStrictlyIsolatedAndSwitchingReleasesOldDevice() {
        val padA = DeviceCapabilities(
            deviceId = 101,
            name = "Controller A",
            vendorId = 0x045E,
            productId = 0x0B13,
            descriptor = "desc-A",
            sources = InputDevice.SOURCE_GAMEPAD,
            hasGamepadKeys = true,
        )
        val padB = DeviceCapabilities(
            deviceId = 102,
            name = "Controller B",
            vendorId = 0x045E,
            productId = 0x0B13,
            descriptor = "desc-B",
            sources = InputDevice.SOURCE_GAMEPAD,
            hasGamepadKeys = true,
        )
        val normalizer = InputNormalizer()
        normalizer.registerOrUpdateDevice(padA)
        normalizer.registerOrUpdateDevice(padB)
        normalizer.setActiveDevice(101, nowMs = 10L)

        // Hold LB on Controller A
        val resA = normalizer.process(
            RawInputEvent.RawKeyEvent(101, padA.deviceSignature, KeyEvent.KEYCODE_BUTTON_L1, 0, KeyEvent.ACTION_DOWN, eventTimeMs = 20L),
        )
        assertEquals(InputDisposition.ACCEPTED, resA.disposition)
        assertTrue(normalizer.snapshotFor(101)!!.l1)
        assertFalse(normalizer.snapshotFor(102)!!.l1)

        // Press SOUTH on Controller B -> blocked by active-device gate; MUST NOT form cross-device chord!
        val resB = normalizer.process(
            RawInputEvent.RawKeyEvent(102, padB.deviceSignature, KeyEvent.KEYCODE_BUTTON_A, 0, KeyEvent.ACTION_DOWN, eventTimeMs = 25L),
        )
        assertEquals(InputDisposition.IGNORED_DEVICE_NOT_ACTIVE, resB.disposition)
        assertTrue(resB.events.isEmpty())
        assertFalse(normalizer.snapshotFor(101)!!.south)
        assertFalse(normalizer.snapshotFor(102)!!.south)

        // Switch active device from A -> B: MUST release A's held LB first!
        val switchEvents = normalizer.setActiveDevice(102, nowMs = 30L)
        assertFalse("Old device A must be cleanly released before switching", normalizer.snapshotFor(101)!!.l1)
        assertTrue(switchEvents.any { it is io.petitpad.poc.input.model.NormalizedInputEvent.ButtonEvent && it.button == StandardButton.L1 && !it.isDown })

        // Now Controller B is accepted, and late events from A are ignored
        val resBAfter = normalizer.process(
            RawInputEvent.RawKeyEvent(102, padB.deviceSignature, KeyEvent.KEYCODE_BUTTON_A, 0, KeyEvent.ACTION_DOWN, eventTimeMs = 40L),
        )
        assertEquals(InputDisposition.ACCEPTED, resBAfter.disposition)
        assertTrue(normalizer.snapshotFor(102)!!.south)

        val lateFromA = normalizer.process(
            RawInputEvent.RawKeyEvent(101, padA.deviceSignature, KeyEvent.KEYCODE_BUTTON_B, 0, KeyEvent.ACTION_DOWN, eventTimeMs = 45L),
        )
        assertEquals(InputDisposition.IGNORED_DEVICE_NOT_ACTIVE, lateFromA.disposition)
    }

    @Test
    fun boundedCaptureQueueNeverDropsReleaseEventsUnderOverflow() {
        val processed = mutableListOf<RawInputEvent>()
        val resets = mutableListOf<String>()
        val gate = Object()
        var blockWorker = true

        val capture = InputEventCapture(
            maxCapacity = 8,
            asyncMode = true,
            threadName = "Test-CaptureQueue",
            onEvent = { ev ->
                synchronized(gate) {
                    while (blockWorker) {
                        gate.wait(50L)
                    }
                }
                synchronized(processed) { processed.add(ev) }
            },
            onReset = { reason ->
                synchronized(resets) { resets.add(reason) }
            },
        )
        capture.start()

        // Enqueue 1 DOWN + many distinct-device motions to fill bounded queue + 1 critical UP release
        capture.offer(RawInputEvent.RawKeyEvent(1, "sig-1", KeyEvent.KEYCODE_BUTTON_A, 0, KeyEvent.ACTION_DOWN, eventTimeMs = 1L))
        for (i in 2..20) {
            capture.offer(
                RawInputEvent.RawMotionEvent(
                    deviceId = i,
                    deviceSignature = "sig-$i",
                    source = InputDevice.SOURCE_JOYSTICK,
                    eventTimeMs = i.toLong(),
                    samples = listOf(AxisSampleFrame.of(i.toLong(), MotionEvent.AXIS_X to 0.5f)),
                ),
            )
        }
        // Critical release event MUST be preserved even when queue is full!
        assertTrue(
            capture.offer(RawInputEvent.RawKeyEvent(1, "sig-1", KeyEvent.KEYCODE_BUTTON_A, 0, KeyEvent.ACTION_UP, eventTimeMs = 99L)),
        )

        synchronized(gate) {
            blockWorker = false
            gate.notifyAll()
        }
        capture.drainBlocking(1000L)

        val stats = capture.stats()
        assertTrue("Overflow should have evicted non-critical motion events", stats.droppedNonCritical > 0)
        assertTrue(
            "Critical ACTION_UP release event must NEVER be dropped on overflow",
            synchronized(processed) {
                processed.any { it is RawInputEvent.RawKeyEvent && it.action == KeyEvent.ACTION_UP && it.eventTimeMs == 99L }
            },
        )

        capture.resetAll("manual_reset")
        capture.drainBlocking(500L)
        assertTrue(synchronized(resets) { "manual_reset" in resets })
        capture.stop()
    }
}
