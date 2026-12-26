package io.petitpad.poc.profile

import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.controller.HapticsEventKind
import io.petitpad.poc.feedback.FeedbackEvent
import io.petitpad.poc.input.diagnostic.ActionPreviewProvider
import io.petitpad.poc.input.model.NormalizedGamepadState
import io.petitpad.poc.mapping.PcChord
import io.petitpad.poc.mapping.PcOutput
import io.petitpad.poc.mapping.PcPetitPlanetCatalog
import kotlin.math.hypot

data class ScreenTouchTarget(
    val slotId: Int,
    val u: Float,
    val v: Float,
    val isUserCalibrated: Boolean = false,
)

sealed interface ResolvedActionOutput {
    data class Keys(val keyCodes: List<Int>) : ResolvedActionOutput
    data class Touch(val target: ScreenTouchTarget) : ResolvedActionOutput
    data object SystemBack : ResolvedActionOutput
    data object ToggleBuildMode : ResolvedActionOutput
    data object CycleBuildToolGroup : ResolvedActionOutput
    data object None : ResolvedActionOutput
}

/**
 * Layer 5 · Game Profile rule contract:
 * Encapsulates game-specific action catalogs, default chords, build-mode tool groups,
 * screen-normalized control targets, and diagnostic action previewing so Input / Mapping /
 * Touch / Feedback engines stay reusable across games.
 */
interface GameRuleSet {
    val gameId: String
    val packageName: String
    val displayName: String
    val longPressMs: Long
    val buildToolGroupCount: Int
    val mappedButtons: Set<GamepadButton>
    val actionPreviewProvider: ActionPreviewProvider

    fun effectiveBindings(buildMode: Boolean, toolGroup: Int): Map<String, List<PcChord>>

    fun resolveOutput(
        actionId: String,
        customBindings: PadBindings,
        fullTouch: Boolean,
        hybridTouch: Boolean,
    ): ResolvedActionOutput

    fun resolveDefaultLeftStickAnchor(
        leftCenterU: Float,
        leftCenterV: Float,
        fullTouchScheme: Boolean,
    ): AnchoredPoint?

    fun feedbackForAction(actionId: String): FeedbackEvent
}

/**
 * Concrete Game Profile rule set for《星布谷地》(Petit Planet), delegating directly to
 * [PcPetitPlanetCatalog] and [PlanetAnchorLayout] to preserve 100% existing action IDs,
 * default bindings, build mode groups, and screenshot calibration overrides.
 */
object PetitPlanetGameRuleSet : GameRuleSet {
    private const val SLOT_BUTTON_BASE = 100

    override val gameId: String = "petit_planet"
    override val packageName: String = GameProfile.PLANET_PACKAGE
    override val displayName: String = "星布谷地"
    override val longPressMs: Long = PcPetitPlanetCatalog.LONG_PRESS_MS
    override val buildToolGroupCount: Int = PcPetitPlanetCatalog.BUILD_TOOL_GROUPS.size

    override val mappedButtons: Set<GamepadButton> = buildSet {
        for (chords in PcPetitPlanetCatalog.DEFAULT_BINDINGS.values) {
            for (c in chords) {
                c.modifier?.let(::add)
                add(c.key)
            }
        }
        for (chords in PcPetitPlanetCatalog.DEFAULT_BUILD_OVERRIDES.values) {
            for (c in chords) {
                c.modifier?.let(::add)
                add(c.key)
            }
        }
    }

    private val customOverridePadButton: Map<String, PadButton> = mapOf(
        "interact" to PadButton.CROSS,
        "close_ui" to PadButton.CIRCLE,
        "bag" to PadButton.SQUARE,
        "planet_build" to PadButton.TRIANGLE,
        "sprint" to PadButton.L1,
        "star_sea" to PadButton.R1,
        "tool_wheel" to PadButton.L2,
        "use_tool" to PadButton.R2,
        "map" to PadButton.UP,
        "meal" to PadButton.DOWN,
        "precision_plant" to PadButton.LEFT,
        "camera" to PadButton.RIGHT,
        "activity_center" to PadButton.OPTIONS,
        "stow_tool" to PadButton.CREATE,
    )

