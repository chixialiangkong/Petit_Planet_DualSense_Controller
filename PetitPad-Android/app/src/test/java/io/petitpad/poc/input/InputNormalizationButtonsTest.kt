package io.petitpad.poc.input

import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import io.petitpad.poc.input.model.AxisRangeInfo
import io.petitpad.poc.input.model.AxisSampleFrame
import io.petitpad.poc.input.model.ButtonPhase
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.InputDisposition
import io.petitpad.poc.input.model.NormalizedInputEvent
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
 * Tests Section 12.2: All standard buttons, hold & repeat, rapid taps, unknown keycodes,
 * learned keyboard-gamepad bindings, KeyEvent + HAT arbitration, and disconnect release.
 */
class InputNormalizationButtonsTest {

    private fun standardGamepad(id: Int = 1, vendorId: Int = 0x045E, productId: Int = 0x0B13): DeviceCapabilities =
        DeviceCapabilities(
            deviceId = id,
            name = "Xbox Wireless Controller",
            vendorId = vendorId,
            productId = productId,
            descriptor = "desc-pad-$id",
            sources = InputDevice.SOURCE_GAMEPAD or InputDevice.SOURCE_JOYSTICK or InputDevice.SOURCE_DPAD,
            hasGamepadKeys = true,
            hasDpadKeys = true,
            hasJoystickAxes = true,
            hasHatAxes = true,
            motionRanges = listOf(
                AxisRangeInfo(MotionEvent.AXIS_HAT_X, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
                AxisRangeInfo(MotionEvent.AXIS_HAT_Y, InputDevice.SOURCE_JOYSTICK, -1f, 1f),
            ),
        )

    @Test
    fun everyStandardButtonEmitsCleanDownAndUpTransitions() {
        val caps = standardGamepad()
        val normalizer = InputNormalizer()
        normalizer.registerOrUpdateDevice(caps)

        val pairs = listOf(
            KeyEvent.KEYCODE_BUTTON_A to StandardButton.SOUTH,
            KeyEvent.KEYCODE_BUTTON_B to StandardButton.EAST,
            KeyEvent.KEYCODE_BUTTON_X to StandardButton.WEST,
            KeyEvent.KEYCODE_BUTTON_Y to StandardButton.NORTH,
            KeyEvent.KEYCODE_BUTTON_L1 to StandardButton.L1,
            KeyEvent.KEYCODE_BUTTON_R1 to StandardButton.R1,
            KeyEvent.KEYCODE_BUTTON_L2 to StandardButton.L2,
            KeyEvent.KEYCODE_BUTTON_R2 to StandardButton.R2,
            KeyEvent.KEYCODE_BUTTON_THUMBL to StandardButton.L3,
            KeyEvent.KEYCODE_BUTTON_THUMBR to StandardButton.R3,
            KeyEvent.KEYCODE_BUTTON_START to StandardButton.START,
            KeyEvent.KEYCODE_BUTTON_SELECT to StandardButton.BACK,
            KeyEvent.KEYCODE_BUTTON_MODE to StandardButton.GUIDE,
            KeyEvent.KEYCODE_DPAD_UP to StandardButton.DPAD_UP,
            KeyEvent.KEYCODE_DPAD_DOWN to StandardButton.DPAD_DOWN,
            KeyEvent.KEYCODE_DPAD_LEFT to StandardButton.DPAD_LEFT,
            KeyEvent.KEYCODE_DPAD_RIGHT to StandardButton.DPAD_RIGHT,
        )

        var ts = 100L
        for ((keyCode, expectedButton) in pairs) {
            ts += 10L
            val downOut = normalizer.process(
                RawInputEvent.RawKeyEvent(caps.deviceId, caps.deviceSignature, keyCode, 300, KeyEvent.ACTION_DOWN, eventTimeMs = ts),
            )
            assertEquals("Expected ACCEPTED on DOWN for $expectedButton", InputDisposition.ACCEPTED, downOut.disposition)
            val downBtn = downOut.events.filterIsInstance<NormalizedInputEvent.ButtonEvent>().single()
            assertEquals(expectedButton, downBtn.button)
            assertEquals(ButtonPhase.DOWN, downBtn.phase)
            assertTrue(downOut.state.isPressed(expectedButton))

            ts += 10L
            val upOut = normalizer.process(
                RawInputEvent.RawKeyEvent(caps.deviceId, caps.deviceSignature, keyCode, 300, KeyEvent.ACTION_UP, eventTimeMs = ts),
            )
            assertEquals("Expected ACCEPTED on UP for $expectedButton", InputDisposition.ACCEPTED, upOut.disposition)
            val upBtn = upOut.events.filterIsInstance<NormalizedInputEvent.ButtonEvent>().single()
            assertEquals(expectedButton, upBtn.button)
            assertEquals(ButtonPhase.UP, upBtn.phase)
            assertFalse(upOut.state.isPressed(expectedButton))
        }
    }

    @Test
    fun longHoldRepeatIgnoredRapidTapsPreservedAndCanceledKeyNeverSticks() {
        val caps = standardGamepad()
        val normalizer = InputNormalizer()
        normalizer.registerOrUpdateDevice(caps)

        // Initial DOWN
        val d1 = normalizer.process(RawInputEvent.RawKeyEvent(1, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_A, 1, KeyEvent.ACTION_DOWN, repeatCount = 0, eventTimeMs = 100L))
        assertEquals(1, d1.events.size)

        // Android auto-repeat while held -> IGNORED_REPEAT, zero duplicate events
        val rep = normalizer.process(RawInputEvent.RawKeyEvent(1, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_A, 1, KeyEvent.ACTION_DOWN, repeatCount = 3, eventTimeMs = 150L))
        assertEquals(InputDisposition.IGNORED_REPEAT, rep.disposition)
        assertTrue(rep.events.isEmpty())
        assertTrue(rep.state.south)

        // Duplicate DOWN from another source while still pressed -> deduplicated
        val dup = normalizer.process(RawInputEvent.RawKeyEvent(1, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_A, 2, KeyEvent.ACTION_DOWN, repeatCount = 0, eventTimeMs = 155L))
        assertEquals(InputDisposition.IGNORED_DUPLICATE_EVENT, dup.disposition)
        assertTrue(dup.events.isEmpty())

        // Release
        val u1 = normalizer.process(RawInputEvent.RawKeyEvent(1, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_A, 1, KeyEvent.ACTION_UP, eventTimeMs = 160L))
        assertEquals(1, u1.events.size)
        assertFalse(u1.state.south)

        // Legitimate rapid consecutive taps (every 5ms) must ALL pass through!
        var tapCount = 0
        var t = 200L
        repeat(5) {
            val dn = normalizer.process(RawInputEvent.RawKeyEvent(1, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_X, 0, KeyEvent.ACTION_DOWN, eventTimeMs = t))
            val up = normalizer.process(RawInputEvent.RawKeyEvent(1, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_X, 0, KeyEvent.ACTION_UP, eventTimeMs = t + 3L))
            if (dn.events.size == 1 && up.events.size == 1) tapCount++
            t += 5L
        }
        assertEquals("Rapid consecutive taps must not be dropped", 5, tapCount)

        // Canceled DOWN event must NOT stick button down
        val canceled = normalizer.process(
            RawInputEvent.RawKeyEvent(1, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_Y, 0, KeyEvent.ACTION_DOWN, eventTimeMs = 300L, isCanceled = true),
        )
        assertFalse(canceled.state.north)
    }

    @Test
    fun unknownKeycodesPreservedAndLearnedProfileOnlyActivatesWhenEnabled() {
        val kbGamepad = DeviceCapabilities(
            deviceId = 7,
            name = "Retro Mini Gamepad",
            vendorId = 0x1111,
            productId = 0x2222,
            descriptor = "desc-retro",
            sources = InputDevice.SOURCE_KEYBOARD,
            keyboardType = InputDevice.KEYBOARD_TYPE_NON_ALPHABETIC,
            hasAlphaNumericKeys = false,
            hasDpadKeys = true,
        )

        // 1) Confirmed but enableLearnedButtons = false -> custom key J stays IGNORED_UNKNOWN_KEY!
        var profile = DeviceProfile(
            deviceSignature = kbGamepad.deviceSignature,
            displayName = kbGamepad.name,
            confirmedAsGamepad = true,
            enableLearnedButtons = false,
            buttons = mapOf(StandardButton.SOUTH to ButtonBinding(keyCode = KeyEvent.KEYCODE_J, scanCode = 36)),
        )
        val normalizer = InputNormalizer(profileLookup = { if (it == kbGamepad.deviceSignature) profile else null })
        normalizer.registerOrUpdateDevice(kbGamepad)

        val unknownRes = normalizer.process(
            RawInputEvent.RawKeyEvent(7, kbGamepad.deviceSignature, KeyEvent.KEYCODE_J, 36, KeyEvent.ACTION_DOWN, eventTimeMs = 50L),
        )
        assertEquals(InputDisposition.IGNORED_UNKNOWN_KEY, unknownRes.disposition)
        assertEquals(KeyEvent.KEYCODE_J, unknownRes.unknownKeyCode)
        assertEquals(36, unknownRes.unknownScanCode)
        assertTrue(unknownRes.events.isEmpty())

        // 2) Enable learned buttons -> key J (scanCode 36) maps cleanly to SOUTH!
        profile = profile.copy(enableLearnedButtons = true)
        normalizer.reloadProfileForSignature(kbGamepad.deviceSignature)

        val learnedDown = normalizer.process(
            RawInputEvent.RawKeyEvent(7, kbGamepad.deviceSignature, KeyEvent.KEYCODE_J, 36, KeyEvent.ACTION_DOWN, eventTimeMs = 60L),
        )
        assertEquals(InputDisposition.ACCEPTED, learnedDown.disposition)
        val ev = learnedDown.events.single() as NormalizedInputEvent.ButtonEvent
        assertEquals(StandardButton.SOUTH, ev.button)
        assertEquals(ButtonPhase.DOWN, ev.phase)
        assertTrue(learnedDown.state.south)

        // Unknown keycode 299 is still preserved as IGNORED_UNKNOWN_KEY (never swallowed or mis-mapped)
        val unmapped = normalizer.process(
            RawInputEvent.RawKeyEvent(7, kbGamepad.deviceSignature, 299, 512, KeyEvent.ACTION_DOWN, eventTimeMs = 70L),
        )
        assertEquals(InputDisposition.IGNORED_UNKNOWN_KEY, unmapped.disposition)
        assertEquals(299, unmapped.unknownKeyCode)
        assertEquals(512, unmapped.unknownScanCode)
    }

    @Test
    fun dpadKeyEventAndHatDeduplicateAndNeverStick() {
        val caps = standardGamepad()
        val normalizer = InputNormalizer()
        normalizer.registerOrUpdateDevice(caps)

        // 1) Controller sends KEYCODE_DPAD_LEFT DOWN
        val keyDown = normalizer.process(
            RawInputEvent.RawKeyEvent(1, caps.deviceSignature, KeyEvent.KEYCODE_DPAD_LEFT, 0, KeyEvent.ACTION_DOWN, eventTimeMs = 100L),
        )
        assertEquals(1, keyDown.events.filterIsInstance<NormalizedInputEvent.ButtonEvent>().size)
        assertTrue(keyDown.state.dpadLeft)

        // 2) Same controller ALSO sends HAT_X = -1 -> MUST NOT emit duplicate DPAD_LEFT DOWN!
        val hatDown = normalizer.process(
            RawInputEvent.RawMotionEvent(
                deviceId = 1,
                deviceSignature = caps.deviceSignature,
                source = InputDevice.SOURCE_JOYSTICK,
                eventTimeMs = 102L,
                samples = listOf(AxisSampleFrame.of(102L, MotionEvent.AXIS_HAT_X to -1f, MotionEvent.AXIS_HAT_Y to 0f)),
            ),
        )
        assertTrue(
            "Duplicate DPAD_LEFT DOWN must not fire when already pressed via KeyEvent",
            hatDown.events.filterIsInstance<NormalizedInputEvent.ButtonEvent>().isEmpty(),
        )
        assertTrue(hatDown.state.dpadLeft)

        // 3) HAT returns to 0 while KeyEvent is still held -> direction remains held cleanly
        val hatCenter = normalizer.process(
            RawInputEvent.RawMotionEvent(
                deviceId = 1,
                deviceSignature = caps.deviceSignature,
                source = InputDevice.SOURCE_JOYSTICK,
                eventTimeMs = 120L,
                samples = listOf(AxisSampleFrame.of(120L, MotionEvent.AXIS_HAT_X to 0f, MotionEvent.AXIS_HAT_Y to 0f)),
            ),
        )
        assertTrue(hatCenter.events.filterIsInstance<NormalizedInputEvent.ButtonEvent>().isEmpty())
        assertTrue(hatCenter.state.dpadLeft)

        // 4) KeyEvent releases -> single clean DPAD_LEFT UP!
        val keyUp = normalizer.process(
            RawInputEvent.RawKeyEvent(1, caps.deviceSignature, KeyEvent.KEYCODE_DPAD_LEFT, 0, KeyEvent.ACTION_UP, eventTimeMs = 140L),
        )
        val upEv = keyUp.events.filterIsInstance<NormalizedInputEvent.ButtonEvent>().single()
        assertEquals(StandardButton.DPAD_LEFT, upEv.button)
        assertEquals(ButtonPhase.UP, upEv.phase)
        assertFalse(keyUp.state.dpadLeft)
    }

    @Test
    fun deviceDisconnectReleasesAllHeldButtonsAndHatCleanly() {
        val caps = standardGamepad()
        val normalizer = InputNormalizer()
        normalizer.registerOrUpdateDevice(caps)

        normalizer.process(RawInputEvent.RawKeyEvent(1, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_A, 0, KeyEvent.ACTION_DOWN, eventTimeMs = 10L))
        normalizer.process(RawInputEvent.RawKeyEvent(1, caps.deviceSignature, KeyEvent.KEYCODE_BUTTON_L1, 0, KeyEvent.ACTION_DOWN, eventTimeMs = 12L))
        normalizer.process(
            RawInputEvent.RawMotionEvent(
                deviceId = 1,
                deviceSignature = caps.deviceSignature,
                source = InputDevice.SOURCE_JOYSTICK,
                eventTimeMs = 14L,
                samples = listOf(AxisSampleFrame.of(14L, MotionEvent.AXIS_HAT_X to 1f, MotionEvent.AXIS_HAT_Y to -1f)),
            ),
        )

        val disconnect = normalizer.process(RawInputEvent.RawDeviceDisconnected(1, caps.deviceSignature, "BT dropped", 50L))
        val releasedButtons = disconnect.events.filterIsInstance<NormalizedInputEvent.ButtonEvent>()
            .filter { it.phase == ButtonPhase.UP }
            .map { it.button }
            .toSet()

        assertTrue(StandardButton.SOUTH in releasedButtons)
        assertTrue(StandardButton.L1 in releasedButtons)
        assertTrue(StandardButton.DPAD_RIGHT in releasedButtons)
        assertTrue(StandardButton.DPAD_UP in releasedButtons)
        assertTrue(disconnect.events.any { it is NormalizedInputEvent.StateResetEvent })
        assertTrue(disconnect.state.pressedButtons().isEmpty())
    }
}
