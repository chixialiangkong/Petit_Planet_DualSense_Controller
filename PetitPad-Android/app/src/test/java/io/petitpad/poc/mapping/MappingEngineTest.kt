package io.petitpad.poc.mapping

import io.petitpad.poc.backend.GamepadEvdevIdentity
import io.petitpad.poc.controller.ButtonLayoutFamily
import io.petitpad.poc.controller.ControllerDeviceRegistry
import io.petitpad.poc.controller.ControllerNormalizer
import io.petitpad.poc.controller.ControllerTransport
import io.petitpad.poc.controller.GamepadButton
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.hypot

class MappingEngineTest {

    @Test
    fun leftStickRadialDeadzoneAnd360Directions() {
        val proc = LeftStickProcessor(
            LeftStickConfig(
                centerX = 300f,
                centerY = 800f,
                radius = 150f,
                deadZone = 0.12f,
                maxOutput = 1.0f,
                sensitivity = 1.0f,
                responseCurve = 1.0f,
            ),
        )
        // Inside radial deadzone -> immediately zero & centered
        val inside = proc.map(0.08f, 0.08f) // hypot ~ 0.113 < 0.12
        assertFalse(inside.active)
        assertEquals(300f, inside.target.x, 0.001f)
        assertEquals(800f, inside.target.y, 0.001f)

        // Exact half-way beyond deadzone: r = 0.56 => s = (0.56-0.12)/(1-0.12) = 0.5
        val mid = proc.map(0.56f, 0f)
        assertTrue(mid.active)
        assertEquals(0.5f, mid.normalizedX, 0.001f)
        assertEquals(375f, mid.target.x, 0.01f)
        assertEquals(800f, mid.target.y, 0.01f)

        // Diagonal saturation clamps to max radius without exceeding R
        val diag = proc.map(1f, 1f)
        assertTrue(diag.active)
        val dist = hypot(diag.target.x - 300f, diag.target.y - 800f)
        assertEquals(150f, dist, 0.01f)
        assertEquals(diag.target.x - 300f, diag.target.y - 800f, 0.01f)
    }

    @Test
    fun rightStickDeltaTimeCameraInvertYAndSmoothRecenter() {
        val cam = RightStickCameraProcessor(
            RightStickCameraConfig(
                originX = 1600f,
                originY = 720f,
                boundLeft = 1200f,
                boundTop = 320f,
                boundRight = 2000f,
                boundBottom = 1120f,
                basePixelsPerSecond = 800f,
                deadZone = 0.15f,
                sensitivityX = 1.2f,
                sensitivityY = 0.8f,
                responseCurve = 1.0f,
                invertY = true,
            ),
        )
        // Deadzone stays idle
        assertEquals(CameraTouchAction.Idle, cam.step(0.1f, 0.1f, 100L))
        // First deflection starts cleanly at origin
        val start = cam.step(1f, 0f, 100L) as CameraTouchAction.Start
        assertEquals(1600f, start.point.x, 0.01f)

        // Move right + down (with invertY = true, positive Y moves camera upward => smaller screen Y)
        val move = cam.step(0f, 1f, 116L) as CameraTouchAction.Move
        assertTrue("invertY should decrease Y for positive rawY", move.point.y < 720f)

        // Push far right until boundary recenter triggers without throwing or jumping past bounds
        var recentered = false
        var t = 132L
        repeat(40) {
            when (val act = cam.step(1f, 0f, t)) {
                is CameraTouchAction.Recenter -> {
                    assertEquals(1600f, act.restartAt.x, 0.01f)
                    recentered = true
                }
                is CameraTouchAction.Move -> assertTrue(act.point.x <= 2000f)
                else -> Unit
            }
            t += 16L
        }
        assertTrue("Expected boundary recenter during continuous pan", recentered)

        // Returning to center releases touch immediately
        assertEquals(CameraTouchAction.Release, cam.step(0f, 0f, t + 16L))
        assertFalse(cam.isTouching)
    }

    @Test
    fun triggerHysteresisPreventsChatter() {
        val trigger = TriggerProcessor(TriggerConfig(TriggerMode.ANALOG, pressThreshold = 0.35f, releaseThreshold = 0.18f))
        assertFalse(trigger.update(0.30f))
        assertTrue(trigger.update(0.36f))
        assertTrue(trigger.update(0.25f)) // stays pressed in hysteresis band
        assertTrue(trigger.update(0.19f))
        assertFalse(trigger.update(0.18f)) // releases at <= releaseThreshold
        assertFalse(trigger.update(0.34f)) // stays released until >= pressThreshold
    }

