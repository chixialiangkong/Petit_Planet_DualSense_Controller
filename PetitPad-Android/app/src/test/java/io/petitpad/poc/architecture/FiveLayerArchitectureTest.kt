package io.petitpad.poc.architecture

import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.controller.HapticsConfig
import io.petitpad.poc.controller.HapticsEventKind
import io.petitpad.poc.controller.HapticsManager
import io.petitpad.poc.controller.HapticsVibratorBackend
import io.petitpad.poc.feedback.AdaptiveTriggerBackend
import io.petitpad.poc.feedback.DefaultFeedbackEngine
import io.petitpad.poc.feedback.FeedbackEvent
import io.petitpad.poc.feedback.FeedbackResult
import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.diagnostic.InputDiagnostics
import io.petitpad.poc.input.model.NormalizedGamepadState
import io.petitpad.poc.mapping.GameMappingRuntime
import io.petitpad.poc.mapping.GameRuntimeConfig
import io.petitpad.poc.mapping.MappingCommand
import io.petitpad.poc.mapping.MappingSession
import io.petitpad.poc.mapping.PcChord
import io.petitpad.poc.profile.AnchoredPoint
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.GameRuleSet
import io.petitpad.poc.profile.PadBindings
import io.petitpad.poc.profile.PetitPlanetGameRuleSet
import io.petitpad.poc.profile.ResolvedActionOutput
import io.petitpad.poc.profile.ScreenTouchTarget
import io.petitpad.poc.touch.TouchExecutionSession
import io.petitpad.poc.touch.TouchGeometryConfig
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Verifies the 5-layer decoupled architecture invariants:
 * 1. Input Engine does not know which game is running.
 * 2. Mapping Engine does not know screen coordinates or touch geometry.
 * 3. Touch Engine does not know controller brands, VID/PID, or button names.
 * 4. Feedback Engine does not know how keys/axes were recognized.
 * 5. Game Profile is cleanly pluggable and encapsulates game-specific rules.
 */
class FiveLayerArchitectureTest {

    @Test
    fun mappingSessionRunsStandaloneWithoutAnyScreenCoordinatesOrTouchEngine() {
        var now = 100L
        val commands = mutableListOf<MappingCommand>()
        val cfg = GameRuntimeConfig.fromProfile(GameProfile.planet(), io.petitpad.poc.backend.GamepadTargetSpec())

        val session = MappingSession(
            config = cfg,
            ruleSet = PetitPlanetGameRuleSet,
            clockMs = { now },
            dispatch = { cmd -> commands.add(cmd); true },
        )

        // Chord LB + DPAD_UP emits pure semantic action "starbay" (no coordinates!)
        assertTrue(session.onButton(GamepadButton.LB, true, now))
        now += 20L
        assertTrue(session.onButton(GamepadButton.DPAD_UP, true, now))
        assertTrue(commands.any { it is MappingCommand.TriggerGameActionTap && it.actionId == "starbay" })
        assertTrue(session.onButton(GamepadButton.LB, false, now + 20L))
        assertTrue(session.onButton(GamepadButton.DPAD_UP, false, now + 30L))

        // Long press DPAD_LEFT >= 350ms toggles build mode and emits FeedbackEvent.BuildModeChanged
        commands.clear()
        now = 500L
        assertTrue(session.onButton(GamepadButton.DPAD_LEFT, true, now))
        assertTrue(session.tick(now + 360L))
        assertTrue(session.buildMode)
        assertTrue(commands.any { it is MappingCommand.EmitFeedback && it.event is FeedbackEvent.BuildModeChanged })
        assertTrue(session.onButton(GamepadButton.DPAD_LEFT, false, now + 400L))

        // R3 toggles menu mode -> releases all gameplay outputs & intercepts RT trigger
        commands.clear()
        assertTrue(session.onButton(GamepadButton.R3, true, now + 450L))
        assertTrue(session.isMenuMode)
        assertTrue(commands.any { it is MappingCommand.ReleaseAllOutputs })
        assertTrue(commands.any { it is MappingCommand.SetMenuMode && it.active })
        commands.clear()
        assertTrue(session.onTrigger(left = false, value = 1.0f, nowMs = now + 470L))
        assertTrue("Menu mode must intercept triggers", commands.isEmpty())
    }

