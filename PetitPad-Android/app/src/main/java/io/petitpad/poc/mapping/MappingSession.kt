package io.petitpad.poc.mapping

import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.controller.HapticsEventKind
import io.petitpad.poc.feedback.FeedbackEvent
import io.petitpad.poc.profile.GameRuleSet
import io.petitpad.poc.profile.PadBindings
import io.petitpad.poc.profile.PadButton
import io.petitpad.poc.profile.PadTouch
import io.petitpad.poc.profile.PetitPlanetGameRuleSet
import io.petitpad.poc.profile.ResolvedActionOutput
import kotlin.math.hypot

/**
 * Layer 2 · Pure coordinate-free Mapping Engine session.
 *
 * Boundary invariant:
 * - Does NOT import or reference `ContentRect`, `ScreenCoordMapper`, `TouchEventDispatcher`,
 *   pixel coordinates, or Android `MotionEvent` frames.
 * - Resolves buttons, chords, 350ms long-press timers, analog/digital trigger arbitration,
 *   build-mode & tool-group cycling, menu-mode isolation, and digital WASD direction hysteresis.
 * - Outputs pure semantic [MappingCommand]s consumed by the Touch Engine, Key Backend, and Feedback Engine.
 */
internal class MappingSession(
    val config: GameRuntimeConfig,
    private val ruleSet: GameRuleSet = PetitPlanetGameRuleSet,
    private val clockMs: () -> Long,
    private val dispatch: (MappingCommand) -> Boolean,
) {
    private val leftTriggerProc = TriggerProcessor(
        TriggerConfig(
            mode = TriggerMode.ANALOG,
            pressThreshold = config.tuning.triggerPressThreshold,
            releaseThreshold = config.tuning.triggerReleaseThreshold,
        ),
    )
    private val rightTriggerProc = TriggerProcessor(
        TriggerConfig(
            mode = TriggerMode.ANALOG,
            pressThreshold = config.tuning.triggerPressThreshold,
            releaseThreshold = config.tuning.triggerReleaseThreshold,
        ),
    )

    // Unit-circle radial deadzone for digital WASD mapping (zero screen coordinates!)
    private val digitalLeftStickProcessor = LeftStickProcessor(
        LeftStickConfig(
            centerX = 0f,
            centerY = 0f,
            radius = 1f,
            deadZone = config.tuning.leftDeadZone,
            maxOutput = config.tuning.maxOutput,
            sensitivity = config.leftSensitivity,
            responseCurve = config.tuning.responseCurve,
        ),
    )

    private val customButtonKeyBySlot = hashMapOf<Int, Pair<String, Boolean>>()
    private val actionEngine = ActionMappingEngine(
        rules = buildCustomRules(config),
        emit = ::handleCustomEngineOutput,
    )

    private val pcPressedButtons = mutableSetOf<GamepadButton>()
    private val pcResolver = PcChordResolver(ruleSet.longPressMs)
    private val pcHeldActions = linkedSetOf<String>()
    private var pcBuildMode = false
    private var pcToolGroup = 0

    var isMenuMode: Boolean = false
        private set

    private var leftStickRawX = 0f
    private var leftStickRawY = 0f
    private var rightStickRawX = 0f
    private var rightStickRawY = 0f

    var rightCameraEnabled: Boolean =
        config.tuning.mvpDirectMode ||
            (config.tuning.pcSchemeEnabled && (config.tuning.pcHybridTouch || config.tuning.pcFullTouch)) ||
            isRightStickCamera(config.bindings)
        private set

    val analogLeftStickActive: Boolean
        get() = config.tuning.mvpDirectMode ||
            config.analogLeftStick ||
            (config.tuning.pcSchemeEnabled && config.tuning.pcFullTouch)

    private var leftDigitalKeyX = 0
    private var leftDigitalKeyY = 0
    private var rightDigitalKeyX = 0
    private var rightDigitalKeyY = 0
    private var ltDigitalDown = false
    private var rtDigitalDown = false
    private var ltAnalogDown = false
    private var rtAnalogDown = false
    private var ltEffectiveDown = false
    private var rtEffectiveDown = false

    val buildMode: Boolean
        get() = if (config.tuning.pcSchemeEnabled) pcBuildMode else actionEngine.buildMode

    val buildToolGroup: Int
        get() = pcToolGroup

    val isRadialToolWheelActive: Boolean
        get() = !config.tuning.mvpDirectMode && config.tuning.pcSchemeEnabled && config.tuning.pcFullTouch && "tool_wheel" in pcHeldActions

    fun needsTick(cameraTouching: Boolean): Boolean =
        if (config.tuning.mvpDirectMode) {
            cameraTouching
        } else {
            isMenuMode ||
                (rightCameraEnabled && cameraTouching) ||
                (config.tuning.pcSchemeEnabled && pcResolver.hasPendingTimers)
        }

    fun isButtonMapped(button: GamepadButton): Boolean {
        if (config.tuning.mvpDirectMode) {
            return button in MVP_DIRECT_BUTTONS
        }
        if (button == GamepadButton.R3 && config.bindings[PadButton.R3] == 0) return true
        if (config.buildModeToggleButton == button) return true
        if (config.tuning.pcSchemeEnabled) {
            return button in ruleSet.mappedButtons
        }
        val padBtn = GAMEPAD_TO_PAD_BUTTON[button] ?: return false
        return config.bindings[padBtn] != 0 || config.tuning.buildModeOverrides.overrides[padBtn] != null
    }

    fun onButton(button: GamepadButton, down: Boolean, nowMs: Long): Boolean {
        if (config.tuning.mvpDirectMode) {
            if (button == GamepadButton.LT) {
                ltDigitalDown = down
                return syncTrigger(left = true, nowMs = nowMs)
            }
            if (button == GamepadButton.RT) {
                rtDigitalDown = down
                return syncTrigger(left = false, nowMs = nowMs)
            }
            return dispatchMvpDirectButton(button, down)
        }

        // R3 toggles Menu Virtual Cursor mode when R3 has no custom override, releasing gameplay synchronously
        if (button == GamepadButton.R3 && down && config.bindings[PadButton.R3] == 0) {
            val nextActive = !isMenuMode
            if (!releaseAll()) return false
            if (nextActive) {
                isMenuMode = true
                dispatch(MappingCommand.SetMenuMode(active = true, nowMs = nowMs))
            }
            dispatch(MappingCommand.EmitFeedback(FeedbackEvent.MenuCursorToggled(nextActive)))
            return true
        }

        if (isMenuMode) {
            return handleMenuButton(button, down, nowMs)
        }

        if (button == GamepadButton.LT) {
            ltDigitalDown = down
            return syncTrigger(left = true, nowMs = nowMs)
        }
        if (button == GamepadButton.RT) {
            rtDigitalDown = down
            return syncTrigger(left = false, nowMs = nowMs)
        }
        return dispatchButtonEdge(button, down, nowMs)
    }

    fun onTrigger(left: Boolean, value: Float, nowMs: Long): Boolean {
        // Menu mode strictly intercepts analog triggers so tools/wheels never misfire
        if (isMenuMode) return true
        if (left) {
            ltAnalogDown = leftTriggerProc.update(value, digitalPressed = false)
        } else {
            rtAnalogDown = rightTriggerProc.update(value, digitalPressed = false)
        }
        return syncTrigger(left, nowMs)
    }

    fun onLeftStick(x: Float, y: Float, nowMs: Long = clockMs()): Boolean {
        leftStickRawX = x
        leftStickRawY = y
        if (isMenuMode) {
            return dispatch(MappingCommand.MenuMoveVector(x, y, nowMs))
        }
        if (analogLeftStickActive) {
            return dispatch(MappingCommand.UpdateMoveVector(x, y))
        }
        val mapped = digitalLeftStickProcessor.map(x, y)
        val bindings = effectiveBindings()
        val nx = if (!mapped.active) 0 else axisDirection(mapped.normalizedX, leftDigitalKeyX)
        val ny = if (!mapped.active) 0 else axisDirection(mapped.normalizedY, leftDigitalKeyY)
        if (nx != leftDigitalKeyX) {
            if (!switchDirectionalKey("ls_x", leftDigitalKeyX, nx, bindings[PadButton.LS_LEFT], bindings[PadButton.LS_RIGHT])) {
                return false
            }
            leftDigitalKeyX = nx
        }
        if (ny != leftDigitalKeyY) {
            if (!switchDirectionalKey("ls_y", leftDigitalKeyY, ny, bindings[PadButton.LS_UP], bindings[PadButton.LS_DOWN])) {
                return false
            }
            leftDigitalKeyY = ny
        }
        return true
    }

    fun onRightStick(x: Float, y: Float, nowMs: Long): Boolean {
        rightStickRawX = x
        rightStickRawY = y
        if (isMenuMode) {
            return dispatch(MappingCommand.MenuSwipeVector(x, y, nowMs))
        }
        if (isRadialToolWheelActive) {
            return dispatch(MappingCommand.UpdateToolWheelVector(x, y))
        }
        if (rightCameraEnabled) {
            return dispatch(MappingCommand.UpdateCameraVector(x, y, nowMs))
        }
        val yAdj = if (config.tuning.invertRightY) -y else y
        val r = hypot(x, yAdj)
        val active = r > config.tuning.rightDeadZone
        val nx = if (!active) 0 else axisDirection(x / r.coerceAtLeast(1e-6f), rightDigitalKeyX)
        val ny = if (!active) 0 else axisDirection(yAdj / r.coerceAtLeast(1e-6f), rightDigitalKeyY)
        val bindings = effectiveBindings()
        if (nx != rightDigitalKeyX) {
            if (!switchDirectionalKey("rs_x", rightDigitalKeyX, nx, bindings[PadButton.RS_LEFT], bindings[PadButton.RS_RIGHT])) {
                return false
            }
            rightDigitalKeyX = nx
        }
        if (ny != rightDigitalKeyY) {
            if (!switchDirectionalKey("rs_y", rightDigitalKeyY, ny, bindings[PadButton.RS_UP], bindings[PadButton.RS_DOWN])) {
                return false
            }
            rightDigitalKeyY = ny
        }
        return true
    }

    fun tick(nowMs: Long): Boolean {
        if (config.tuning.mvpDirectMode) {
            return dispatch(MappingCommand.StepCamera(nowMs))
        }
        if (isMenuMode) {
            dispatch(MappingCommand.MenuMoveVector(leftStickRawX, leftStickRawY, nowMs))
            return dispatch(MappingCommand.MenuSwipeVector(rightStickRawX, rightStickRawY, nowMs))
        }
        val buttonsOk = if (config.tuning.pcSchemeEnabled) {
            stepPcScheme(nowMs)
        } else {
            actionEngine.tick(nowMs)
        }
        if (!buttonsOk) return false
        if (rightCameraEnabled) {
            return dispatch(MappingCommand.StepCamera(nowMs))
        }
        return true
    }

    fun toggleBuildMode(): Boolean {
        if (!releaseAll()) return false
        if (config.tuning.pcSchemeEnabled) {
            pcBuildMode = !pcBuildMode
            return true
        }
        val ok = actionEngine.toggleBuildMode()
        val eff = if (actionEngine.buildMode) config.tuning.buildModeOverrides else config.bindings
        rightCameraEnabled = isRightStickCamera(eff) || isRightStickCamera(config.bindings)
        return ok
    }

    fun exitMenuMode(nowMs: Long = clockMs()): Boolean {
        if (!isMenuMode) return true
        isMenuMode = false
        return dispatch(MappingCommand.SetMenuMode(active = false, nowMs = nowMs))
    }

    fun releaseAll(): Boolean {
        leftStickRawX = 0f
        leftStickRawY = 0f
        rightStickRawX = 0f
        rightStickRawY = 0f
        leftDigitalKeyX = 0
        leftDigitalKeyY = 0
        rightDigitalKeyX = 0
        rightDigitalKeyY = 0
        ltDigitalDown = false
        rtDigitalDown = false
        ltAnalogDown = false
        rtAnalogDown = false
        ltEffectiveDown = false
        rtEffectiveDown = false
        pcPressedButtons.clear()
        pcResolver.reset()
        pcHeldActions.clear()
        pcBuildMode = false
        pcToolGroup = 0
        isMenuMode = false
        leftTriggerProc.reset()
        rightTriggerProc.reset()
        val actionOk = actionEngine.releaseAll()
        val outOk = dispatch(MappingCommand.ReleaseAllOutputs)
        return actionOk && outOk
    }

    private fun handleMenuButton(button: GamepadButton, down: Boolean, nowMs: Long): Boolean {
        if (!down) return true
        return when (button) {
            GamepadButton.SOUTH -> {
                dispatch(MappingCommand.EmitFeedback(FeedbackEvent.ActionCue(HapticsEventKind.CONFIRM)))
                dispatch(MappingCommand.MenuConfirm)
            }
            GamepadButton.EAST -> {
                isMenuMode = false
                dispatch(MappingCommand.EmitFeedback(FeedbackEvent.MenuCursorToggled(false)))
                dispatch(MappingCommand.MenuCancel)
            }
            else -> true
        }
    }

    private fun syncTrigger(left: Boolean, nowMs: Long): Boolean {
        val desired = if (left) (ltDigitalDown || ltAnalogDown) else (rtDigitalDown || rtAnalogDown)
        val prev = if (left) ltEffectiveDown else rtEffectiveDown
        if (desired == prev) return true
        if (left) ltEffectiveDown = desired else rtEffectiveDown = desired
        val btn = if (left) GamepadButton.LT else GamepadButton.RT
        return dispatchButtonEdge(btn, desired, nowMs)
    }

    private fun dispatchButtonEdge(button: GamepadButton, down: Boolean, nowMs: Long): Boolean {
        if (config.tuning.mvpDirectMode) {
            return dispatchMvpDirectButton(button, down)
        }
        if (!config.tuning.pcSchemeEnabled) {
            return actionEngine.onButton(button, down, nowMs)
        }
        if (down) pcPressedButtons.add(button) else pcPressedButtons.remove(button)
        return stepPcScheme(nowMs)
    }

    /**
     * Minimal zero-latency direct pass-through for MVP verification:
     * zero chords, zero 350ms long-press wait, zero build-mode/menu-mode traps.
     * Pressing a core button immediately emits touch DOWN; releasing emits touch UP.
     */
    private fun dispatchMvpDirectButton(button: GamepadButton, down: Boolean): Boolean {
        val actionId = MVP_DIRECT_ACTIONS[button] ?: return true
        if (down) {
            dispatch(MappingCommand.EmitFeedback(ruleSet.feedbackForAction(actionId)))
        }
        if (button == GamepadButton.EAST) {
            val back = config.bindings[PadButton.CIRCLE]
            if (PadTouch.isPoint(back) &&
                (back == PadTouch.planet[PadButton.SQUARE] || back == config.bindings[PadButton.SQUARE])
            ) {
                return !down || dispatch(MappingCommand.TriggerSystemBack)
            }
            val resolved = ruleSet.resolveOutput(
                actionId = actionId,
                customBindings = config.bindings,
                fullTouch = true,
                hybridTouch = true,
            )
            if (resolved == ResolvedActionOutput.SystemBack) {
                return if (down) dispatch(MappingCommand.TriggerSystemBack) else true
            }
        }
        return dispatch(MappingCommand.SetGameActionHold(actionId, down = down))
    }

    private fun stepPcScheme(nowMs: Long): Boolean {
        val bindings = ruleSet.effectiveBindings(pcBuildMode, pcToolGroup)
        val frame = pcResolver.step(pcPressedButtons, bindings, nowMs)

        // 1) Release exited held actions
        val exited = pcHeldActions - frame.heldActions
        for (actionId in exited) {
            pcHeldActions.remove(actionId)
            if (!dispatch(MappingCommand.SetGameActionHold(actionId, down = false))) return false
        }

        // 2) Enter newly held actions (including 350ms LONG activations)
        val entered = frame.heldActions - pcHeldActions
        for (actionId in entered) {
            if (actionId == "tool_wheel" && config.tuning.pcFullTouch) {
                // Stop the previous relative swipe before the wheel takes the right stick.
                if (!dispatch(MappingCommand.StopCamera(nowMs))) return false
            }
            val resolved = ruleSet.resolveOutput(
                actionId = actionId,
                customBindings = config.bindings,
                fullTouch = config.tuning.pcFullTouch,
                hybridTouch = config.tuning.pcHybridTouch,
            )
            when (resolved) {
                ResolvedActionOutput.ToggleBuildMode -> {
                    for (held in pcHeldActions.toList()) {
                        if (!dispatch(MappingCommand.SetGameActionHold(held, down = false))) return false
                    }
                    pcHeldActions.clear()
                    pcHeldActions.add(actionId)
                    pcBuildMode = !pcBuildMode
                    dispatch(MappingCommand.EmitFeedback(FeedbackEvent.BuildModeChanged(pcBuildMode, pcToolGroup)))
                    return true
                }
                ResolvedActionOutput.CycleBuildToolGroup -> {
                    pcHeldActions.add(actionId)
                    pcToolGroup = (pcToolGroup + 1) % ruleSet.buildToolGroupCount.coerceAtLeast(1)
                    dispatch(MappingCommand.EmitFeedback(FeedbackEvent.BuildModeChanged(pcBuildMode, pcToolGroup)))
                }
                ResolvedActionOutput.SystemBack -> {
                    pcHeldActions.add(actionId)
                    dispatch(MappingCommand.EmitFeedback(ruleSet.feedbackForAction(actionId)))
                    if (!dispatch(MappingCommand.TriggerSystemBack)) return false
                }
                else -> {
                    pcHeldActions.add(actionId)
                    dispatch(MappingCommand.EmitFeedback(ruleSet.feedbackForAction(actionId)))
                    if (!dispatch(MappingCommand.SetGameActionHold(actionId, down = true))) return false
                    if (actionId == "tool_wheel" && isRadialToolWheelActive &&
                        hypot(rightStickRawX, rightStickRawY) > config.tuning.rightDeadZone
                    ) {
                        // Android can deliver the axes before LT in the very same report.
                        if (!dispatch(MappingCommand.UpdateToolWheelVector(rightStickRawX, rightStickRawY))) return false
                    }
                }
            }
        }

        // 3) Fire tapped actions
        for (actionId in frame.tappedActions) {
            val resolved = ruleSet.resolveOutput(
                actionId = actionId,
                customBindings = config.bindings,
                fullTouch = config.tuning.pcFullTouch,
                hybridTouch = config.tuning.pcHybridTouch,
            )
            when (resolved) {
                ResolvedActionOutput.ToggleBuildMode -> {
                    for (held in pcHeldActions.toList()) {
                        if (!dispatch(MappingCommand.SetGameActionHold(held, down = false))) return false
                    }
                    pcHeldActions.clear()
                    pcBuildMode = !pcBuildMode
                    dispatch(MappingCommand.EmitFeedback(FeedbackEvent.BuildModeChanged(pcBuildMode, pcToolGroup)))
                }
                ResolvedActionOutput.CycleBuildToolGroup -> {
                    pcToolGroup = (pcToolGroup + 1) % ruleSet.buildToolGroupCount.coerceAtLeast(1)
                    dispatch(MappingCommand.EmitFeedback(FeedbackEvent.BuildModeChanged(pcBuildMode, pcToolGroup)))
                }
                ResolvedActionOutput.SystemBack -> {
                    dispatch(MappingCommand.EmitFeedback(ruleSet.feedbackForAction(actionId)))
                    if (!dispatch(MappingCommand.TriggerSystemBack)) return false
                }
                else -> {
                    dispatch(MappingCommand.EmitFeedback(ruleSet.feedbackForAction(actionId)))
                    if (!dispatch(MappingCommand.TriggerGameActionTap(actionId))) return false
                }
            }
        }
        return true
    }

    private fun handleCustomEngineOutput(event: OutputEvent): Boolean = when (val target = event.target) {
        is OutputTarget.KeyOutput -> dispatch(MappingCommand.SetKey("btn_${target.keyCode}", target.keyCode, event.down))
        is OutputTarget.TouchPointOutput -> {
            val info = customButtonKeyBySlot[target.slotId]
            if (info != null) {
                dispatch(MappingCommand.SetCustomTouchHold(info.first, info.second, event.down))
            } else true
        }
        OutputTarget.ToggleBuildMode -> true
    }

    private fun switchDirectionalKey(
        axisTag: String,
        prev: Int,
        next: Int,
        negCode: Int,
        posCode: Int,
    ): Boolean {
        val oldCode = when {
            prev < 0 -> negCode
            prev > 0 -> posCode
            else -> 0
        }
        val newCode = when {
            next < 0 -> negCode
            next > 0 -> posCode
            else -> 0
        }
        if (oldCode != 0 && !PadTouch.isTouch(oldCode)) {
            if (!dispatch(MappingCommand.SetKey(axisTag, oldCode, false))) return false
        }
        if (newCode != 0 && !PadTouch.isTouch(newCode)) {
            if (!dispatch(MappingCommand.SetKey(axisTag, newCode, true))) return false
        }
        return true
    }

    private fun axisDirection(value: Float, previous: Int): Int {
        val enter = 0.35f
        val exit = 0.22f
        return when {
            value <= -(if (previous < 0) exit else enter) -> -1
            value >= (if (previous > 0) exit else enter) -> 1
            else -> 0
        }
    }

    private fun effectiveBindings(): PadBindings =
        if (actionEngine.buildMode && config.tuning.buildModeOverrides.overrides.isNotEmpty()) {
            config.tuning.buildModeOverrides
        } else {
            config.bindings
        }

    private fun isRightStickCamera(bindings: PadBindings): Boolean =
        listOf(PadButton.RS_UP, PadButton.RS_DOWN, PadButton.RS_LEFT, PadButton.RS_RIGHT)
            .any { bindings[it] in PadTouch.PAN_UP..PadTouch.PAN_RIGHT }

    private fun buildCustomRules(cfg: GameRuntimeConfig): List<ButtonBindingRule> {
        val map = listOf(
            PadButton.CROSS to GamepadButton.SOUTH,
            PadButton.CIRCLE to GamepadButton.EAST,
            PadButton.SQUARE to GamepadButton.WEST,
            PadButton.TRIANGLE to GamepadButton.NORTH,
            PadButton.L1 to GamepadButton.LB,
            PadButton.R1 to GamepadButton.RB,
            PadButton.L2 to GamepadButton.LT,
            PadButton.R2 to GamepadButton.RT,
            PadButton.UP to GamepadButton.DPAD_UP,
            PadButton.DOWN to GamepadButton.DPAD_DOWN,
            PadButton.LEFT to GamepadButton.DPAD_LEFT,
            PadButton.RIGHT to GamepadButton.DPAD_RIGHT,
            PadButton.OPTIONS to GamepadButton.START,
            PadButton.CREATE to GamepadButton.SELECT,
            PadButton.L3 to GamepadButton.L3,
            PadButton.R3 to GamepadButton.R3,
        )

        fun toRules(bindings: PadBindings, buildModeOnly: Boolean): List<ButtonBindingRule> =
            map.mapNotNull { (padBtn, gameBtn) ->
                if (cfg.buildModeToggleButton == gameBtn && !buildModeOnly) {
                    return@mapNotNull ButtonBindingRule(
                        button = gameBtn,
                        triggerType = ActionTriggerType.TAP,
                        output = OutputTarget.ToggleBuildMode,
                        buildModeOnly = false,
                    )
                }
                val code = if (buildModeOnly) bindings.overrides[padBtn] ?: return@mapNotNull null else bindings[padBtn]
                if (code == 0) return@mapNotNull null
                val target = when {
                    PadTouch.isPoint(code) -> {
                        val slotId = (if (buildModeOnly) SLOT_BUILD_CUSTOM_BASE else SLOT_CUSTOM_BASE) + padBtn.ordinal
                        customButtonKeyBySlot[slotId] = padBtn.name to buildModeOnly
                        // Mapping Engine stores ONLY symbolic slotId (zero screen coordinates!)
                        OutputTarget.TouchPointOutput(slotId = slotId, u = 0f, v = 0f)
                    }
                    !PadTouch.isTouch(code) -> OutputTarget.KeyOutput(code)
                    else -> return@mapNotNull null
                }
                ButtonBindingRule(
                    button = gameBtn,
                    triggerType = ActionTriggerType.HOLD,
                    output = target,
                    buildModeOnly = buildModeOnly,
                )
            }

        return toRules(cfg.bindings, buildModeOnly = false) +
            toRules(cfg.tuning.buildModeOverrides, buildModeOnly = true)
    }

    companion object {
        private const val SLOT_CUSTOM_BASE = 100
        private const val SLOT_BUILD_CUSTOM_BASE = 150

        private val MVP_DIRECT_ACTIONS: Map<GamepadButton, String> = mapOf(
            GamepadButton.SOUTH to "interact",
            GamepadButton.RT to "use_tool",
            GamepadButton.LB to "sprint",
            GamepadButton.WEST to "bag",
            GamepadButton.NORTH to "planet_build",
            GamepadButton.EAST to "close_ui",
        )
        private val MVP_DIRECT_BUTTONS: Set<GamepadButton> = MVP_DIRECT_ACTIONS.keys

        private val GAMEPAD_TO_PAD_BUTTON: Map<GamepadButton, PadButton> = mapOf(
            GamepadButton.SOUTH to PadButton.CROSS,
            GamepadButton.EAST to PadButton.CIRCLE,
            GamepadButton.WEST to PadButton.SQUARE,
            GamepadButton.NORTH to PadButton.TRIANGLE,
            GamepadButton.LB to PadButton.L1,
            GamepadButton.RB to PadButton.R1,
            GamepadButton.LT to PadButton.L2,
            GamepadButton.RT to PadButton.R2,
            GamepadButton.DPAD_UP to PadButton.UP,
            GamepadButton.DPAD_DOWN to PadButton.DOWN,
            GamepadButton.DPAD_LEFT to PadButton.LEFT,
            GamepadButton.DPAD_RIGHT to PadButton.RIGHT,
            GamepadButton.START to PadButton.OPTIONS,
            GamepadButton.SELECT to PadButton.CREATE,
            GamepadButton.L3 to PadButton.L3,
            GamepadButton.R3 to PadButton.R3,
        )
    }
}
