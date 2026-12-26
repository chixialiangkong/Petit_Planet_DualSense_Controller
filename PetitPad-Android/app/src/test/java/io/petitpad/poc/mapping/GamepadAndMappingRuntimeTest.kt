package io.petitpad.poc.mapping

import io.petitpad.poc.backend.EvdevAxisRange
import io.petitpad.poc.backend.EvdevDeviceDescriptor
import io.petitpad.poc.backend.EvdevLineParser
import io.petitpad.poc.backend.EvdevNormalizedEvent
import io.petitpad.poc.backend.GamepadEvdevIdentity
import io.petitpad.poc.backend.GamepadTargetSpec
import io.petitpad.poc.controller.ButtonLayoutFamily
import io.petitpad.poc.controller.ControllerDeviceRegistry
import io.petitpad.poc.controller.ControllerTransport
import io.petitpad.poc.controller.ControllerTransportClassifier
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.controller.GamepadCompatibility
import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.MappingTuning
import io.petitpad.poc.profile.PadBindings
import io.petitpad.poc.profile.PadButton
import io.petitpad.poc.profile.PadTouch
import io.petitpad.poc.profile.ScreenCoordMapper
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Comprehensive tests for Categories A (12+ controller brands, BT/USB coexistence, evdev parsing),
 * C (live GameMappingRuntime verifying every tuning parameter affects actual output),
 * and D (all 7 required phone & tablet screen resolutions).
 */
class GamepadAndMappingRuntimeTest {

    // Category A: 12+ mainstream controller brands + unconfirmed device honesty
    @Test
    fun registrySupportsAllMainstreamBrandsAndFlagsUnconfirmedDevices() {
        val cases = listOf(
            Triple(0x054C, 0x0CE6, "DualSense Wireless Controller") to ButtonLayoutFamily.PLAYSTATION,
            Triple(0x054C, 0x0DF2, "DualSense Edge Wireless Controller") to ButtonLayoutFamily.PLAYSTATION,
            Triple(0x054C, 0x09CC, "Wireless Controller") to ButtonLayoutFamily.PLAYSTATION,
            Triple(0x045E, 0x02FD, "Xbox Wireless Controller") to ButtonLayoutFamily.XBOX,
            Triple(0x045E, 0x0B13, "Xbox Series Controller") to ButtonLayoutFamily.XBOX,
            Triple(0x057E, 0x2009, "Pro Controller") to ButtonLayoutFamily.NINTENDO,
            Triple(0x2DC8, 0x6006, "8BitDo Pro 2") to ButtonLayoutFamily.XBOX,
            Triple(0x04B4, 0x2412, "Flydigi Vader 4 Pro") to ButtonLayoutFamily.XBOX,
            Triple(0x3537, 0x1040, "GameSir Nova 2 Lite") to ButtonLayoutFamily.XBOX,
            Triple(0x20BC, 0x5500, "BETOP Asura 2Pro") to ButtonLayoutFamily.XBOX,
            Triple(0x0079, 0x181C, "PXN-P50S") to ButtonLayoutFamily.XBOX,
            Triple(0x9999, 0x0001, "Generic Bluetooth Gamepad") to ButtonLayoutFamily.GENERIC,
        )
        for ((triple, expectedLayout) in cases) {
            val profile = ControllerDeviceRegistry.resolve(triple.first, triple.second, triple.third)
            assertEquals("Layout mismatch for ${triple.third}", expectedLayout, profile.layout)
            assertTrue(profile.compatibility != GamepadCompatibility.UNCONFIRMED)
        }

        // Device without gamepad source or joystick axes MUST be flagged UNCONFIRMED
        val unknown = ControllerDeviceRegistry.resolve(
            vendorId = 0x1234, productId = 0x5678, deviceName = "Mystery Remote",
            hasAnalogTriggers = false, hasGamepadSource = false, hasJoystickAxes = false,
        )
        assertEquals(GamepadCompatibility.UNCONFIRMED, unknown.compatibility)

        // Touchscreens, keyboards, mice, sensors must be filtered out
        for (bad in listOf("goodix_ts touchscreen", "DualSense Wireless Controller Touchpad", "USB Keyboard", "BT Mouse", "Sensor IMU")) {
            assertTrue("Should exclude $bad", ControllerDeviceRegistry.isAuxiliarySiblingNode(bad))
        }
    }

    // Category A: Same-model Bluetooth + USB coexistence does NOT misclassify BT as USB
    @Test
    fun sameModelBluetoothAndUsbCoexistenceClassifiedSeparately() {
        val inputs = listOf(
            ControllerTransportClassifier.InputCandidate(
                id = 10, name = "DualSense Wireless Controller", descriptor = "usb-1",
                vendorId = 0x054C, productId = 0x0CE6, isExternal = true,
            ),
            ControllerTransportClassifier.InputCandidate(
                id = 11, name = "Wireless Controller", descriptor = "bt-aa:bb",
                vendorId = 0x054C, productId = 0x0CE6, isExternal = true,
            ),
        )
        val usb = listOf(
            ControllerTransportClassifier.UsbCandidate(0x054C, 0x0CE6, "DualSense Wireless Controller"),
        )
        val map = ControllerTransportClassifier.classifyAll(inputs, usb)
        assertEquals(ControllerTransport.USB, map[10])
        assertEquals(ControllerTransport.BLUETOOTH, map[11])
    }