    override fun effectiveBindings(buildMode: Boolean, toolGroup: Int): Map<String, List<PcChord>> =
        PcPetitPlanetCatalog.effectiveBindings(buildMode, toolGroup)

    override fun resolveOutput(
        actionId: String,
        customBindings: PadBindings,
        fullTouch: Boolean,
        hybridTouch: Boolean,
    ): ResolvedActionOutput {
        val spec = PcPetitPlanetCatalog.ACTIONS_BY_ID[actionId] ?: return ResolvedActionOutput.None
        if (fullTouch) {
            val customPadBtn = customOverridePadButton[actionId]
            if (customPadBtn != null) {
                val customCode = customBindings[customPadBtn]
                if (PadTouch.isPoint(customCode)) {
                    val slotId = (spec.touchOutput as? PcOutput.TouchFraction)?.slotId
                        ?: (SLOT_BUTTON_BASE + customPadBtn.ordinal)
                    return ResolvedActionOutput.Touch(
                        ScreenTouchTarget(
                            slotId = slotId,
                            u = PadTouch.x(customCode),
                            v = PadTouch.y(customCode),
                            isUserCalibrated = true,
                        ),
                    )
                }
            }
            return spec.touchOutput.toResolved()
        }
        return (if (hybridTouch) spec.hybridOutput else spec.keyOutput).toResolved()
    }

    override fun resolveDefaultLeftStickAnchor(
        leftCenterU: Float,
        leftCenterV: Float,
        fullTouchScheme: Boolean,
    ): AnchoredPoint? = if (fullTouchScheme && leftCenterU == 0.16f && leftCenterV == 0.74f) {
        PlanetAnchorLayout.LEFT_STICK
    } else null

    override fun feedbackForAction(actionId: String): FeedbackEvent = when (actionId) {
        "use_tool" -> FeedbackEvent.ActionCue(HapticsEventKind.TOOL)
        "build_tool_cycle", "build_toggle" -> FeedbackEvent.ActionCue(HapticsEventKind.MENU)
        else -> FeedbackEvent.ActionCue(HapticsEventKind.BUTTON)
    }

    override val actionPreviewProvider: ActionPreviewProvider = ActionPreviewProvider { state ->
        previewActions(state)
    }

    fun previewActions(state: NormalizedGamepadState): List<String> {
        val actions = mutableListOf<String>()
        if (hypot(state.leftX, state.leftY) > 0.01f) {
            actions.add("左摇杆移动")
        }
        if (hypot(state.rightX, state.rightY) > 0.01f) {
            actions.add("右摇杆视角")
        }
        val pressed = state.pressedButtons().mapNotNull { it.toGamepadButton() }.toSet()
        if (pressed.isNotEmpty()) {
            for (spec in PcPetitPlanetCatalog.ACTIONS) {
                val matched = spec.defaultChords.any { chord ->
                    if (chord.modifier != null) {
                        chord.modifier in pressed && chord.key in pressed
                    } else {
                        chord.key in pressed
                    }
                }
                if (matched) actions.add("${spec.name} (${spec.id})")
            }
            if (GamepadButton.R3 in pressed) {
                actions.add("切换菜单虚拟光标 (menu_cursor)")
            }
        }
        return actions.distinct()
    }

    private fun PcOutput.toResolved(): ResolvedActionOutput = when (this) {
        is PcOutput.Keys -> ResolvedActionOutput.Keys(keyCodes)
        is PcOutput.TouchFraction -> ResolvedActionOutput.Touch(ScreenTouchTarget(slotId, u, v))
        PcOutput.SystemBack -> ResolvedActionOutput.SystemBack
        PcOutput.ToggleBuildMode -> ResolvedActionOutput.ToggleBuildMode
        PcOutput.CycleBuildToolGroup -> ResolvedActionOutput.CycleBuildToolGroup
        PcOutput.None -> ResolvedActionOutput.None
    }
}
