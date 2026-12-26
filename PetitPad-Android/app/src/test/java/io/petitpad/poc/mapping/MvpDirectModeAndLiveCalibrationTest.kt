package io.petitpad.poc.mapping

import io.petitpad.poc.backend.EvdevNormalizedEvent
import io.petitpad.poc.backend.GamepadTargetSpec
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.overlay.MvpCalibrationDefaults
import io.petitpad.poc.overlay.MvpCalibrationResult
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.PadButton
import io.petitpad.poc.profile.ProfileCodec
import kotlin.math.hypot
import io.petitpad.poc.profile.PadTouch
import io.petitpad.poc.overlay.completeCalibration
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Verifies the Minimal Viable Plan (MVP Direct-Pass Mode):
 * 1. Walk (Left Stick 360-deg) + Rotate Camera (Right Stick) + 6 core buttons work concurrently
 *    with ZERO chord delay, ZERO 350ms long-press wait, and ZERO build/menu mode traps.
 * 2. Live in-game drag calibration (`MvpCalibrationDefaults`) round-trips cleanly through
 *    `ProfileCodec` and `GameRuntimeConfig` JSON and hits the exact new coordinates immediately.
 * 3. Hot `updateContentRect` rotation updates coordinates cleanly without losing state.
 */
class MvpDirectModeAndLiveCalibrationTest {
    @Test
    fun previewMatchesActualDownAfterResizeAndEdgeClamp() {
        for (width in listOf(1920f, 2400f, 2560f)) {
            val screen = ContentRect(12f, 4f, width, 1080f, 1)
            for (profile in listOf(mvpProfile(), mvpProfile().copy(centerX = 0.05f, centerY = 0.95f, radius = 0.24f))) {
                val point = MvpCalibrationDefaults.extractFromProfile(profile, screen).first()
                val preview = MvpCalibrationDefaults.displayPoint(point, profile.radius, screen)
                val frames = mutableListOf<Frame>()
                val rt = GameMappingRuntime(
                    config = GameRuntimeConfig.fromProfile(profile, GamepadTargetSpec()),
                    initialRect = screen, clockMs = { 100L }, emitKey = { _, _ -> false },
                    emitTouchFrame = { frames.add(it); true }, supportsKeyEmission = false,
                )
                assertTrue(rt.onEvent(EvdevNormalizedEvent.LeftStick(1f, 0f, 100L)))
                val down = frames.first().contacts.single().position
                assertEquals(preview.x, down.x, 0.01f)
                assertEquals(preview.y, down.y, 0.01f)
            }
        }
    }