    @Test
    fun touchExecutionSessionRunsStandaloneWithoutControllerBrandOrButtonKnowledge() {
        var now = 1000L
        val frames = mutableListOf<Frame>()
        val cursorStates = mutableListOf<Triple<Boolean, Float, Float>>()

        val touchSession = TouchExecutionSession(
            geometry = TouchGeometryConfig(
                leftCenterU = 0.16f,
                leftCenterV = 0.74f,
                leftRadiusFraction = 0.13f,
                leftDeadZone = 0.12f,
                rightDeadZone = 0.15f,
            ),
            initialRect = ContentRect(0f, 0f, 2400f, 1080f, rotation = 1),
            clockMs = { now },
            emitTouchFrame = { frames.add(it); true },
            isForegroundGameActive = { true },
            onMenuCursorChanged = { v, x, y -> cursorStates.add(Triple(v, x, y)) },
        )

        // Drive move stick + camera + action slot concurrently purely by normalized vectors & slots
        assertTrue(touchSession.updateMoveStick(0.9f, -0.2f))
        assertTrue(touchSession.updateCameraStick(0.8f, 0.0f, now))
        now += 16L
        assertTrue(touchSession.stepCamera(now))
        assertTrue(touchSession.setActionSlot(slotId = 201, u = 0.885f, v = 0.720f, down = true))
        assertEquals(3, touchSession.activeTouchCount)

        // Screen resize releases all active contacts cleanly
        assertTrue(touchSession.updateContentRect(ContentRect(0f, 0f, 2560f, 1600f, rotation = 1)))
        assertEquals(0, touchSession.activeTouchCount)

        // Menu cursor operates purely in screen space
        assertTrue(touchSession.setMenuMode(active = true, nowMs = now + 20L))
        assertTrue(touchSession.menuCursorActive)
        assertTrue(touchSession.stepMenuMove(1.0f, 0f, now + 40L))
        assertTrue(touchSession.tapMenuConfirm())
        assertTrue(touchSession.cancelMenuMode())
        assertFalse(touchSession.menuCursorActive)
        assertEquals(0, touchSession.activeTouchCount)
        assertTrue(cursorStates.any { it.first } && !cursorStates.last().first)
    }

