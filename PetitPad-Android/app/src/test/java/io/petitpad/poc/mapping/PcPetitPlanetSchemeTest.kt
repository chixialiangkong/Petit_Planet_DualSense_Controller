package io.petitpad.poc.mapping

import android.view.KeyEvent.KEYCODE_1
import android.view.KeyEvent.KEYCODE_2
import android.view.KeyEvent.KEYCODE_3
import android.view.KeyEvent.KEYCODE_4
import android.view.KeyEvent.KEYCODE_C
import android.view.KeyEvent.KEYCODE_CTRL_LEFT
import android.view.KeyEvent.KEYCODE_E
import android.view.KeyEvent.KEYCODE_ENTER
import android.view.KeyEvent.KEYCODE_ESCAPE
import android.view.KeyEvent.KEYCODE_F
import android.view.KeyEvent.KEYCODE_F2
import android.view.KeyEvent.KEYCODE_F3
import android.view.KeyEvent.KEYCODE_G
import android.view.KeyEvent.KEYCODE_J
import android.view.KeyEvent.KEYCODE_K
import android.view.KeyEvent.KEYCODE_L
import android.view.KeyEvent.KEYCODE_M
import android.view.KeyEvent.KEYCODE_Q
import android.view.KeyEvent.KEYCODE_R
import android.view.KeyEvent.KEYCODE_SHIFT_LEFT
import android.view.KeyEvent.KEYCODE_SPACE
import android.view.KeyEvent.KEYCODE_T
import android.view.KeyEvent.KEYCODE_TAB
import android.view.KeyEvent.KEYCODE_W
import android.view.KeyEvent.KEYCODE_X
import android.view.KeyEvent.KEYCODE_Z
import io.petitpad.poc.backend.EvdevLineParser
import io.petitpad.poc.backend.EvdevNormalizedEvent
import io.petitpad.poc.backend.GamepadEvdevIdentity
import io.petitpad.poc.backend.GamepadTargetSpec
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.controller.GamepadButton.*
import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.MappingTuning
import io.petitpad.poc.profile.PadBindings
import io.petitpad.poc.profile.PadButton
import io.petitpad.poc.profile.PadTouch
import io.petitpad.poc.profile.ProfileCodec
import java.io.BufferedReader
import java.io.StringReader
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PcPetitPlanetSchemeTest {

    private val rect = ContentRect(0f, 0f, 2400f, 1080f, 1)

    @Test
    fun catalogHasAllCoreMenuAndBuildActionsAndToolGroups() {
        assertTrue(PcPetitPlanetCatalog.ACTIONS.size >= 36)
        assertEquals(3, PcPetitPlanetCatalog.BUILD_TOOL_GROUPS.size)

        // Normal bindings do not activate build-only tools
        val normal = PcPetitPlanetCatalog.effectiveBindings(buildMode = false, toolGroup = 0)
        assertTrue(normal["build_toggle"]!!.isNotEmpty())
        assertTrue(normal["build_tool_1"]!!.isEmpty())
        assertTrue(normal["map"]!!.isNotEmpty())

        // Build mode activates only the selected tool group and yields conflicting normal actions
        val road = PcPetitPlanetCatalog.effectiveBindings(buildMode = true, toolGroup = 0)
        assertTrue(road["build_tool_1"]!!.isNotEmpty())
        assertTrue(road["build_river_1"]!!.isEmpty())
        assertTrue(road["build_hill_1"]!!.isEmpty())
        assertTrue(road["map"]!!.isEmpty())
        assertTrue(road["bag"]!!.isEmpty())
        assertTrue(road["star_sea"]!!.isEmpty())

        val river = PcPetitPlanetCatalog.effectiveBindings(buildMode = true, toolGroup = 1)
        assertTrue(river["build_tool_1"]!!.isEmpty())
        assertTrue(river["build_river_1"]!!.isNotEmpty())
        assertTrue(river["build_hill_1"]!!.isEmpty())

        val hill = PcPetitPlanetCatalog.effectiveBindings(buildMode = true, toolGroup = 2)
        assertTrue(hill["build_tool_1"]!!.isEmpty())
        assertTrue(hill["build_river_1"]!!.isEmpty())
        assertTrue(hill["build_hill_1"]!!.isNotEmpty())
    }

    @Test
    fun chordResolverAntiMisfireWhenModifierReleasedBeforePrimary() {
        val resolver = PcChordResolver()
        val bindings = PcPetitPlanetCatalog.effectiveBindings(buildMode = false)

        // Hold LB then press DPAD_UP -> starbay fires; neither sprint nor map fires even if LB released first!
        val f1 = resolver.step(setOf(LB), bindings, 100L)
        assertTrue(f1.tappedActions.isEmpty())
        assertTrue(f1.heldActions.isEmpty())

        val f2 = resolver.step(setOf(LB, DPAD_UP), bindings, 120L)
        assertEquals(setOf("starbay"), f2.tappedActions)
        assertTrue(f2.heldActions.isEmpty())

        // Release LB first -> sprint must NOT fire because LB was used as a modifier
        val f3 = resolver.step(setOf(DPAD_UP), bindings, 160L)
        assertTrue(f3.tappedActions.isEmpty())
        assertTrue(f3.heldActions.isEmpty())

        // Release DPAD_UP -> map must NOT fire because DPAD_UP was consumed by LB+UP
        val f4 = resolver.step(emptySet(), bindings, 200L)
        assertTrue(f4.tappedActions.isEmpty())
        assertTrue(f4.heldActions.isEmpty())
    }

    @Test
    fun rbPlusXOverridesLbPlusXWhenBothModifiersHeld() {
        val resolver = PcChordResolver()
        val bindings = PcPetitPlanetCatalog.effectiveBindings(buildMode = false)

        resolver.step(setOf(LB, RB), bindings, 100L)
        val f = resolver.step(setOf(LB, RB, WEST), bindings, 120L)
        assertTrue("bag" in f.tappedActions)
        assertFalse("dig_soil" in f.tappedActions)
    }

    @Test
    fun runtimePureKeyboardAllChordsDualPressesAndNormalActions() {
        var now = 100L
        val keys = mutableListOf<Pair<Int, Boolean>>()
        val touches = mutableListOf<Frame>()
        val cfg = GameRuntimeConfig(
            tuning = MappingTuning(pcSchemeEnabled = true, pcHybridTouch = false),
        )
        assertFalse(cfg.usesTouchOutput)

        val runtime = GameMappingRuntime(
            config = cfg,
            initialRect = rect,
            clockMs = { now },
            emitKey = { code, down -> keys.add(code to down); true },
            emitTouchFrame = { touches.add(it); true },
        )

        // A/SOUTH holds F + Space simultaneously
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(SOUTH, true, now)))
        assertFalse(runtime.needsTick) // non-LONG button needs zero timer ticks
        assertEquals(listOf(KEYCODE_F to true, KEYCODE_SPACE to true), keys)
        keys.clear()
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(SOUTH, false, now + 40)))
        assertEquals(listOf(KEYCODE_F to false, KEYCODE_SPACE to false), keys)
        keys.clear()

        // Short tap ↑ (<350ms) -> Map (M), no Q
        now = 200L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_UP, true, now)))
        assertTrue(runtime.needsTick)
        now = 350L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_UP, false, now)))
        assertFalse(runtime.needsTick)
        assertEquals(listOf(KEYCODE_M to true, KEYCODE_M to false), keys)
        keys.clear()

        // Long hold ↑ (>=350ms) -> Emote (Q), no M on release
        now = 500L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_UP, true, now)))
        assertTrue(runtime.needsTick)
        now = 860L
        assertTrue(runtime.tick(now))
        assertFalse(runtime.needsTick) // already activated; no wasted ticks
        assertEquals(listOf(KEYCODE_Q to true), keys)
        keys.clear()
        now = 900L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_UP, false, now)))
        assertEquals(listOf(KEYCODE_Q to false), keys)
        keys.clear()

        // LB short tap -> Left Shift (pure keyboard sprint)
        now = 1000L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(LB, true, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(LB, false, now + 60)))
        assertEquals(listOf(KEYCODE_SHIFT_LEFT to true, KEYCODE_SHIFT_LEFT to false), keys)
        keys.clear()

        // LB chords: LB+↑/↓/←/→ -> X/G/L/J; LB+Y -> Enter; LB+X/A/B -> 1/2/3
        val chordChecks = listOf(
            DPAD_UP to KEYCODE_X,
            DPAD_DOWN to KEYCODE_G,
            DPAD_LEFT to KEYCODE_L,
            DPAD_RIGHT to KEYCODE_J,
            NORTH to KEYCODE_ENTER,
            WEST to KEYCODE_1,
            SOUTH to KEYCODE_2,
            EAST to KEYCODE_3,
        )
        now = 1200L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(LB, true, now)))
        for ((btn, expectedKey) in chordChecks) {
            now += 30L
            assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(btn, true, now)))
            now += 20L
            assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(btn, false, now)))
            assertEquals(listOf(expectedKey to true, expectedKey to false), keys)
            keys.clear()
        }
        now += 20L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(LB, false, now)))
        assertTrue("Releasing LB after chords must not trigger sprint", keys.isEmpty())

        // RB short tap -> F3 (star_sea); RB long 350ms -> Left Ctrl (slow_walk)
        now = 2000L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(RB, true, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(RB, false, now + 100)))
        assertEquals(listOf(KEYCODE_F3 to true, KEYCODE_F3 to false), keys)
        keys.clear()

        now = 2300L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(RB, true, now)))
        assertTrue(runtime.tick(now + 360))
        assertEquals(listOf(KEYCODE_CTRL_LEFT to true), keys)
        keys.clear()
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(RB, false, now + 420)))
        assertEquals(listOf(KEYCODE_CTRL_LEFT to false), keys)
        keys.clear()

        // Start -> F2, Select -> R, Y -> K, D-pad Right -> C, LT -> Tab
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(START, true, 3000L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(START, false, 3020L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(SELECT, true, 3040L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(SELECT, false, 3060L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(NORTH, true, 3080L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(NORTH, false, 3100L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_RIGHT, true, 3120L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_RIGHT, false, 3140L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = true, value = 0.9f, timestampMs = 3160L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = true, value = 0.0f, timestampMs = 3200L)))
        assertEquals(
            listOf(
                KEYCODE_F2 to true, KEYCODE_F2 to false,
                KEYCODE_R to true, KEYCODE_R to false,
                KEYCODE_K to true, KEYCODE_K to false,
                KEYCODE_C to true, KEYCODE_C to false,
                KEYCODE_TAB to true, KEYCODE_TAB to false,
            ),
            keys,
        )
        assertTrue(touches.isEmpty())
        assertEquals(0, runtime.activeKeyCount)
    }

    @Test
    fun runtimeBuildModeLifecycleToolCyclingAndMultiKeyUndoRedo() {
        var now = 100L
        val keys = mutableListOf<Pair<Int, Boolean>>()
        val cfg = GameRuntimeConfig(
            tuning = MappingTuning(pcSchemeEnabled = true, pcHybridTouch = false),
        )
        val runtime = GameMappingRuntime(
            config = cfg,
            initialRect = rect,
            clockMs = { now },
            emitKey = { code, down -> keys.add(code to down); true },
            emitTouchFrame = { true },
        )

        // Short tap ← in normal mode -> T (precision_plant)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_LEFT, true, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_LEFT, false, now + 100)))
        assertFalse(runtime.buildMode)
        assertEquals(listOf(KEYCODE_T to true, KEYCODE_T to false), keys)
        keys.clear()

        // Hold ← for >=350ms -> enters Build Mode, holding longer does NOT double-toggle, release does NOT emit T!
        now = 500L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_LEFT, true, now)))
        assertTrue(runtime.needsTick)
        now = 860L
        assertTrue(runtime.tick(now))
        assertTrue(runtime.buildMode)
        // Extra tick while still holding ← must NOT toggle back off
        assertTrue(runtime.tick(900L))
        assertTrue(runtime.buildMode)
        // Releasing ← must NOT emit T
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_LEFT, false, 950L)))
        assertTrue(runtime.buildMode)
        assertTrue(keys.isEmpty())

        // In Build Mode:
        // ↑ tap -> 1, ↑ long 350ms -> E (rotate), ↓ -> 2, → -> 3, LB+↑ -> 4, Y -> F, X -> R
        now = 1000L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_UP, true, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_UP, false, now + 80)))
        assertEquals(listOf(KEYCODE_1 to true, KEYCODE_1 to false), keys)
        keys.clear()

        now = 1200L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_UP, true, now)))
        assertTrue(runtime.tick(now + 360))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_UP, false, now + 420)))
        assertEquals(listOf(KEYCODE_E to true, KEYCODE_E to false), keys)
        keys.clear()

        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_DOWN, true, 1700L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_DOWN, false, 1720L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_RIGHT, true, 1740L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_RIGHT, false, 1760L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(NORTH, true, 1780L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(NORTH, false, 1800L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(WEST, true, 1820L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(WEST, false, 1840L)))
        assertEquals(
            listOf(
                KEYCODE_2 to true, KEYCODE_2 to false,
                KEYCODE_3 to true, KEYCODE_3 to false,
                KEYCODE_F to true, KEYCODE_F to false,
                KEYCODE_R to true, KEYCODE_R to false,
            ),
            keys,
        )
        keys.clear()

        // LB+↑ -> 4 (move item)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(LB, true, 1900L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_UP, true, 1920L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_UP, false, 1940L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(LB, false, 1960L)))
        assertEquals(listOf(KEYCODE_4 to true, KEYCODE_4 to false), keys)
        keys.clear()

        // RB short tap cycles Build Mode tool group 0 -> 1 -> 2 -> 0 without emitting F3
        assertEquals(0, runtime.buildToolGroup)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(RB, true, 2000L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(RB, false, 2050L)))
        assertEquals(1, runtime.buildToolGroup)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(RB, true, 2100L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(RB, false, 2150L)))
        assertEquals(2, runtime.buildToolGroup)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(RB, true, 2200L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(RB, false, 2250L)))
        assertEquals(0, runtime.buildToolGroup)
        assertTrue(keys.isEmpty())

        // RB+LT -> Undo (Ctrl+Z) & RB+RT -> Redo (Ctrl+Shift+Z)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(RB, true, 2400L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = true, value = 0.9f, timestampMs = 2420L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = true, value = 0.0f, timestampMs = 2460L)))
        assertEquals(
            listOf(
                KEYCODE_CTRL_LEFT to true,
                KEYCODE_Z to true,
                KEYCODE_Z to false,
                KEYCODE_CTRL_LEFT to false,
            ),
            keys,
        )
        keys.clear()

        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 0.9f, timestampMs = 2500L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 0.0f, timestampMs = 2540L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(RB, false, 2560L)))
        assertEquals(
            listOf(
                KEYCODE_CTRL_LEFT to true,
                KEYCODE_SHIFT_LEFT to true,
                KEYCODE_Z to true,
                KEYCODE_Z to false,
                KEYCODE_SHIFT_LEFT to false,
                KEYCODE_CTRL_LEFT to false,
            ),
            keys,
        )
        keys.clear()

        // Hold ← 350ms again -> exits Build Mode cleanly
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_LEFT, true, 3000L)))
        assertTrue(runtime.tick(3360L))
        assertFalse(runtime.buildMode)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(DPAD_LEFT, false, 3400L)))
        assertTrue(keys.isEmpty())
        assertEquals(0, runtime.activeKeyCount)
    }

    @Test
    fun runtimeHybridModeSupportsSimultaneousMoveCameraAndTouchTool() {
        var now = 100L
        val keys = mutableListOf<Pair<Int, Boolean>>()
        val touches = mutableListOf<Frame>()
        val hybridProfile = GameProfile.planet().copy(
            analog = false,
            tuning = MappingTuning(pcSchemeEnabled = true, pcHybridTouch = true, pcFullTouch = false),
        )
        val cfg = GameRuntimeConfig.fromProfile(hybridProfile, GamepadTargetSpec())
        assertTrue(cfg.tuning.pcSchemeEnabled)
        assertTrue(cfg.tuning.pcHybridTouch)
        assertFalse(cfg.tuning.pcFullTouch)
        assertTrue(cfg.usesTouchOutput)

        val runtime = GameMappingRuntime(
            config = cfg,
            initialRect = rect,
            clockMs = { now },
            emitKey = { code, down -> keys.add(code to down); true },
            emitTouchFrame = { touches.add(it); true },
        )

        // Move forward with left stick (W) + pan right stick camera + hold RT (touch tool button) concurrently
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(0f, -1f, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(0.8f, 0f, now)))
        assertTrue(runtime.needsTick)
        now += 16L
        assertTrue(runtime.tick(now))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 0.9f, timestampMs = now)))
        assertEquals(2, runtime.activeTouchCount) // right camera + RT touch button
        assertTrue(keys.any { it == (KEYCODE_W to true) })

        // Disconnect / releaseAll clears EVERY key, touch pointer, and resets build state cleanly
        assertTrue(runtime.releaseAll())
        assertEquals(0, runtime.activeTouchCount)
        assertEquals(0, runtime.activeKeyCount)
        assertFalse(runtime.buildMode)
        assertEquals(Phase.CANCEL, touches.last().phase)
    }

    @Test
    fun runtimeFullTouchMobileModeZeroKeyEventsAndCustomCalibrationOverride() {
        var now = 100L
        val keys = mutableListOf<Pair<Int, Boolean>>()
        val touches = mutableListOf<Frame>()
        val customInteract = PadTouch.point(0.810f, 0.620f)
        val planet = GameProfile.planet().copy(
            buttons = PadBindings().assign(PadButton.CROSS, customInteract),
        )
        assertTrue(planet.analog)
        assertTrue(planet.tuning.pcFullTouch)
        assertEquals(0.16f, planet.centerX, 0.001f)
        assertEquals(0.74f, planet.centerY, 0.001f)

        val cfg = GameRuntimeConfig.fromProfile(planet, GamepadTargetSpec())
        val runtime = GameMappingRuntime(
            config = cfg,
            initialRect = rect,
            clockMs = { now },
            emitKey = { code, down -> keys.add(code to down); true },
            emitTouchFrame = { touches.add(it); true },
        )

        // 1) Left stick analog touch drag + 2) Right stick smooth camera + 3) A/SOUTH interact + 4) RT use_tool
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(0.8f, -0.4f, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(0.7f, 0.1f, now)))
        now += 16L
        assertTrue(runtime.tick(now))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(SOUTH, true, now)))
        // Verify custom calibrated coordinate for CROSS (0.810 * 2400 = 1944, 0.620 * 1080 = 669.6)
        val interactContact = touches.last().contacts.last()
        assertEquals(1944f, interactContact.position.x, 3f)
        assertEquals(669.6f, interactContact.position.y, 3f)

        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 0.9f, timestampMs = now)))
        assertEquals(4, runtime.activeTouchCount) // Left stick + right camera + A + RT
        assertTrue("Full-touch mobile mode must emit ZERO keyboard KeyEvents", keys.isEmpty())

        assertTrue(runtime.releaseAll())
        assertEquals(0, runtime.activeTouchCount)
        assertEquals(0, runtime.activeKeyCount)
    }

    @Test
    fun evdevHexAxisRangeParsingAndV15HeaderVerification() {
        val geteventInfo = """
            add device 1: /dev/input/event3
              bus:      0018
              vendor    0000
              product   0000
              name:     "goodix_ts"
              events:
                ABS (0003): 0035  : value 0, min 0, max 1439, fuzz 0, flat 0, resolution 0
                            0039  : value 0, min 0, max 65535, fuzz 0, flat 0, resolution 0
            add device 2: /dev/input/event7
              bus:      0005
              vendor    045e
              product   0b13
              name:     "Xbox Wireless Controller"
              events:
                KEY (0001): 0130  0131  0133  0134
                ABS (0003): 0000  : value 32768, min 0, max 65535, fuzz 255, flat 4095, resolution 0
                            0001  : value 32768, min 0, max 65535, fuzz 255, flat 4095, resolution 0
                            0002  : value 32768, min 0, max 65535, fuzz 255, flat 4095, resolution 0
                            0005  : value 32768, min 0, max 65535, fuzz 255, flat 4095, resolution 0
                            0009  : value 0, min 0, max 1023, fuzz 0, flat 0, resolution 0
                            000a  : value 0, min 0, max 1023, fuzz 0, flat 0, resolution 0
            add device 3: /dev/input/event9
              bus:      0005
              vendor    9999
              product   1234
              name:     "Generic BT Pad"
              events:
                KEY (0001): 0130  0131
                ABS (0003): 0000  : value 128, min 0, max 255, fuzz 0, flat 15, resolution 0
                            0001  : value 128, min 0, max 255, fuzz 0, flat 15, resolution 0
        """.trimIndent()

        val devices = GamepadEvdevIdentity.discoverAll(BufferedReader(StringReader(geteventInfo)))
        assertEquals(2, devices.size)
        val xbox = devices[0]
        assertEquals("/dev/input/event7", xbox.node)
        assertEquals(0, xbox.absRanges["ABS_X"]?.min)
        assertEquals(65535, xbox.absRanges["ABS_X"]?.max)
        assertEquals(1023, xbox.absRanges["ABS_BRAKE"]?.max)
        assertEquals(1023, xbox.absRanges["ABS_GAS"]?.max)

        // Verify Xbox resting value 0x8000 (32768) normalizes near 0.0 (NOT +1.0!)
        val parser = EvdevLineParser(xbox) { 100L }
        val emitted = mutableListOf<EvdevNormalizedEvent>()
        assertTrue(parser.parse("EV_ABS ABS_X 00008000") { emitted.add(it); true })
        val stick = emitted.single() as EvdevNormalizedEvent.LeftStick
        assertEquals(0f, stick.x, 0.01f)

        // Verify lightweight `getevent -v15 -l` header verification succeeds for generic HID without events block
        val generic = devices[1]
        val v15Header = """
            add device 1: /dev/input/event9
              bus:      0005
              vendor    9999
              product   1234
              name:     "Generic BT Pad"
        """.trimIndent().lines()
        val verify = GamepadEvdevIdentity()
        v15Header.forEach { verify.put(it) }
        assertTrue(verify.matchesExpectedHeader(generic))

        // Verify EV_SYN SYN_REPORT batches diagonal ABS_X + ABS_Y into ONE synchronized LeftStick frame
        val synEvents = mutableListOf<EvdevNormalizedEvent>()
        val synParser = EvdevLineParser(generic, syncOnSynReport = true) { 200L }
        assertTrue(synParser.parse("EV_ABS ABS_X 000000ff") { synEvents.add(it); true })
        assertTrue(synParser.parse("EV_ABS ABS_Y 00000000") { synEvents.add(it); true })
        assertTrue("Diagonal axes must wait for SYN_REPORT before emitting", synEvents.isEmpty())
        assertTrue(synParser.parse("EV_SYN SYN_REPORT 00000000") { synEvents.add(it); true })
        assertEquals(1, synEvents.size)
        val diag = synEvents.single() as EvdevNormalizedEvent.LeftStick
        assertEquals(1.0f, diag.x, 0.02f)
        assertEquals(-1.0f, diag.y, 0.02f)
        // SYN_DROPPED must return false so runtime cleanly releases & resyncs
        assertFalse(synParser.parse("EV_SYN SYN_DROPPED 00000000") { true })
    }

    @Test
    fun dispatcherTouchBackendSupportsMultiTouchAndCleanCancel() {
        var now = 10L
        val frames = mutableListOf<Frame>()
        val dispatcher = io.petitpad.poc.touch.TouchEventDispatcher(
            clockMs = { now += 4L; now },
            maxPointers = 10,
            emit = { frames.add(it); true },
        )
        val backend = io.petitpad.poc.touch.DispatcherTouchBackend(dispatcher)
        assertTrue(backend.isAvailable())
        assertTrue(backend.down(1, 300f, 700f))
        assertTrue(backend.down(2, 1800f, 600f))
        assertTrue(backend.move(1, 360f, 650f))
        assertEquals(2, dispatcher.activePointerCount)
        assertTrue(backend.up(2))
        assertEquals(1, dispatcher.activePointerCount)
        assertTrue(backend.cancelAll())
        assertEquals(0, dispatcher.activePointerCount)
        assertEquals(
            listOf(Phase.DOWN, Phase.JOIN, Phase.MOVE, Phase.LEAVE, Phase.CANCEL),
            frames.map { it.phase },
        )
    }

    @Test
    fun runtimeConfigAndProfileCodecRoundTripAndV1BackwardCompatibility() {
        val planet = GameProfile.planet()
        assertTrue(planet.tuning.pcSchemeEnabled)
        assertTrue(planet.tuning.pcHybridTouch)

        // ProfileCodec v2 round-trip preserves PC flags
        val encoded = ProfileCodec.encode(planet)
        val (decoded, schema) = ProfileCodec.decodeWithSchema(encoded)
        assertEquals(2, schema)
        assertTrue(decoded.tuning.pcSchemeEnabled)
        assertTrue(decoded.tuning.pcHybridTouch)

        // Legacy v1 profile (no tuning block) migrates with pcSchemeEnabled = false so old user configs stay untouched
        val v1Json = JSONObject(encoded).apply {
            put("schema", 1)
            remove("tuning")
        }.toString(2)
        val (migrated, oldSchema) = ProfileCodec.decodeWithSchema(v1Json)
        assertEquals(1, oldSchema)
        assertFalse(migrated.tuning.pcSchemeEnabled)

        // GameRuntimeConfig JSON round-trip preserves PC flags
        val runtimeCfg = GameRuntimeConfig.fromProfile(planet, GamepadTargetSpec(vendorId = 0x054C, productId = 0x0CE6))
        val parsed = GameRuntimeConfig.fromJson(runtimeCfg.toJson())
        assertEquals(runtimeCfg.tuning.pcSchemeEnabled, parsed.tuning.pcSchemeEnabled)
        assertEquals(runtimeCfg.tuning.pcHybridTouch, parsed.tuning.pcHybridTouch)
        assertTrue(parsed.usesTouchOutput)
    }
}
