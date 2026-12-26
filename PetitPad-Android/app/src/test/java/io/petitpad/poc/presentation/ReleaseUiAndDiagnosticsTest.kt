package io.petitpad.poc.presentation

import io.petitpad.poc.activation.ActivationBackendMode
import io.petitpad.poc.activation.ActivationState
import io.petitpad.poc.activation.FirstRunGuideState
import io.petitpad.poc.activation.OnboardingSetupTrack
import io.petitpad.poc.controller.ButtonLayoutFamily
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.mapping.GameRuntimeConfig
import io.petitpad.poc.mapping.PcChord
import io.petitpad.poc.overlay.InGameHintModelBuilder
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.ProfileCodec
import io.petitpad.poc.touch.ActiveEngineKind
import io.petitpad.poc.touch.EnginePreference
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Verifies Release UI & Interaction Systems:
 * 1. Phone / foldable / tablet adaptive layout breakpoints & dual-pane structure.
 * 2. Brand-aware gamepad button glyphs (PlayStation / Xbox / Nintendo).
 * 3. Dynamic in-game control hints across Explore, Build Mode (3 tool groups), Menu Cursor, and hidden states.
 * 4. Permission health check matrix and automated root-cause fault diagnosis.
 * 5. First-run activation onboarding track selection by Android API level.
 * 6. Backward-compatible persistence of `showInGameHints` across ProfileCodec and GameRuntimeConfig.
 */
class ReleaseUiAndDiagnosticsTest {

    @Test
    fun adaptiveLayoutMetricsSwitchCleanlyAcrossPhoneFoldableAndTablet() {
        val phonePortrait = AdaptiveLayoutMetrics.resolve(390, 844)
        assertEquals(AppWidthClass.COMPACT, phonePortrait.widthClass)
        assertFalse(phonePortrait.useNavigationRail)
        assertFalse(phonePortrait.useTwoPane)
        assertEquals(1, phonePortrait.gridColumns)

        val foldablePortrait = AdaptiveLayoutMetrics.resolve(640, 900)
        assertEquals(AppWidthClass.MEDIUM, foldablePortrait.widthClass)
        assertTrue(foldablePortrait.useNavigationRail)
        assertFalse(foldablePortrait.useTwoPane)
        assertEquals(2, foldablePortrait.gridColumns)

        val phoneLandscapeWide = AdaptiveLayoutMetrics.resolve(780, 390)
        assertEquals(AppWidthClass.MEDIUM, phoneLandscapeWide.widthClass)
        assertTrue(phoneLandscapeWide.isLandscape)
        assertTrue(phoneLandscapeWide.useNavigationRail)
        assertTrue(phoneLandscapeWide.useTwoPane)

        val tabletLandscape = AdaptiveLayoutMetrics.resolve(1280, 800)
        assertEquals(AppWidthClass.EXPANDED, tabletLandscape.widthClass)
        assertTrue(tabletLandscape.useNavigationRail)
        assertTrue(tabletLandscape.useTwoPane)
        assertEquals(3, tabletLandscape.gridColumns)
    }

    @Test
    fun gamepadButtonGlyphsAdaptToPlayStationXboxAndNintendo() {
        assertEquals("×", GamepadButtonGlyphs.label(GamepadButton.SOUTH, ButtonLayoutFamily.PLAYSTATION))
        assertEquals("L1", GamepadButtonGlyphs.label(GamepadButton.LB, ButtonLayoutFamily.PLAYSTATION))
        assertEquals("R2", GamepadButtonGlyphs.label(GamepadButton.RT, ButtonLayoutFamily.PLAYSTATION))
        assertEquals("L1 + ↑", GamepadButtonGlyphs.formatChord(PcChord(GamepadButton.LB, GamepadButton.DPAD_UP), ButtonLayoutFamily.PLAYSTATION))

        assertEquals("A", GamepadButtonGlyphs.label(GamepadButton.SOUTH, ButtonLayoutFamily.XBOX))
        assertEquals("LB", GamepadButtonGlyphs.label(GamepadButton.LB, ButtonLayoutFamily.XBOX))
        assertEquals("RT", GamepadButtonGlyphs.label(GamepadButton.RT, ButtonLayoutFamily.XBOX))
        assertEquals("LB + ↑", GamepadButtonGlyphs.formatChord(PcChord(GamepadButton.LB, GamepadButton.DPAD_UP), ButtonLayoutFamily.XBOX))

        assertEquals("B", GamepadButtonGlyphs.label(GamepadButton.SOUTH, ButtonLayoutFamily.NINTENDO))
        assertEquals("A", GamepadButtonGlyphs.label(GamepadButton.EAST, ButtonLayoutFamily.NINTENDO))
        assertEquals("L", GamepadButtonGlyphs.label(GamepadButton.LB, ButtonLayoutFamily.NINTENDO))
        assertEquals("ZR", GamepadButtonGlyphs.label(GamepadButton.RT, ButtonLayoutFamily.NINTENDO))
        assertEquals("L + ↑", GamepadButtonGlyphs.formatChord(PcChord(GamepadButton.LB, GamepadButton.DPAD_UP), ButtonLayoutFamily.NINTENDO))
    }

