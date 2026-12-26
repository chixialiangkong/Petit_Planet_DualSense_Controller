package io.petitpad.poc.input

import android.view.InputDevice
import android.view.MotionEvent.*
import io.petitpad.poc.backend.*
import io.petitpad.poc.controller.*
import io.petitpad.poc.input.model.*
import io.petitpad.poc.input.normalize.*
import io.petitpad.poc.input.profile.*
import org.junit.Assert.*
import org.junit.Test

class ReaderCompatibilityTest {
    @Test fun multimodeNamesAndTargetSelectionAreUnambiguous() {
        for ((vid, name) in listOf(0x2DC8 to "8BitDo Pro Controller", 0x3537 to "GameSir Pro Controller")) {
            assertEquals(ButtonLayoutFamily.XBOX, ControllerDeviceRegistry.resolve(vid, 1, "$name XInput").layout)
            assertEquals(ButtonLayoutFamily.NINTENDO, ControllerDeviceRegistry.resolve(vid, 1, "$name Switch").layout)
            assertEquals(ButtonLayoutFamily.PLAYSTATION, ControllerDeviceRegistry.resolve(vid, 1, "$name PS5").layout)
        }
        val dump = """
            add device 1: /dev/input/event2
              bus: 0005
              vendor 054c
              product 0ce6
              name: "Wireless Controller"
            add device 2: /dev/input/event3
              bus: 0005
              vendor 054c
              product 0ce6
              name: "Wireless Controller"
              KEY (0001): BTN_SOUTH BTN_EAST
              ABS (0003): ABS_X : value 128, min 0, max 255, flat 12
                          ABS_Y : value 128, min 0, max 255, flat 12
        """.trimIndent()
        fun find(spec: GamepadTargetSpec) = GamepadEvdevIdentity.discoverForTarget(dump.reader().buffered(), spec)
        assertNull(find(GamepadTargetSpec(0x045e, 1)))
        assertNull(find(GamepadTargetSpec(deviceName = "Other Controller")))
        val selected = find(GamepadTargetSpec(0x054c, 0x0ce6, "0005"))
        assertEquals("/dev/input/event3", selected?.node)
        assertEquals(12, selected?.absRanges?.get("ABS_X")?.flat)
    }

    @Test fun dedicatedTriggersAndUserBindingsStayIndependent() {
        val descriptor = descriptor(0x045E, mapOf("ABS_RX" to signed, "ABS_RY" to signed,
            "ABS_BRAKE" to EvdevAxisRange(0, 1023), "ABS_GAS" to EvdevAxisRange(0, 1023)))
        val parser = EvdevLineParser(descriptor, true) { 5L }
        val events = mutableListOf<EvdevNormalizedEvent>()
        for (line in listOf("EV_ABS ABS_GAS 000003ff", "EV_ABS ABS_RX ffff8000", "EV_SYN SYN_REPORT 00000000")) {
            assertTrue(parser.parse(line) { events.add(it) })
        }
        assertEquals(listOf(EvdevNormalizedEvent.RightStick(-1f, 0f, 5L),
            EvdevNormalizedEvent.TriggerChange(false, 1f, 5L)), events)
        val dev = caps(0x2DC8, *listOf(AXIS_RX, AXIS_RY, AXIS_Z, AXIS_RZ).map {
            AxisRangeInfo(it, InputDevice.SOURCE_JOYSTICK, if (it == AXIS_Z || it == AXIS_RZ) -1f else 0f, 1f)
        }.toTypedArray())
        val auto = DeviceAutoProfileMatcher.match(dev)
        val manual = auto.profile.copy(axes = AxisMappingConfig(
            rightX = AxisBinding(AXIS_RX, invert = true), rightY = AxisBinding(AXIS_RY),
            leftTrigger = AxisBinding(AXIS_Z), rightTrigger = AxisBinding(AXIS_RZ)))
        val resolved = AxisNormalizerEngine.resolveAxes(dev, auto.controllerProfile, manual)
        assertEquals(AXIS_RX, resolved.rightX?.axis)
        assertTrue(resolved.rightX!!.invert)
        assertEquals(AXIS_Z, resolved.leftTriggerCandidates.single().axis)
    }

    private val models = mapOf(
        0x045E to "Xbox Wireless Controller", 0x054C to "DualSense",
        0x2DC8 to "8BitDo Ultimate", 0x2E24 to "Flydigi Vader 4",
        0x3537 to "GameSir Cyclone", 0x20BC to "BETOP", 0x9999 to "Generic HID",
    )
    private val signed = EvdevAxisRange(-32768, 32767)
    private val trigger = EvdevAxisRange(0, 255)