    @Test
    fun chordsLongPressAndBuildModeReleaseCleanly() {
        val log = mutableListOf<OutputEvent>()
        val engine = ActionMappingEngine(
            rules = listOf(
                ButtonBindingRule(GamepadButton.LB, output = OutputTarget.KeyOutput(59)),
                ButtonBindingRule(GamepadButton.SOUTH, modifier = GamepadButton.LB, output = OutputTarget.KeyOutput(99)),
                ButtonBindingRule(GamepadButton.SOUTH, output = OutputTarget.KeyOutput(62)),
                ButtonBindingRule(GamepadButton.NORTH, triggerType = ActionTriggerType.LONG_PRESS, longPressMs = 300L, output = OutputTarget.KeyOutput(46)),
                ButtonBindingRule(GamepadButton.SELECT, triggerType = ActionTriggerType.TAP, output = OutputTarget.ToggleBuildMode),
                ButtonBindingRule(GamepadButton.SOUTH, output = OutputTarget.KeyOutput(77), buildModeOnly = true),
            ),
            emit = { log.add(it); true },
        )

        // Chord LB + SOUTH releases LB single hold and activates chord output 99
        assertTrue(engine.onButton(GamepadButton.LB, true, 0L))
        assertTrue(engine.onButton(GamepadButton.SOUTH, true, 20L))
        assertEquals(
            listOf(
                OutputEvent(OutputTarget.KeyOutput(59), true),
                OutputEvent(OutputTarget.KeyOutput(59), false),
                OutputEvent(OutputTarget.KeyOutput(99), true),
            ),
            log,
        )
        assertTrue(engine.onButton(GamepadButton.SOUTH, false, 40L))
        assertTrue(engine.onButton(GamepadButton.LB, false, 50L))

        // Long press NORTH fires only after 300ms
        log.clear()
        assertTrue(engine.onButton(GamepadButton.NORTH, true, 100L))
        assertTrue(engine.tick(350L))
        assertTrue(log.isEmpty())
        assertTrue(engine.tick(400L))
        assertEquals(listOf(OutputEvent(OutputTarget.KeyOutput(46), true)), log)

        // Toggle Petit Planet build mode releases held NORTH and switches SOUTH to build override 77
        log.clear()
        assertTrue(engine.onButton(GamepadButton.SELECT, true, 450L))
        assertTrue(engine.buildMode)
        assertEquals(listOf(OutputEvent(OutputTarget.KeyOutput(46), false)), log)

        log.clear()
        assertTrue(engine.onButton(GamepadButton.SOUTH, true, 500L))
        assertEquals(listOf(OutputEvent(OutputTarget.KeyOutput(77), true)), log)
        assertTrue(engine.releaseAll())
        assertEquals(0, engine.activeOutputCount())
    }

    @Test
    fun multiBrandControllerRegistryAndEvdevDiscovery() {
        assertEquals("PS5 DualSense", ControllerDeviceRegistry.resolve(0x054C, 0x0CE6, "Wireless Controller").modelName)
        assertEquals("PS4 DualShock 4 v2", ControllerDeviceRegistry.resolve(0x054C, 0x09CC, "Wireless Controller").modelName)
        assertEquals(ButtonLayoutFamily.XBOX, ControllerDeviceRegistry.resolve(0x045E, 0x0B13, "Xbox Wireless Controller").layout)
        assertEquals(ButtonLayoutFamily.NINTENDO, ControllerDeviceRegistry.resolve(0x057E, 0x2009, "Pro Controller").layout)
        assertEquals("Switch 2 Pro Controller", ControllerDeviceRegistry.resolve(0x057E, 0x2069, "Pro Controller 2").modelName)
        assertEquals("莱仕达 PXN-P50S", ControllerDeviceRegistry.resolve(0x0079, 0x181C, "PXN-P50S").modelName)

        // Axis normalization for 8-bit and signed 16-bit evdev ranges
        assertEquals(0f, ControllerNormalizer.normalizeEvdevAxis(128, 0, 255), 0.01f)
        assertEquals(1f, ControllerNormalizer.normalizeEvdevAxis(32767, -32768, 32767), 0.01f)
        assertEquals(-1f, ControllerNormalizer.normalizeEvdevAxis(-32768, -32768, 32767), 0.01f)

        val dump = """
            add device 1: /dev/input/event11
              bus:      0005
              vendor    054c
              product   0ce6
              name:     "DualSense Wireless Controller Touchpad"
            add device 2: /dev/input/event12
              bus:      0003
              vendor    045e
              product   0b12
              name:     "Microsoft Xbox Series S|X Controller"
              ABS_X : value 0, min -32768, max 32767, fuzz 16, flat 128
            add device 3: /dev/input/event13
              bus:      0005
              vendor    057e
              product   2009
              name:     "Pro Controller"
        """.trimIndent()

        val found = GamepadEvdevIdentity.discoverAll(dump.reader().buffered())
        assertEquals(2, found.size)
        assertEquals("/dev/input/event12", found[0].node)
        assertEquals(ControllerTransport.USB, found[0].transport)
        assertNotNull(found[0].absRanges["ABS_X"])
        assertEquals("/dev/input/event13", found[1].node)
        assertEquals(ControllerTransport.BLUETOOTH, found[1].transport)
        assertNull(found.firstOrNull { it.node == "/dev/input/event11" })
    }
}