    @Test
    fun directModeLeavesStoredSchemeAndUnrelatedBackCoordinatesAlone() {
        val original = GameProfile()
        val direct = original.copy(tuning = original.tuning.copy(mvpDirectMode = true))
        assertEquals(0.16f, GameRuntimeConfig.fromProfile(direct, GamepadTargetSpec()).leftCenterU, 0f)
        assertEquals(original, direct.copy(tuning = direct.tuning.copy(mvpDirectMode = false)))
        val bag = PadTouch.point(0.91f, 0.10f)
        val customBack = PadTouch.point(0.22f, 0.11f)
        for (back in listOf(bag, PadTouch.point(0.95f, 0.072f), customBack)) {
            val profile = direct.copy(buttons = direct.buttons.assign(PadButton.SQUARE, bag).assign(PadButton.CIRCLE, back))
            var calls = 0
            val frames = mutableListOf<Frame>()
            val rt = GameMappingRuntime(
                config = GameRuntimeConfig.fromProfile(profile, GamepadTargetSpec()),
                initialRect = rect, clockMs = { 100L }, emitKey = { _, _ -> false },
                emitTouchFrame = { frames.add(it); true }, supportsKeyEmission = false,
                onSystemBack = { calls++; true },
            )
            for (down in listOf(true, false)) assertTrue(rt.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.EAST, down, 100L)))
            assertEquals(if (back == customBack) 0 else 1, calls)
            assertEquals(back != customBack, frames.isEmpty())
            assertEquals(0, rt.activeTouchCount)
        }
    }

    @Test
    fun calibrationFailuresStillResumeAndNeverReportSuccess() = runBlocking {
        for (failure in listOf("save", "apply", "resume", "throw", "none")) {
            val order = mutableListOf<String>()
            val message = completeCalibration(
                save = { order.add("save"); check(failure != "save"); mvpProfile() },
                applyLive = { order.add("apply"); check(failure != "throw"); failure != "apply" },
                resume = { order.add("resume"); failure != "resume" },
            )
            assertEquals(if (failure == "save") listOf("save", "resume") else listOf("save", "apply", "resume"), order)
            assertEquals(failure == "none", message == "已保存点位并实时生效")
        }
        var resumed = false
        assertEquals(null, completeCalibration(null, { error("unexpected apply") }, { resumed = true; true }))
        assertTrue(resumed)
    }


    private val rect = ContentRect(0f, 0f, 2400f, 1080f, rotation = 1)

    private fun mvpProfile(): GameProfile = GameProfile.planet().copy(
        analog = true,
        tuning = GameProfile.planet().tuning.copy(mvpDirectMode = true),
    )

    @Test
    fun mvpDirectModeWalkCameraAndSixCoreButtonsFireImmediatelyWithZeroDelay() {
        var now = 100L
        val frames = mutableListOf<Frame>()
        var backCalls = 0

        val cfg = GameRuntimeConfig.fromJson(
            GameRuntimeConfig.fromProfile(mvpProfile(), GamepadTargetSpec()).toJson(),
        )
        assertTrue("mvpDirectMode must survive GameRuntimeConfig JSON round-trip", cfg.tuning.mvpDirectMode)
        assertTrue(cfg.usesTouchOutput)

        val runtime = GameMappingRuntime(
            config = cfg,
            initialRect = rect,
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frames.add(it); true },
            supportsKeyEmission = false,
            onSystemBack = { backCalls++; true },
        )

        // 1) Pressing LB fires Sprint Touch DOWN IMMEDIATELY (NOT deferred to release like modifier mode!)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.LB, true, now)))
        assertEquals("LB must hold Sprint touch immediately on ACTION_DOWN", 1, runtime.activeTouchCount)
        assertEquals(Phase.DOWN, frames.last().phase)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.LB, false, now + 20L)))
        assertEquals(0, runtime.activeTouchCount)

        // 2) Pressing B triggers SystemBack IMMEDIATELY on ACTION_DOWN (zero touch, zero 350ms wait!)
        frames.clear()
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.EAST, true, now + 40L)))
        assertEquals(1, backCalls)
        assertTrue("B default SystemBack must not emit touch frames", frames.isEmpty())
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.EAST, false, now + 60L)))
        assertEquals("B release must not double-trigger SystemBack", 1, backCalls)

        // 3) Concurrent 4-finger gameplay: Left Stick walk + Right Stick camera + RT tool + A interact!
        now = 300L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(0.9f, -0.3f, now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(0.8f, 0.1f, now)))
        now += 16L
        assertTrue(runtime.tick(now))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 0.95f, timestampMs = now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, now)))
        assertEquals("Walk + Camera + RT + A must hold 4 concurrent pointers", 4, runtime.activeTouchCount)

        // X (Bag) & Y (Build) also fire immediately even while walking/turning!
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.WEST, true, now + 8L)))
        assertEquals(5, runtime.activeTouchCount)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.WEST, false, now + 16L)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.NORTH, true, now + 24L)))
        assertEquals(5, runtime.activeTouchCount)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.NORTH, false, now + 32L)))

        // R3 must NOT trap the player in menu cursor mode while in MVP direct mode
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.R3, true, now + 40L)))
        assertFalse("MVP direct mode must never enter menu cursor trap", runtime.isMenuMode)

        assertTrue(runtime.releaseAll())
        assertEquals(0, runtime.activeTouchCount)
    }

    @Test
    fun mvpDragCalibrationUpdatesAllSixTargetsAndPersistsThroughProfileCodec() {
        val base = mvpProfile()
        val initial = MvpCalibrationDefaults.extractFromProfile(base)
        assertEquals("MVP calibration must expose 1 Left Stick + 5 buttons", 6, initial.size)

        val dragged = MvpCalibrationResult(
            leftCenterU = 0.19f,
            leftCenterV = 0.77f,
            leftRadius = 0.15f,
            buttonPoints = mapOf(
                PadButton.CROSS to (0.82f to 0.60f),
                PadButton.R2 to (0.90f to 0.75f),
                PadButton.L1 to (0.76f to 0.84f),
                PadButton.SQUARE to (0.93f to 0.10f),
                PadButton.TRIANGLE to (0.09f to 0.21f),
            ),
        )
        val saved = MvpCalibrationDefaults.applyToProfile(base, dragged)
        val (reloaded, _) = ProfileCodec.decodeWithSchema(ProfileCodec.encode(saved))
        assertTrue(reloaded.tuning.mvpDirectMode)
        assertEquals(0.19f, reloaded.centerX, 0.002f)
        assertEquals(0.77f, reloaded.centerY, 0.002f)
        assertEquals(0.15f, reloaded.radius, 0.002f)

        // Drive the reloaded calibrated profile in GameMappingRuntime and verify exact pixel coordinates!
        var now = 100L
        val frames = mutableListOf<Frame>()
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(reloaded, GamepadTargetSpec()),
            initialRect = rect,
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frames.add(it); true },
            supportsKeyEmission = false,
        )

        // Check calibrated X (Bag -> 0.93 * 2400 = 2232, 0.10 * 1080 = 108)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.WEST, true, now)))
        val bagPt = frames.last().contacts.single().position
        assertEquals(2232f, bagPt.x, 4f)
        assertEquals(108f, bagPt.y, 4f)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.WEST, false, now + 10L)))

        // Check calibrated Left Stick center (0.19 * 2400 = 456, 0.77 * 1080 = 831.6)
        frames.clear()
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(1f, 0f, now + 20L)))
        val stickOrigin = frames.first().contacts.single().position
        val stickTarget = frames.last().contacts.single().position
        assertEquals(456f, stickOrigin.x, 5f)
        assertEquals(831.6f, stickOrigin.y, 5f)
        assertTrue("Stick drag right must exceed 100px", hypot(stickTarget.x - stickOrigin.x, stickTarget.y - stickOrigin.y) > 100f)

        // Hot updateContentRect (tablet 2560x1600) cleanly releases and recalibrates without crash
        assertTrue(runtime.updateContentRect(ContentRect(0f, 0f, 2560f, 1600f, rotation = 1)))
        assertEquals(0, runtime.activeTouchCount)
    }

    @Test
    fun userCalibratedPointsOnTabletHitExactDraggedPixelWithoutAdaptiveDistortion() {
        val tabletRect = ContentRect(0f, 0f, 2560f, 1600f, rotation = 1)
        val dragged = MvpCalibrationResult(
            leftCenterU = 0.18f,
            leftCenterV = 0.78f,
            leftRadius = 0.14f,
            buttonPoints = mapOf(
                PadButton.CROSS to (0.82f to 0.60f), // Exact pixel on 2560x1600: (2099.2, 960.0)
                PadButton.SQUARE to (0.94f to 0.08f), // Exact pixel on 2560x1600: (2406.4, 128.0)
            ),
        )
        val calibratedProfile = MvpCalibrationDefaults.applyToProfile(mvpProfile(), dragged)
        var now = 200L
        val frames = mutableListOf<Frame>()
        // adaptiveHudPoints = true (same as live ShizukuUserService & PadProbeService!)
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(calibratedProfile, GamepadTargetSpec()),
            initialRect = tabletRect,
            clockMs = { now },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frames.add(it); true },
            supportsKeyEmission = false,
            adaptiveHudPoints = true,
        )

        // Pressing A (CROSS) MUST land on EXACT (2099.2, 960.0) — NOT shifted by 180px by resolveAdaptiveHudPoint!
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, now)))
        val aPos = frames.last().contacts.single().position
        assertEquals("Calibrated A X must match exact dragged pixel on 16:10 tablet", 2099.2f, aPos.x, 3f)
        assertEquals("Calibrated A Y must match exact dragged pixel on 16:10 tablet", 960.0f, aPos.y, 3f)
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, false, now + 10L)))

        // Pressing X (SQUARE) MUST land on EXACT (2406.4, 128.0)!
        frames.clear()
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.WEST, true, now + 20L)))
        val xPos = frames.last().contacts.single().position
        assertEquals("Calibrated X must match exact dragged pixel on 16:10 tablet", 2406.4f, xPos.x, 3f)
        assertEquals("Calibrated Y must match exact dragged pixel on 16:10 tablet", 128.0f, xPos.y, 3f)
    }
}