    @Test
    fun feedbackEngineHandlesHapticsThrottlingAndAdaptiveTriggerGracefulDegradation() {
        var now = 1000L
        val pulses = mutableListOf<Pair<Long, Int>>()
        val vibrator = object : HapticsVibratorBackend {
            override fun isAvailable(): Boolean = true
            override fun hasAmplitudeControl(): Boolean = true
            override fun vibrateOneShot(durationMs: Long, amplitude: Int): Boolean {
                pulses.add(durationMs to amplitude)
                return true
            }
        }
        val haptics = HapticsManager(
            initialConfig = HapticsConfig(enabled = true, intensity = 0.8f, minCooldownMs = 45L),
            debounceMs = 45L,
            clockMs = { now },
            backend = vibrator,
        )

        // Default backend honestly reports UNSUPPORTED_HARDWARE for adaptive trigger cues
        val defaultEngine = DefaultFeedbackEngine(haptics)
        assertEquals(FeedbackResult.TRIGGERED_HAPTICS, defaultEngine.emit(FeedbackEvent.ActionCue(HapticsEventKind.TOOL)))
        assertEquals(FeedbackResult.THROTTLED, defaultEngine.emit(FeedbackEvent.BuildModeChanged(true)))
        now += 60L
        assertEquals(FeedbackResult.TRIGGERED_HAPTICS, defaultEngine.emit(FeedbackEvent.MenuCursorToggled(true)))
        assertEquals(
            FeedbackResult.UNSUPPORTED_HARDWARE,
            defaultEngine.emit(FeedbackEvent.AdaptiveTriggerCue(isLeft = false, resistance = 0.7f)),
        )

        // Custom adaptive trigger backend receives resistance & clearAll on reset
        val triggerCalls = mutableListOf<String>()
        val adaptiveBackend = object : AdaptiveTriggerBackend {
            override fun isSupported(): Boolean = true
            override fun applyResistance(isLeft: Boolean, resistance: Float, startPosition: Float, frequencyHz: Int): Boolean {
                triggerCalls.add("apply:${if (isLeft) "L" else "R"}:$resistance")
                return true
            }
            override fun clearAll(): Boolean {
                triggerCalls.add("clearAll")
                return true
            }
        }
        val adaptiveEngine = DefaultFeedbackEngine(haptics, adaptiveBackend)
        assertEquals(
            FeedbackResult.TRIGGERED_ADAPTIVE_TRIGGER,
            adaptiveEngine.emit(FeedbackEvent.AdaptiveTriggerCue(isLeft = false, resistance = 0.6f)),
        )
        adaptiveEngine.reset()
        assertEquals(listOf("apply:R:0.6", "clearAll"), triggerCalls)
    }

