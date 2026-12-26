package io.petitpad.poc.input

import io.petitpad.poc.backend.DualSenseIdentity
import org.junit.Assert.*
import org.junit.Test
import io.petitpad.poc.profile.PadBindings
import io.petitpad.poc.profile.PadButton

class DualSenseKeysTest {
    private val strokes = mutableListOf<Int>()
    private val keys = DualSenseKeys { code, down -> strokes.add(if (down) code else -code) }

    @Test fun stickDiagonalsHysteresisAndReversal() {
        for (value in listOf("80","55","50","58","60"))
            assertTrue(keys.accept("[ 1.23] EV_ABS ABS_Y 000000$value"))
        keys.accept("EV_ABS ABS_X 000000ff")
        keys.accept("EV_ABS ABS_X 00000000")
        keys.accept("EV_ABS ABS_Y 00000080")
        keys.accept("EV_ABS ABS_X 00000080")
        assertEquals(listOf(51,32,-32,29,-51,-29), strokes)
    }

    @Test fun repeatedButtonsAndMap() {
        for ((name, code) in mapOf("GAMEPAD" to 62, "SOUTH" to 62, "WEST" to 34,
            "EAST" to 111, "NORTH" to 46, "TL" to 59, "START" to 66)) {
            strokes.clear()
            for (value in listOf("DOWN","REPEAT","DOWN","UP","UP"))
                keys.accept("EV_KEY BTN_$name $value")
            assertEquals(listOf(code, -code), strokes)
        }
        strokes.clear()
        keys.accept("EV_ABS ABS_HAT0Y ffffffff")
        keys.accept("EV_ABS ABS_HAT0Y 00000000")
        assertEquals(listOf(41,-41), strokes)
    }

    @Test fun dpadAndTriggers() {
        for (axis in listOf("ABS_HAT0X", "ABS_HAT0Y")) {
            for (v in listOf("ffffffff", "00000001", "00000000")) keys.accept("EV_ABS $axis $v")
        }
        for (axis in listOf("ABS_Z", "ABS_RZ")) {
            for (v in listOf("40", "56", "44", "28", "00")) keys.accept("EV_ABS $axis 000000$v")
        }
        assertEquals(listOf(48,-48,31,-31,41,-41,54,-54,61,-61,33,-33), strokes)
    }

    @Test fun simultaneousDigitalAndAnalogTrigger() {
        keys.accept("EV_KEY BTN_TL2 DOWN")
        keys.accept("EV_ABS ABS_Z 000000ff")
        keys.accept("EV_KEY BTN_TL2 UP")
        assertEquals(listOf(61), strokes)
        keys.accept("EV_ABS ABS_Z 00000000")
        assertEquals(listOf(61,-61), strokes)
    }

    @Test fun userBindingsAllowSharingAndDisabling() {
        val custom = PadBindings().assign(PadButton.RS_UP, 34).assign(PadButton.CROSS, 0)
        val input = DualSenseKeys(custom) { code, down -> strokes.add(if (down) code else -code) }
        input.accept("EV_KEY BTN_GAMEPAD DOWN")
        input.accept("EV_KEY BTN_WEST DOWN")
        input.accept("EV_ABS ABS_RY 00000000")
        input.accept("EV_KEY BTN_WEST UP")
        assertEquals(listOf(34), strokes)
        input.accept("EV_ABS ABS_RY 00000080")
        assertEquals(listOf(34,-34), strokes)
        assertEquals(0, custom.wire()[PadButton.CROSS.ordinal])
    }

    @Test fun invalidStreamStopsWithoutMorePresses() {
        assertFalse(keys.accept("EV_SYN SYN_DROPPED 00000000"))
        assertFalse(keys.accept("EV_ABS ABS_X 00000100"))
        assertFalse(DualSenseKeys { _, _ -> false }.accept("EV_KEY BTN_EAST DOWN"))
        keys.accept("EV_KEY KEY_ENTER DOWN")
        keys.accept("EV_ABS ABS_RX 000000ff")
        assertTrue(strokes.isEmpty())
    }

    @Test fun discoveryRejectsOtherDevicesAndResetsOnNodeBoundary() {
        val metadata = """
            add device 1: /dev/input/event14
              bus:      0005
              vendor    054c
              product   0ce6
              name:     "DualSense Wireless Controller"
        """.trimIndent()
        fun find(text: String) = DualSenseIdentity.discover(text.reader().buffered())
        assertEquals("/dev/input/event14", find(metadata))
        assertNull(find(metadata.replace("0005","0003")))
        assertNull(find(metadata.replace("0ce6","0df2")))
        assertNull(find(metadata.replace("name:", "add device 2: /dev/input/event22\nname:")))
    }
}