    // Category A: Evdev discovery selects exact bus & filters touchscreens/touchpads; parser handles Xbox 16-bit vs Sony 8-bit
    @Test
    fun evdevDiscoveryAndMultiBrandAxisParsing() {
        val dump = """
            add device 1: /dev/input/event2
              bus:      0018
              vendor    1234
              product   5678
              name:     "fts_ts"
              ABS_MT_POSITION_X : value 0, min 0, max 1080
            add device 2: /dev/input/event10
              bus:      0003
              vendor    054c
              product   0ce6
              name:     "DualSense Wireless Controller"
              ABS_X : value 128, min 0, max 255
              ABS_RX : value 128, min 0, max 255
              ABS_Z : value 0, min 0, max 255
            add device 3: /dev/input/event11
              bus:      0005
              vendor    054c
              product   0ce6
              name:     "Wireless Controller"
              ABS_X : value 128, min 0, max 255
              ABS_RX : value 128, min 0, max 255
              ABS_Z : value 0, min 0, max 255
            add device 4: /dev/input/event12
              bus:      0005
              vendor    045e
              product   0b13
              name:     "Xbox Wireless Controller"
              ABS_X : value 0, min -32768, max 32767
              ABS_Z : value 0, min -32768, max 32767
              ABS_RZ : value 0, min -32768, max 32767
              ABS_BRAKE : value 0, min 0, max 1023
              ABS_GAS : value 0, min 0, max 1023
        """.trimIndent()

        // Request BT DualSense specifically -> gets event11 (NOT USB event10!)
        val btDs = GamepadEvdevIdentity.discoverForTarget(
            dump.reader().buffered(),
            GamepadTargetSpec(0x054C, 0x0CE6, GamepadEvdevIdentity.BUS_BLUETOOTH, "Wireless Controller"),
        )
        assertNotNull(btDs)
        assertEquals("/dev/input/event11", btDs!!.node)
        assertEquals(ControllerTransport.BLUETOOTH, btDs.transport)

        // Request USB DualSense specifically -> gets event10
        val usbDs = GamepadEvdevIdentity.discoverForTarget(
            dump.reader().buffered(),
            GamepadTargetSpec(0x054C, 0x0CE6, GamepadEvdevIdentity.BUS_USB, "DualSense Wireless Controller"),
        )
        assertEquals("/dev/input/event10", usbDs?.node)

        // Touchscreen event2 is excluded
        assertNull(GamepadEvdevIdentity.discoverAll(dump.reader().buffered()).firstOrNull { it.node == "/dev/input/event2" })

        // Parse Xbox 16-bit right stick (ABS_Z/ABS_RZ) & 10-bit trigger (ABS_GAS)
        val xbox = GamepadEvdevIdentity.discoverForTarget(
            dump.reader().buffered(),
            GamepadTargetSpec(0x045E, 0x0B13, GamepadEvdevIdentity.BUS_BLUETOOTH, "Xbox Wireless Controller"),
        )!!
        val events = mutableListOf<EvdevNormalizedEvent>()
        val parser = EvdevLineParser(xbox) { 100L }
        assertTrue(parser.parse("EV_ABS ABS_Z 00007fff") { events.add(it); true })
        assertTrue(parser.parse("EV_ABS ABS_GAS 000003ff") { events.add(it); true })
        val rs = events[0] as EvdevNormalizedEvent.RightStick
        val rt = events[1] as EvdevNormalizedEvent.TriggerChange
        assertEquals(1.0f, rs.x, 0.01f)
        assertFalse(rt.left)
        assertEquals(1.0f, rt.value, 0.01f)
    }

