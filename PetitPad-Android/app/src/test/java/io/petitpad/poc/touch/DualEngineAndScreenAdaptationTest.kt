package io.petitpad.poc.touch

import android.view.KeyEvent
import io.petitpad.poc.backend.EvdevNormalizedEvent
import io.petitpad.poc.backend.GamepadTargetSpec
import io.petitpad.poc.backend.PadProbeService
import io.petitpad.poc.controller.ControllerHaptics
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.controller.HapticsConfig
import io.petitpad.poc.controller.HapticsEventKind
import io.petitpad.poc.controller.HapticsOutcome
import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.mapping.GameMappingRuntime
import io.petitpad.poc.mapping.GameRuntimeConfig
import io.petitpad.poc.profile.AnchoredPoint
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.PlanetAnchorLayout
import io.petitpad.poc.profile.ProfileCodec
import io.petitpad.poc.profile.ScreenCoordMapper
import io.petitpad.poc.profile.ScreenLayoutProfile
import io.petitpad.poc.profile.UiAnchor
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DualEngineAndScreenAdaptationTest {

    // ---- 18.1 Dual-Engine Selection, Switching & Strict Mutual Exclusion ----

    @Test
    fun autoSelectionFollowsApiLevelAndRealCapabilitiesAndPreventsDualOutput() {
        val mgr = TouchEngineManager()

        // Android 14+ with Accessibility connected -> selects Accessibility without needing ADB
        val cap14A11y = EngineCapabilitySnapshot(
            apiLevel = 34,
            accessibilityServiceConnected = true,
            accessibilityJoystickCapable = true,
            accessibilityGestureCapable = true,
            wirelessAdbReady = false,
            shizukuReady = false,
        )
        val res14 = mgr.resolve(cap14A11y, EnginePreference.AUTO)
        assertEquals(ActiveEngineKind.ACCESSIBILITY, res14.selectedEngine)
        assertTrue(res14.readyToRun)

        for (preference in EnginePreference.entries) {
            val old = mgr.resolve(cap14A11y.copy(apiLevel = 33, wirelessAdbReady = true), preference)
            assertEquals(ActiveEngineKind.NONE, old.selectedEngine)
            assertFalse(old.readyToRun)
        }
        for (api in 34..37) {
            val missingAxes = cap14A11y.copy(apiLevel = api, accessibilityJoystickCapable = false)
            assertFalse(mgr.resolve(missingAxes, EnginePreference.ACCESSIBILITY).readyToRun)
            assertTrue(mgr.resolve(missingAxes, EnginePreference.AUTO).needsWirelessActivation)
            val fallback = mgr.resolve(missingAxes.copy(wirelessAdbReady = true), EnginePreference.AUTO)
            assertTrue(fallback.readyToRun)
            assertEquals(ActiveEngineKind.WIRELESS_ADB, fallback.selectedEngine)
        }

        // Strict mutual exclusion across repeated switches: old engine MUST stop before new starts
        var a11yRunning = false
        var adbRunning = false
        var a11yStopCalls = 0
        var adbStopCalls = 0
        val bothCap = cap14A11y.copy(wirelessAdbReady = true)

        assertTrue(
            mgr.activateEngine(
                ActiveEngineKind.ACCESSIBILITY,
                bothCap,
                startNewEngine = {
                    assertFalse("ADB engine must be stopped before Accessibility starts", adbRunning)
                    a11yRunning = true
                    true
                },
                stopNewEngine = { a11yRunning = false; a11yStopCalls++; true },
            ),
        )
        assertEquals(ActiveEngineKind.ACCESSIBILITY, mgr.state.value.activeEngine)
        assertTrue(a11yRunning && !adbRunning)

        // Switch to Wireless ADB -> Accessibility torn down BEFORE ADB starts
        assertTrue(
            mgr.activateEngine(
                ActiveEngineKind.WIRELESS_ADB,
                bothCap,
                startNewEngine = {
                    assertFalse("Accessibility must be stopped before ADB starts", a11yRunning)
                    adbRunning = true
                    true
                },
                stopNewEngine = { adbRunning = false; adbStopCalls++; true },
            ),
        )
        assertEquals(ActiveEngineKind.WIRELESS_ADB, mgr.state.value.activeEngine)
        assertEquals(1, a11yStopCalls)
        assertTrue(adbRunning && !a11yRunning)

        // Clean stop leaves zero running engines
        mgr.stopActiveEngine()
        assertEquals(ActiveEngineKind.NONE, mgr.state.value.activeEngine)
        assertEquals(1, adbStopCalls)
        assertFalse(a11yRunning || adbRunning)
    }

    // ---- 18.2 Single-Stream Accessibility Multi-Touch Gesture Regression ----

    private data class FakeStroke(
        val id: Int,
        val startX: Float,
        val startY: Float,
        val endX: Float,
        val endY: Float,
        val durationMs: Long,
        val willContinue: Boolean,
        val parentId: Int?,
    )

    private class FakeGestureBridge : GestureStrokeBridge<FakeStroke> {
        private var nextId = 1
        val dispatchedBatches = mutableListOf<List<FakeStroke>>()
        var pendingCallback: ((Boolean) -> Unit)? = null
        var concurrentDispatchDetected = false

        override fun createStroke(
            startX: Float, startY: Float, endX: Float, endY: Float, durationMs: Long, willContinue: Boolean,
        ): FakeStroke = FakeStroke(nextId++, startX, startY, endX, endY, durationMs, willContinue, parentId = null)

        override fun continueStroke(
            prev: FakeStroke, startX: Float, startY: Float, endX: Float, endY: Float, durationMs: Long, willContinue: Boolean,
        ): FakeStroke {
            // Assert exact trajectory continuity (Section 5.4)
            assertEquals("Continuation startX must match previous endX", prev.endX, startX, 0.001f)
            assertEquals("Continuation startY must match previous endY", prev.endY, startY, 0.001f)
            return FakeStroke(nextId++, startX, startY, endX, endY, durationMs, willContinue, parentId = prev.id)
        }

        override fun dispatch(strokes: List<FakeStroke>, onResult: (Boolean) -> Unit): Boolean {
            if (pendingCallback != null) concurrentDispatchDetected = true
            dispatchedBatches.add(strokes)
            pendingCallback = onResult
            return true
        }

        fun completeCurrent(completed: Boolean = true) {
            val cb = pendingCallback ?: return
            pendingCallback = null
            cb(completed)
        }
    }

    @Test
    fun accessibilityGestureSchedulerMaintainsContinuityMultiTouchAndCleanCancelRecovery() {
        val bridge = FakeGestureBridge()
        val scheduler = AccessibilityGestureScheduler(bridge, segmentMs = 24L)

        // 1) Start Left Stick movement -> dispatches 1 continuing stroke
        scheduler.setContact(slotId = 0, x = 360f, y = 810f, pressed = true)
        assertEquals(1, bridge.dispatchedBatches.size)
        assertTrue(bridge.dispatchedBatches.last().single().willContinue)

        // 2) While in-flight, move Left Stick + add Right Camera + add Tool hold -> MUST NOT overlap dispatch!
        scheduler.setContact(slotId = 0, x = 440f, y = 780f, pressed = true)
        scheduler.setContact(slotId = 1, x = 1500f, y = 540f, pressed = true)
        scheduler.setContact(slotId = 2, x = 2100f, y = 760f, pressed = true)
        assertFalse("Must never dispatch overlapping gestures concurrently", bridge.concurrentDispatchDetected)
        assertEquals(1, bridge.dispatchedBatches.size)

        // 3) Complete batch 1 -> batch 2 combines ALL 3 contacts (continuing slot 0 + new slots 1 & 2)!
        bridge.completeCurrent(true)
        assertEquals(2, bridge.dispatchedBatches.size)
        val batch2 = bridge.dispatchedBatches[1]
        assertEquals(3, batch2.size)
        assertTrue(batch2.all { it.willContinue })
        // Slot 0 continued from (360, 810) -> (440, 780)
        assertEquals(360f, batch2[0].startX, 0.01f)
        assertEquals(440f, batch2[0].endX, 0.01f)

        // 4) Release ONLY tool (slot 2) while moving left stick & panning camera
        scheduler.setContact(slotId = 2, x = 2100f, y = 760f, pressed = false)
        scheduler.setContact(slotId = 1, x = 1620f, y = 540f, pressed = true)
        bridge.completeCurrent(true)
        val batch3 = bridge.dispatchedBatches[2]
        assertEquals(3, batch3.size)
        assertTrue("Left stick stays open", batch3[0].willContinue)
        assertTrue("Right camera stays open", batch3[1].willContinue)
        assertFalse("Released tool finishes cleanly", batch3[2].willContinue)

        // 5) Simulate system gesture cancel + stale callback safety
        val staleCb = bridge.pendingCallback
        scheduler.cancelAll()
        assertEquals(0, scheduler.activeSlotCount)
        assertEquals(0, scheduler.openStrokeCount)
        assertFalse(scheduler.isInFlight)
        // Stale callback from previous generation must be ignored without throwing or resurrecting strokes
        staleCb?.invoke(true)
        assertEquals(0, scheduler.openStrokeCount)
    }

    // ---- 18.3 All 13 Phone & Tablet Screen Resolutions + Anchors + Circular Joystick ----

    @Test
    fun anchorScreenAdapterCoversAllThirteenPhoneAndTabletResolutions() {
        val resolutions = listOf(
            Triple(1280, 720, ScreenLayoutProfile.STANDARD_PHONE),
            Triple(1920, 1080, ScreenLayoutProfile.STANDARD_PHONE),
            Triple(2160, 1080, ScreenLayoutProfile.FULLSCREEN_PHONE),
            Triple(2340, 1080, ScreenLayoutProfile.FULLSCREEN_PHONE),
            Triple(2400, 1080, ScreenLayoutProfile.FULLSCREEN_PHONE),
            Triple(2408, 1080, ScreenLayoutProfile.FULLSCREEN_PHONE),
            Triple(2460, 1080, ScreenLayoutProfile.ULTRAWIDE_PHONE),
            Triple(2640, 1200, ScreenLayoutProfile.FULLSCREEN_PHONE),
            Triple(2800, 1260, ScreenLayoutProfile.FULLSCREEN_PHONE),
            Triple(3200, 1440, ScreenLayoutProfile.FULLSCREEN_PHONE),
            Triple(2560, 1600, ScreenLayoutProfile.TABLET),
            Triple(2880, 1800, ScreenLayoutProfile.TABLET),
            Triple(2048, 1536, ScreenLayoutProfile.TABLET),
        )
        val anchors = listOf(
            PlanetAnchorLayout.LEFT_STICK,
            PlanetAnchorLayout.USE_TOOL,
            PlanetAnchorLayout.INTERACT,
            PlanetAnchorLayout.SPRINT,
            PlanetAnchorLayout.TOOL_WHEEL,
            PlanetAnchorLayout.BAG,
            PlanetAnchorLayout.MAP,
            PlanetAnchorLayout.CAMERA_BTN,
            PlanetAnchorLayout.TASK_BUILD,
            PlanetAnchorLayout.TOP_LEFT_MENU,
        )

        for ((w, h, expectedProfile) in resolutions) {
            for (rotation in listOf(1, 3)) {
                val cutoutL = if (rotation == 1 && expectedProfile != ScreenLayoutProfile.TABLET) 72 else 0
                val cutoutR = if (rotation == 3 && expectedProfile != ScreenLayoutProfile.TABLET) 72 else 0
                val navBottom = 24
                val rect = ScreenCoordMapper.computeContentRect(
                    displayWidth = w,
                    displayHeight = h,
                    insetLeft = cutoutL,
                    insetTop = 0,
                    insetRight = cutoutR,
                    insetBottom = navBottom,
                    rotation = rotation,
                )
                assertEquals("Layout mismatch for ${w}x$h", expectedProfile, ScreenCoordMapper.detectLayoutProfile(rect))

                for (ap in anchors) {
                    val p = ScreenCoordMapper.resolveAnchored(ap, rect)
                    assertTrue("x out of bounds for ${w}x$h: ${p.x}", p.x in rect.left..rect.right)
                    assertTrue("y out of bounds for ${w}x$h: ${p.y}", p.y in rect.top..rect.bottom)
                }

                // Left stick stays in bottom-left quadrant; tool button in bottom-right quadrant
                val ls = ScreenCoordMapper.resolveAnchored(PlanetAnchorLayout.LEFT_STICK, rect)
                val tool = ScreenCoordMapper.resolveAnchored(PlanetAnchorLayout.USE_TOOL, rect)
                assertTrue("Left stick must be in left half for ${w}x$h", ls.x < rect.left + rect.width * 0.45f)
                assertTrue("Left stick must be in lower half for ${w}x$h", ls.y > rect.top + rect.height * 0.50f)
                assertTrue("Tool button must be in right half for ${w}x$h", tool.x > rect.left + rect.width * 0.55f)
                assertTrue("Tool button must be in lower half for ${w}x$h", tool.y > rect.top + rect.height * 0.50f)

                // Camera safe bounds strictly inside valid game area
                val cam = ScreenCoordMapper.cameraSafeBounds(rect)
                assertTrue(cam.left >= rect.left && cam.right <= rect.right)
                assertTrue(cam.top >= rect.top && cam.bottom <= rect.bottom)

                // Circular joystick radius stays positive and bounded
                val r = ScreenCoordMapper.circularStickRadiusPx(rect, 0.13f)
                assertTrue(r >= 24f && r < minOf(rect.width, rect.height) * 0.4f)
            }
        }

        // Calibration offset shifts resolved coordinate deterministically
        val r2400 = ContentRect(0f, 0f, 2400f, 1080f)
        val base = ScreenCoordMapper.resolveAnchored(AnchoredPoint(UiAnchor.CENTER, 0f, 0f), r2400)
        val shifted = ScreenCoordMapper.resolveAnchored(AnchoredPoint(UiAnchor.CENTER, 0f, 0f, calibrationDx = 50f, calibrationDy = -30f), r2400)
        assertEquals(base.x + 50f, shifted.x, 0.01f)
        assertEquals(base.y - 30f, shifted.y, 0.01f)
    }

    // ---- 18.2 Menu Virtual Cursor (R3) + Controller Haptics + Android KeyCode Mapping ----

    @Test
    fun menuVirtualCursorReleasesGameplayContactsMovesClicksSwipesAndExits() {
        var now = 100L
        val frames = mutableListOf<Frame>()
        val hapticsFired = mutableListOf<HapticsEventKind>()
        val rect = ContentRect(0f, 0f, 2400f, 1080f)
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(GameProfile.planet(), GamepadTargetSpec()),
            initialRect = rect,
            clockMs = { now },
            emitKey = { _, _ -> true },
            emitTouchFrame = { frames.add(it); true },
            onHaptics = { hapticsFired.add(it) },
        )

        // Start walking before toggling cursor
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(0.8f, 0f, now)))
        assertEquals(1, runtime.activeTouchCount)

        // Press R3 -> enters cursor mode & immediately cancels active movement contact
        now += 20L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.R3, true, now)))
        assertTrue(runtime.menuCursorActive)
        assertEquals(0, runtime.activeTouchCount)
        assertEquals(1200f, runtime.menuCursorX, 1f)
        assertEquals(540f, runtime.menuCursorY, 1f)

        // Move cursor right via left stick + tick
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(1f, 0f, now)))
        now += 40L
        assertTrue(runtime.tick(now))
        assertTrue("Cursor should move right", runtime.menuCursorX > 1200f)

        // Press A/SOUTH -> taps current cursor position
        frames.clear()
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, now)))
        assertEquals(listOf(Phase.DOWN, Phase.UP), frames.map { it.phase })
        assertEquals(runtime.menuCursorX, frames.first().contacts.single().position.x, 1f)
        assertTrue(HapticsEventKind.CONFIRM in hapticsFired)

        // Push right stick down -> emits swipe (DOWN -> MOVE -> UP)
        frames.clear()
        now += 300L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(0f, 0.9f, now)))
        assertEquals(listOf(Phase.DOWN, Phase.MOVE, Phase.UP), frames.map { it.phase })

        // Press B/EAST -> exits cursor mode cleanly
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.EAST, true, now + 20L)))
        assertFalse(runtime.menuCursorActive)
        assertEquals(0, runtime.activeTouchCount)
    }

    @Test
    fun controllerHapticsNeverImpersonatesPhoneVibratorAndThrottlesAndPersistsConfig() {
        var clock = 1000L
        val haptics = ControllerHaptics(clockMs = { clock })
        // Null controller device MUST return UNAVAILABLE_NO_CONTROLLER_VIBRATOR (never phone fallback)
        assertEquals(
            HapticsOutcome.UNAVAILABLE_NO_CONTROLLER_VIBRATOR,
            haptics.trigger(device = null, kind = HapticsEventKind.TOOL, config = HapticsConfig(enabled = true)),
        )
        assertEquals(
            HapticsOutcome.DISABLED,
            haptics.trigger(device = null, kind = HapticsEventKind.BUTTON, config = HapticsConfig(enabled = false)),
        )
        // Cooldown throttling prevents long-press repeat rumble spam
        assertFalse(haptics.shouldThrottleForTest(1000L, 85L))
        assertTrue(haptics.shouldThrottleForTest(1040L, 85L))
        assertFalse(haptics.shouldThrottleForTest(1100L, 85L))

        // ProfileCodec preserves hapticsEnabled & hapticsIntensity
        val profile = GameProfile.planet().copy(
            tuning = GameProfile.planet().tuning.copy(hapticsEnabled = false, hapticsIntensity = 0.42f),
        )
        val (decoded, _) = ProfileCodec.decodeWithSchema(ProfileCodec.encode(profile))
        assertFalse(decoded.tuning.hapticsEnabled)
        assertEquals(0.42f, decoded.tuning.hapticsIntensity, 0.001f)

        // Verify Nintendo vs Xbox/PS Android KeyEvent mapping
        assertEquals(GamepadButton.SOUTH, PadProbeService.mapAndroidKeyCode(KeyEvent.KEYCODE_BUTTON_A, swapNintendo = false))
        assertEquals(GamepadButton.EAST, PadProbeService.mapAndroidKeyCode(KeyEvent.KEYCODE_BUTTON_A, swapNintendo = true))
        assertEquals(GamepadButton.R3, PadProbeService.mapAndroidKeyCode(KeyEvent.KEYCODE_BUTTON_THUMBR, swapNintendo = false))
    }
}