    private fun descriptor(vid: Int, ranges: Map<String, EvdevAxisRange>): EvdevDeviceDescriptor {
        val name = models.getValue(vid)
        val pid = when (vid) { 0x045E -> 0x0B13; 0x054C -> 0x0CE6; else -> 1 }
        return EvdevDeviceDescriptor("/dev/input/event1", "0003", vid, pid, name, ControllerTransport.USB,
            ControllerDeviceRegistry.resolve(vid, pid, name), true, ranges)
    }

    private fun caps(vid: Int, vararg ranges: AxisRangeInfo) = DeviceCapabilities(
        deviceId = 1, name = models.getValue(vid), vendorId = vid, productId = 1,
        sources = InputDevice.SOURCE_GAMEPAD or InputDevice.SOURCE_JOYSTICK,
        hasGamepadKeys = true, hasJoystickAxes = true, motionRanges = ranges.toList(),
    )

    @Test fun pairedAxesRouteSticksAndTriggersOnBothBackends() {
        for (vid in models.keys) for (rxStick in listOf(true, false)) {
            val rx = if (rxStick) signed else trigger
            val z = if (rxStick) trigger else signed
            val desc = descriptor(vid, mapOf("ABS_RX" to rx, "ABS_RY" to rx, "ABS_Z" to z, "ABS_RZ" to z))
            val parser = EvdevLineParser(desc, true) { 100L }
            val events = mutableListOf<EvdevNormalizedEvent>()
            fun send(type: Int, code: Int, value: Int) =
                assertTrue(parser.parseRawEvent(type, code, value) { events.add(it) })
            send(3, if (rxStick) 3 else 2, -32768)
            send(3, if (rxStick) 4 else 5, 32767)
            send(3, if (rxStick) 2 else 3, 255)
            send(3, if (rxStick) 5 else 4, 0)
            send(0, 0, 0)
            assertEquals(models[vid], listOf(
                EvdevNormalizedEvent.RightStick(-1f, 1f, 100L),
                EvdevNormalizedEvent.TriggerChange(true, 1f, 100L),
                EvdevNormalizedEvent.TriggerChange(false, 0f, 100L),
            ), events)

            fun range(id: Int, r: EvdevAxisRange) = AxisRangeInfo(id, InputDevice.SOURCE_JOYSTICK, r.min.toFloat(), r.max.toFloat())
            val device = caps(vid, range(AXIS_RX, rx), range(AXIS_RY, rx), range(AXIS_Z, z), range(AXIS_RZ, z))
            val auto = DeviceAutoProfileMatcher.match(device)
            val axes = AxisNormalizerEngine.resolveAxes(device, auto.controllerProfile)
            assertEquals(if (rxStick) AXIS_RX else AXIS_Z, axes.rightX?.axis)
            assertEquals(if (rxStick) AXIS_RY else AXIS_RZ, auto.profile.axes.rightY?.axis)
            assertEquals(if (rxStick) AXIS_Z else AXIS_RX, axes.leftTriggerCandidates.single().axis)
            assertEquals(if (rxStick) AXIS_RZ else AXIS_RY, auto.profile.axes.rightTrigger?.axis)
        }
    }

    @Test fun unsignedHighResolutionSticksUseTheSameRangeAsLeftStick() {
        val stick = EvdevAxisRange(0, 65535)
        val desc = descriptor(0x2DC8, mapOf(
            "ABS_X" to stick, "ABS_Y" to stick, "ABS_RX" to stick, "ABS_RY" to stick,
            "ABS_Z" to trigger, "ABS_RZ" to trigger,
        ))
        val parser = EvdevLineParser(desc, true) { 5L }
        val events = mutableListOf<EvdevNormalizedEvent>()
        for (line in listOf("EV_ABS ABS_RX 0000ffff", "EV_ABS ABS_RZ 000000ff", "EV_SYN SYN_REPORT 00000000")) {
            assertTrue(parser.parse(line) { events.add(it) })
        }
        assertEquals(listOf(EvdevNormalizedEvent.RightStick(1f, 0f, 5L),
            EvdevNormalizedEvent.TriggerChange(false, 1f, 5L)), events)
    }