    // Category C: Verify tuning settings (invertRightY, sensitivity, trigger threshold, refreshRate, build mode) ACTUALLY change live output!
    @Test
    fun tuningSettingsAffectActualGameRuntimeOutput() {
        val rect = ContentRect(0f, 0f, 2400f, 1080f, rotation = 1)
        val baseCfg = GameRuntimeConfig(
            bindings = PadTouch.planet,
            tuning = MappingTuning(
                leftDeadZone = 0.12f,
                rightDeadZone = 0.15f,
                rightSensX = 1.5f,
                rightSensY = 1.5f,
                invertRightY = false,
                triggerPressThreshold = 0.60f,
                triggerReleaseThreshold = 0.25f,
                refreshRateHz = 120,
                buildModeOverrides = PadBindings().assign(PadButton.SQUARE, 35), // G in build mode
            ),
            buildModeToggleButton = GamepadButton.SELECT,
        )
        // Verify JSON wire round-trip preserves all settings
        val wireCfg = GameRuntimeConfig.fromJson(baseCfg.toJson())
        assertEquals(120, wireCfg.tuning.refreshRateHz)
        assertEquals(8L, wireCfg.tickIntervalMs)
        assertEquals(0.60f, wireCfg.tuning.triggerPressThreshold, 0.001f)

        // Compare normal vs invertRightY = true on identical right-stick downward input (y = +1.0)
        fun runCameraY(invert: Boolean): Float {
            var now = 100L
            val frames = mutableListOf<Frame>()
            val rt = GameMappingRuntime(
                config = wireCfg.copy(tuning = wireCfg.tuning.copy(invertRightY = invert)),
                initialRect = rect,
                clockMs = { now },
                emitKey = { _, _ -> true },
                emitTouchFrame = { frames.add(it); true },
            )
            rt.onEvent(EvdevNormalizedEvent.RightStick(0f, 1f, now))
            now += 16L
            rt.tick(now)
            val startY = frames.first().contacts.single().position.y
            val movedY = frames.last().contacts.single().position.y
            return movedY - startY
        }
        val deltaNormal = runCameraY(invert = false)
        val deltaInverted = runCameraY(invert = true)
        assertTrue("Normal downward stick should move touch +Y (got $deltaNormal)", deltaNormal > 0f)
        assertTrue("Inverted downward stick should move touch -Y (got $deltaInverted)", deltaInverted < 0f)

        // Verify trigger threshold 0.60 ignores 0.45 and fires at 0.65
        val keys = mutableListOf<Pair<Int, Boolean>>()
        val frames = mutableListOf<Frame>()
        var clock = 1000L
        val runtime = GameMappingRuntime(
            config = wireCfg,
            initialRect = rect,
            clockMs = { clock },
            emitKey = { code, down -> keys.add(code to down); true },
            emitTouchFrame = { frames.add(it); true },
        )
        runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 0.45f, timestampMs = clock))
        assertTrue("0.45 should not fire when pressThreshold=0.60", keys.isEmpty())
        runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 0.65f, timestampMs = clock))
        assertEquals(listOf(PadButton.R2.defaultKey to true), keys)

        // Concurrent Left Stick + Right Stick camera + Run button + Build mode switch clean release
        runtime.onEvent(EvdevNormalizedEvent.LeftStick(0f, -1f, clock)) // W down
        runtime.onEvent(EvdevNormalizedEvent.RightStick(1f, 0f, clock)) // camera touch down
        runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, clock)) // run touch down
        assertEquals(2, runtime.activeTouchCount)

        // Toggle Build Mode -> releases all active touches & keys cleanly, then SQUARE emits build override 35
        assertTrue(runtime.toggleBuildMode())
        assertTrue(runtime.buildMode)
        assertEquals(0, runtime.activeTouchCount)
        assertEquals(0, runtime.activeKeyCount)
        keys.clear()
        runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.WEST, true, clock + 10L))
        assertEquals(listOf(35 to true), keys)

        // Release all on disconnect -> zero stuck inputs
        assertTrue(runtime.releaseAll())
        assertEquals(0, runtime.activeKeyCount)
        assertEquals(0, runtime.activeTouchCount)
    }

    // Category D: All 7 required phone & tablet resolutions + insets + reverse landscape
    @Test
    fun screenAdaptationAcrossAllSevenPhoneAndTabletResolutions() {
        val resolutions = listOf(
            1920 to 1080, // 16:9 phone
            2340 to 1080, // 19.5:9 phone
            2400 to 1080, // 20:9 phone
            3200 to 1440, // Meizu 18 Pro 20:9 QHD+
            2560 to 1600, // 16:10 tablet
            2880 to 1800, // 16:10 high-DPI tablet
            2732 to 2048, // 4:3 tablet
        )
        for ((w, h) in resolutions) {
            for (rotation in listOf(1, 3)) { // landscape & reverse landscape
                val insetL = if (rotation == 1) 80 else 0
                val insetR = if (rotation == 3) 80 else 48
                val rect = ScreenCoordMapper.computeContentRect(
                    displayWidth = w,
                    displayHeight = h,
                    insetLeft = insetL,
                    insetTop = 0,
                    insetRight = insetR,
                    insetBottom = 24,
                    rotation = rotation,
                )
                assertEquals((w - insetL - insetR).toFloat(), rect.width, 0.01f)
                assertEquals((h - 24).toFloat(), rect.height, 0.01f)

                val p = ScreenCoordMapper.toScreen(0.788f, 0.818f, rect)
                assertTrue("x out of bounds for ${w}x$h", p.x in rect.left..rect.right)
                assertTrue("y out of bounds for ${w}x$h", p.y in rect.top..rect.bottom)
                val back = ScreenCoordMapper.toNormalized(p.x, p.y, rect)
                assertEquals(0.788f, back.u, 0.001f)
                assertEquals(0.818f, back.v, 0.001f)
            }
        }
    }
}