    @Test
    fun inGameHintModelBuilderAdaptsAcrossExploreBuildGroupsMenuAndHiddenStates() {
        // Hidden when disabled or not in foreground
        val hiddenDisabled = InGameHintModelBuilder.build(
            enabled = false, foregroundActive = true, layout = ButtonLayoutFamily.XBOX,
            buildMode = false, buildToolGroup = 0, menuMode = false,
        )
        assertFalse(hiddenDisabled.visible)
        assertTrue(hiddenDisabled.hints.isEmpty())

        val hiddenBackground = InGameHintModelBuilder.build(
            enabled = true, foregroundActive = false, layout = ButtonLayoutFamily.PLAYSTATION,
            buildMode = false, buildToolGroup = 0, menuMode = false,
        )
        assertFalse(hiddenBackground.visible)

        // Exploration mode on DualSense
        val explorePs = InGameHintModelBuilder.build(
            enabled = true, foregroundActive = true, layout = ButtonLayoutFamily.PLAYSTATION,
            buildMode = false, buildToolGroup = 0, menuMode = false,
        )
        assertTrue(explorePs.visible)
        assertEquals("探索", explorePs.modeTag)
        assertTrue(explorePs.hints.any { it.keyLegend == "R2" && it.actionLabel == "工具" })
        assertTrue(explorePs.hints.any { it.keyLegend == "×" && it.actionLabel == "交互" })

        // Build mode cycles 3 tool groups cleanly on Xbox
        val buildRoad = InGameHintModelBuilder.build(
            enabled = true, foregroundActive = true, layout = ButtonLayoutFamily.XBOX,
            buildMode = true, buildToolGroup = 0, menuMode = false,
        )
        val buildRiver = InGameHintModelBuilder.build(
            enabled = true, foregroundActive = true, layout = ButtonLayoutFamily.XBOX,
            buildMode = true, buildToolGroup = 1, menuMode = false,
        )
        val buildHill = InGameHintModelBuilder.build(
            enabled = true, foregroundActive = true, layout = ButtonLayoutFamily.XBOX,
            buildMode = true, buildToolGroup = 2, menuMode = false,
        )
        assertEquals("建造 · 道路 / 印花", buildRoad.modeTag)
        assertEquals("建造 · 河流", buildRiver.modeTag)
        assertEquals("建造 · 山体", buildHill.modeTag)
        assertTrue(buildRoad.hints.any { it.keyLegend == "RB+LT/RT" && "撤销" in it.actionLabel })

        // Menu cursor mode overrides Explore/Build on Nintendo Switch Pro
        val menuSwitch = InGameHintModelBuilder.build(
            enabled = true, foregroundActive = true, layout = ButtonLayoutFamily.NINTENDO,
            buildMode = true, buildToolGroup = 1, menuMode = true,
        )
        assertEquals("菜单光标", menuSwitch.modeTag)
        assertTrue(menuSwitch.hints.any { it.keyLegend == "B" && it.actionLabel == "点击" })
        assertTrue(menuSwitch.hints.any { it.keyLegend == "A/R3" && it.actionLabel == "退出" })
    }