    @Test
    fun inputDiagnosticsHasZeroDefaultGameCouplingAndAcceptsPluggableGameRuleSet() {
        val stateWithSouth = NormalizedGamepadState(south = true, leftX = 0.8f, leftY = 0f)

        // Without Game Profile preview provider, InputDiagnostics knows NOTHING about Petit Planet
        val genericDiag = InputDiagnostics()
        assertTrue(genericDiag.actionPreviewProvider.preview(stateWithSouth).isEmpty())

        // Injecting PetitPlanetGameRuleSet enables read-only Petit Planet action preview
        val planetPreview = PetitPlanetGameRuleSet.actionPreviewProvider.preview(stateWithSouth)
        assertTrue(planetPreview.any { "左摇杆移动" in it })
        assertTrue(planetPreview.any { "interact" in it })

        // Verify GameMappingRuntime works with a completely custom GameRuleSet (pluggable game!)
        val customRuleSet = object : GameRuleSet {
            override val gameId = "demo_game"
            override val packageName = "com.example.demo"
            override val displayName = "Demo"
            override val longPressMs = 350L
            override val buildToolGroupCount = 1
            override val mappedButtons = setOf(GamepadButton.SOUTH)
            override val actionPreviewProvider = io.petitpad.poc.input.diagnostic.ActionPreviewProvider { listOf("demo_jump") }
            override fun effectiveBindings(buildMode: Boolean, toolGroup: Int) =
                mapOf("interact" to listOf(PcChord(null, GamepadButton.SOUTH)))
            override fun resolveOutput(actionId: String, customBindings: PadBindings, fullTouch: Boolean, hybridTouch: Boolean) =
                if (actionId == "interact") ResolvedActionOutput.Touch(ScreenTouchTarget(301, 0.5f, 0.5f))
                else ResolvedActionOutput.None
            override fun resolveDefaultLeftStickAnchor(leftCenterU: Float, leftCenterV: Float, fullTouchScheme: Boolean): AnchoredPoint? = null
            override fun feedbackForAction(actionId: String) = FeedbackEvent.ActionCue(HapticsEventKind.BUTTON)
        }
        val frames = mutableListOf<Frame>()
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig(
                tuning = io.petitpad.poc.profile.MappingTuning(pcSchemeEnabled = true, pcFullTouch = true),
            ),
            initialRect = ContentRect(0f, 0f, 2000f, 1000f),
            clockMs = { 100L },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frames.add(it); true },
            ruleSet = customRuleSet,
        )
        assertTrue(runtime.onEvent(io.petitpad.poc.backend.EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, 100L)))
        assertEquals(1, runtime.activeTouchCount)
        assertEquals(1000f, frames.last().contacts.single().position.x, 1f)
        assertEquals(500f, frames.last().contacts.single().position.y, 1f)
    }

    @Test
    fun sourceImportBoundariesEnforceFiveLayerSeparation() {
        val srcRoot = findMainKotlinRoot() ?: return

        fun checkNoImports(relativePaths: List<String>, forbiddenSnippets: List<String>, layerName: String) {
            for (rel in relativePaths) {
                val file = File(srcRoot, rel)
                assertTrue("Expected source file $rel", file.exists())
                val imports = file.readLines().filter { it.trimStart().startsWith("import ") }
                for (bad in forbiddenSnippets) {
                    val offending = imports.firstOrNull { bad in it }
                    assertTrue(
                        "Architecture boundary violation in $layerName ($rel): forbidden import '$offending'",
                        offending == null,
                    )
                }
            }
        }

        // 1. Input Engine must NEVER depend on game catalogs, GameProfile, or screen coordinates
        checkNoImports(
            relativePaths = listOf(
                "input/model/InputModels.kt",
                "input/capture/DeviceClassifier.kt",
                "input/capture/InputAdapters.kt",
                "input/capture/InputEventCapture.kt",
                "input/normalize/AxisNormalizerEngine.kt",
                "input/normalize/ButtonNormalizer.kt",
                "input/normalize/DeadzoneProcessor.kt",
                "input/normalize/TriggerAndHatNormalizer.kt",
                "input/normalize/InputNormalizer.kt",
                "input/profile/DeviceProfile.kt",
                "input/profile/DeviceAutoProfileMatcher.kt",
                "input/profile/DeviceCalibrators.kt",
                "input/diagnostic/InputDiagnostics.kt",
            ),
            forbiddenSnippets = listOf("PcPetitPlanetCatalog", "GameProfile", "GameRuleSet", "ScreenCoordMapper", "TouchEventDispatcher"),
            layerName = "Input Engine",
        )

        // 2. Coordinate-free Mapping Engine must NEVER depend on ContentRect, ScreenCoordMapper, or Touch Engine
        checkNoImports(
            relativePaths = listOf(
                "mapping/SemanticActionModel.kt",
                "mapping/MappingSession.kt",
            ),
            forbiddenSnippets = listOf("ContentRect", "ScreenCoordMapper", "io.petitpad.poc.touch.", "TouchEventDispatcher"),
            layerName = "Mapping Engine",
        )

        // 3. Brand-free Touch Engine must NEVER depend on controller brands, VID/PID, GamepadButton, or KeyEvent
        checkNoImports(
            relativePaths = listOf(
                "touch/TouchExecutionSession.kt",
                "touch/TouchEngine.kt",
            ),
            forbiddenSnippets = listOf("GamepadButton", "ControllerDeviceRegistry", "ControllerProfile", "android.view.KeyEvent", "android.view.InputDevice"),
            layerName = "Touch Engine",
        )

        // 4. Feedback Engine must NEVER depend on key recognition, MotionEvent, game catalogs, or screen coordinates
        checkNoImports(
            relativePaths = listOf("feedback/FeedbackEngine.kt"),
            forbiddenSnippets = listOf("android.view.KeyEvent", "android.view.MotionEvent", "PcPetitPlanetCatalog", "GameProfile", "ScreenCoordMapper"),
            layerName = "Feedback Engine",
        )
    }

    private fun findMainKotlinRoot(): File? {
        val candidates = listOf(
            File("src/main/java/io/petitpad/poc"),
            File("app/src/main/java/io/petitpad/poc"),
        )
        return candidates.firstOrNull { it.isDirectory }
    }
}