    @Test fun hardwareNoiseFloorPreservesAnglesAndHistory() {
        val range = EvdevAxisRange(-1000, 1000, 120)
        val parser = EvdevLineParser(descriptor(0x054C, mapOf("ABS_X" to range, "ABS_Y" to range)), true) { 1L }
        val received = mutableListOf<EvdevNormalizedEvent.LeftStick>()
        val device = caps(0x054C, *listOf(AXIS_X, AXIS_Y).map {
            AxisRangeInfo(it, InputDevice.SOURCE_JOYSTICK, -1000f, 1000f, 120f)
        }.toTypedArray())
        val normalizer = InputNormalizer()
        normalizer.registerOrUpdateDevice(device)
        val frames = listOf(70 to 70, 100 to 200, 0 to 0).mapIndexed { i, (x,y) ->
            for ((type, code, value) in listOf(Triple(3, 0, x), Triple(3, 1, y), Triple(0, 0, 0))) {
                parser.parseRawEvent(type, code, value) { received.add(it as EvdevNormalizedEvent.LeftStick) }
            }
            AxisSampleFrame.of(100L + i, AXIS_X to x.toFloat(), AXIS_Y to y.toFloat())
        }
        val batch = RawInputEvent.RawMotionEvent(deviceId = 1, deviceSignature = device.deviceSignature,
            source = InputDevice.SOURCE_JOYSTICK, eventTimeMs = 102L, samples = frames)
        val result = normalizer.process(batch)
        assertEquals(3, result.processedSamples)
        assertEquals(0, normalizer.process(batch).processedSamples)
        val sticks = result.events.filterIsInstance<NormalizedInputEvent.StickEvent>()
        assertEquals(listOf(0f to 0f, 0.1f to 0.2f, 0f to 0f), received.map { it.x to it.y })
        assertEquals(received.map { it.x to it.y }, sticks.map { it.rawX to it.rawY })
    }

    @Test fun rateCountsSynReportsNotAxisOrButtonEvents() {
        for (hz in listOf(125, 250, 500, 1000)) {
            var now = 0L
            val rate = ReportRate()
            val parser = EvdevLineParser(descriptor(0x045E, mapOf("ABS_X" to signed, "ABS_Y" to signed)),
                true, reportRate = rate) { now }
            var sticks = 0
            val keys = mutableListOf<Boolean>()
            fun feed(type: Int, code: Int, value: Int) = assertTrue(parser.parseRawEvent(type, code, value) {
                when (it) {
                    is EvdevNormalizedEvent.LeftStick -> sticks++
                    is EvdevNormalizedEvent.ButtonChange -> keys.add(it.down)
                    else -> fail()
                }
                true
            })
            for (i in 0..hz) {
                now = i * 1000L / hz
                feed(3, 0, i)
                feed(3, 1, -i)
                if (i in 1..3) feed(1, 0x130, i % 3)
                feed(0, 0, 0)
            }
            assertEquals(hz + 1, sticks)
            assertEquals(listOf(true, false), keys)
            assertEquals(hz, rate.current(now))
            assertEquals(0, rate.current(now + 300))
        }
    }

    @Test fun unsignedEvidenceRecomputesBothComponentsBeforeSyn() {
        val parser = EvdevLineParser(descriptor(0x9999, emptyMap()), true) { 200L }
        val events = mutableListOf<EvdevNormalizedEvent>()
        for (line in listOf("EV_ABS ABS_X 00007fff", "EV_ABS ABS_Y 00008000", "EV_SYN SYN_REPORT 00000000")) {
            assertTrue(parser.parse(line) { events.add(it) })
        }
        val sample = events.single() as EvdevNormalizedEvent.LeftStick
        assertEquals(0f, sample.x, 0.001f)
        assertEquals(0f, sample.y, 0.001f)
    }

    @Test fun invalidRangeFallsBackToPeerAndMissingMetadataCanUpgrade() {
        val parser = EvdevLineParser(descriptor(0x054C, mapOf(
            "ABS_X" to EvdevAxisRange(0, 0), "ABS_Y" to EvdevAxisRange(0, 65535),
        ))) { 1L }
        val samples = mutableListOf<Float>()
        fun read(p: EvdevLineParser, value: Int) {
            p.parseRawEvent(3, 0, value) { samples.add((it as EvdevNormalizedEvent.LeftStick).x) }
        }
        read(parser, 32767)
        read(parser, 65535)
        val missing = EvdevLineParser(descriptor(0x9999, emptyMap())) { 1L }
        read(missing, 128)
        read(missing, -32768)
        read(missing, 32767)
        assertArrayEquals(floatArrayOf(0f, 1f, 0f, -1f, 1f), samples.toFloatArray(), 0.005f)
    }
}