    @Test
    fun systemHealthEvaluatorDiagnosesReadyAndBrokenEnvironmentsAccurately() {
        // 1. Fully healthy Android 14+ Accessibility setup
        val healthy = SystemHealthEvaluator.evaluate(
            SystemHealthInput(
                apiLevel = 35,
                enginePreference = EnginePreference.AUTO,
                selectedEngine = ActiveEngineKind.ACCESSIBILITY,
                activationBackend = ActivationBackendMode.BUILT_IN_ADB,
                activationState = ActivationState.INACTIVE,
                activationReady = false,
                accessibilityConnected = true,
                accessibilityGestureCapable = true,
                overlayPermissionGranted = true,
                usageAccessGranted = true,
                notificationsEnabled = true,
                wifiConnected = true,
                developerOptionsEnabled = true,
                wirelessDebuggingEnabled = false,
                hasAdbCredentials = false,
                shizukuRunning = false,
                shizukuAuthorized = false,
                connectedControllerCount = 1,
                verifiedControllerInput = true,
                suspectedKeyboardGamepadCount = 0,
            ),
        )
        assertTrue(healthy.allRequiredReady)
        assertTrue(healthy.readinessScore >= 90)
        assertTrue(healthy.faults.isEmpty())

        // 2. Accessibility forced on API 33 -> flags critical downgrade fix
        val api33A11y = SystemHealthEvaluator.evaluate(
            SystemHealthInput(
                apiLevel = 33,
                enginePreference = EnginePreference.ACCESSIBILITY,
                selectedEngine = ActiveEngineKind.WIRELESS_ADB,
                activationBackend = ActivationBackendMode.BUILT_IN_ADB,
                activationState = ActivationState.INACTIVE,
                activationReady = false,
                accessibilityConnected = false,
                accessibilityGestureCapable = false,
                overlayPermissionGranted = false,
                usageAccessGranted = false,
                notificationsEnabled = true,
                wifiConnected = false,
                developerOptionsEnabled = false,
                wirelessDebuggingEnabled = false,
                hasAdbCredentials = false,
                shizukuRunning = false,
                shizukuAuthorized = false,
                connectedControllerCount = 0,
                verifiedControllerInput = false,
                suspectedKeyboardGamepadCount = 0,
            ),
        )
        assertFalse(api33A11y.allRequiredReady)
        assertTrue(api33A11y.faults.any { it.id == "a11y_api_too_low" && it.actionKind == RepairActionKind.SWITCH_TO_WIRELESS_ADB })
        assertTrue(api33A11y.faults.any { it.id == "wifi_disconnected" && it.actionKind == RepairActionKind.OPEN_WIFI })
        assertTrue(api33A11y.faults.any { it.id == "no_controller" })

        // 3. Shizuku stopped + missing overlay + suspected KB pad + high gesture cancellation
        val complexFaults = SystemHealthEvaluator.evaluate(
            SystemHealthInput(
                apiLevel = 34,
                enginePreference = EnginePreference.WIRELESS_ADB,
                selectedEngine = ActiveEngineKind.WIRELESS_ADB,
                activationBackend = ActivationBackendMode.EXTERNAL_SHIZUKU,
                activationState = ActivationState.DISCONNECTED,
                activationReady = false,
                accessibilityConnected = true,
                accessibilityGestureCapable = true,
                overlayPermissionGranted = false,
                usageAccessGranted = true,
                notificationsEnabled = true,
                wifiConnected = true,
                developerOptionsEnabled = true,
                wirelessDebuggingEnabled = true,
                hasAdbCredentials = false,
                shizukuRunning = false,
                shizukuAuthorized = false,
                connectedControllerCount = 1,
                verifiedControllerInput = false,
                suspectedKeyboardGamepadCount = 1,
                cancelledAccessibilityBatches = 7L,
            ),
        )
        assertTrue(complexFaults.faults.any { it.id == "adb_disconnected" })
        assertTrue(complexFaults.faults.any { it.id == "overlay_missing_for_adb" && it.actionKind == RepairActionKind.OPEN_OVERLAY })
        assertTrue(complexFaults.faults.any { it.id == "suspected_kb_gamepad" && it.actionKind == RepairActionKind.OPEN_CONTROLLER_TEST })
        assertTrue(complexFaults.faults.any { it.id == "high_gesture_cancel" })
        assertEquals(FaultSeverity.CRITICAL, complexFaults.faults.first().severity)
    }

    @Test
    fun firstRunGuideStatePicksOptimalTrackAndHidesAfterActivation() {
        val freshApi35 = FirstRunGuideState(
            apiLevel = 35,
            onboardingCompleted = false,
            accessibilityReady = false,
            wirelessAdbReady = false,
            controllerConnected = false,
        )
        assertEquals(OnboardingSetupTrack.ACCESSIBILITY_FAST_TRACK, freshApi35.recommendedTrack)
        assertTrue(freshApi35.shouldShowWelcomeCard)
        assertEquals(0, freshApi35.completedStepsCount)

        val freshApi33 = freshApi35.copy(apiLevel = 33)
        assertEquals(OnboardingSetupTrack.WIRELESS_ADB, freshApi33.recommendedTrack)
        assertTrue(freshApi33.shouldShowWelcomeCard)

        val activated = freshApi35.copy(accessibilityReady = true, controllerConnected = true)
        assertFalse(activated.shouldShowWelcomeCard)
        assertEquals(2, activated.completedStepsCount)
    }

    @Test
    fun showInGameHintsRoundTripsAcrossProfileCodecAndRuntimeConfig() {
        val disabledHints = GameProfile.planet().copy(
            tuning = GameProfile.planet().tuning.copy(showInGameHints = false),
        )
        val encoded = ProfileCodec.encode(disabledHints)
        val (decoded, _) = ProfileCodec.decodeWithSchema(encoded)
        assertFalse(decoded.tuning.showInGameHints)

        val runtimeCfg = GameRuntimeConfig.fromProfile(disabledHints, io.petitpad.poc.backend.GamepadTargetSpec())
        val roundTrippedCfg = GameRuntimeConfig.fromJson(runtimeCfg.toJson())
        assertFalse(roundTrippedCfg.tuning.showInGameHints)

        // Legacy JSON missing `showInGameHints` defaults cleanly to true
        val legacyEncoded = encoded.replace("\"showInGameHints\": false", "\"unusedLegacyField\": true")
        val (legacyDecoded, _) = ProfileCodec.decodeWithSchema(legacyEncoded)
        assertTrue(legacyDecoded.tuning.showInGameHints)
    }
}
