package io.petitpad.poc.mapping

import io.petitpad.poc.backend.EvdevCalibrationConfig
import io.petitpad.poc.backend.EvdevNormalizedEvent
import io.petitpad.poc.backend.GamepadTargetSpec
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.controller.HapticsEventKind
import io.petitpad.poc.feedback.FeedbackEngine
import io.petitpad.poc.feedback.FeedbackEvent
import io.petitpad.poc.input.Frame
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.GameRuleSet
import io.petitpad.poc.profile.MappingTuning
import io.petitpad.poc.profile.PadBindings
import io.petitpad.poc.profile.PadButton
import io.petitpad.poc.profile.PadTouch
import io.petitpad.poc.profile.PetitPlanetGameRuleSet
import io.petitpad.poc.profile.ResolvedActionOutput
import io.petitpad.poc.touch.LatencySnapshot
import io.petitpad.poc.touch.TouchExecutionSession
import io.petitpad.poc.touch.TouchGeometryConfig
import org.json.JSONArray
import org.json.JSONObject

data class GameRuntimeConfig(
    val bindings: PadBindings = PadBindings(),
    val tuning: MappingTuning = MappingTuning(),
    val analogLeftStick: Boolean = false,
    val leftCenterU: Float = 0.16f,
    val leftCenterV: Float = 0.72f,
    val leftRadiusFraction: Float = 0.14f,
    val leftSensitivity: Float = 1.0f,
    val targetSpec: GamepadTargetSpec = GamepadTargetSpec(),
    val buildModeToggleButton: GamepadButton? = null,
    val evdevCalibration: EvdevCalibrationConfig = EvdevCalibrationConfig(),
) {
    val usesTouchOutput: Boolean
        get() = analogLeftStick ||
            tuning.mvpDirectMode ||
            (tuning.pcSchemeEnabled && (tuning.pcHybridTouch || tuning.pcFullTouch)) ||
            bindings.wire().any(PadTouch::isTouch) ||
            tuning.buildModeOverrides.wire().any(PadTouch::isTouch)

    val tickIntervalMs: Long
        get() = when (tuning.refreshRateHz) {
            120 -> 8L
            90 -> 11L
            else -> 16L
        }

    fun toJson(): String = JSONObject().apply {
        put("bindings", JSONArray().apply { bindings.wire().forEach { put(it) } })
        put("buildOverrides", JSONArray().apply { tuning.buildModeOverrides.wire().forEach { put(it) } })
        put("leftDeadZone", tuning.leftDeadZone.toDouble())
        put("rightDeadZone", tuning.rightDeadZone.toDouble())
        put("maxOutput", tuning.maxOutput.toDouble())
        put("rightSensX", tuning.rightSensX.toDouble())
        put("rightSensY", tuning.rightSensY.toDouble())
        put("invertRightY", tuning.invertRightY)
        put("responseCurve", tuning.responseCurve.toDouble())
        put("triggerPress", tuning.triggerPressThreshold.toDouble())
        put("triggerRelease", tuning.triggerReleaseThreshold.toDouble())
        put("refreshRateHz", tuning.refreshRateHz)
        put("pcSchemeEnabled", tuning.pcSchemeEnabled)
        put("pcHybridTouch", tuning.pcHybridTouch)
        put("pcFullTouch", tuning.pcFullTouch)
        put("hapticsEnabled", tuning.hapticsEnabled)
        put("hapticsIntensity", tuning.hapticsIntensity.toDouble())
        put("showInGameHints", tuning.showInGameHints)
        put("showTouchDebugOverlay", tuning.showTouchDebugOverlay)
        put("mvpDirectMode", tuning.mvpDirectMode)
        put("analogLeft", analogLeftStick)
        put("leftCenterU", leftCenterU.toDouble())
        put("leftCenterV", leftCenterV.toDouble())
        put("leftRadius", leftRadiusFraction.toDouble())
        put("leftSens", leftSensitivity.toDouble())
        put("vid", targetSpec.vendorId)
        put("pid", targetSpec.productId)
        put("bus", targetSpec.preferredBusHex ?: "")
        put("deviceName", targetSpec.deviceName)
        put("buildToggle", buildModeToggleButton?.name ?: "")
        put("calLeftCenterX", evdevCalibration.leftCenterX.toDouble())
        put("calLeftCenterY", evdevCalibration.leftCenterY.toDouble())
        put("calRightCenterX", evdevCalibration.rightCenterX.toDouble())
        put("calRightCenterY", evdevCalibration.rightCenterY.toDouble())
        put("calLeftMinTravel", evdevCalibration.leftMinTravel.toDouble())
        put("calLeftMaxTravel", evdevCalibration.leftMaxTravel.toDouble())
        put("calRightMinTravel", evdevCalibration.rightMinTravel.toDouble())
        put("calRightMaxTravel", evdevCalibration.rightMaxTravel.toDouble())
        evdevCalibration.swapNintendoFace?.let { put("calSwapNintendo", it) }
    }.toString()

    companion object {
        fun fromProfile(profile: GameProfile, targetSpec: GamepadTargetSpec): GameRuntimeConfig {
            val effective = profile.forMapping()
            return GameRuntimeConfig(
                bindings = profile.buttons,
                tuning = profile.tuning,
                analogLeftStick = profile.analog,
                leftCenterU = effective.centerX,
                leftCenterV = effective.centerY,
                leftRadiusFraction = effective.radius,
                leftSensitivity = profile.sensitivity,
                targetSpec = targetSpec,
            )

        }

        fun fromJson(raw: String): GameRuntimeConfig {
            val obj = JSONObject(raw)
            fun intArray(key: String): IntArray {
                val arr = obj.getJSONArray(key)
                return IntArray(arr.length()) { arr.getInt(it) }
            }
            val bindings = PadBindings.fromWire(intArray("bindings"))
            val buildOverrides = if (obj.has("buildOverrides")) {
                PadBindings.fromWire(intArray("buildOverrides"))
            } else {
                PadBindings()
            }
            val hz = obj.optInt("refreshRateHz", 60).let { if (it in setOf(60, 90, 120)) it else 60 }
            val press = obj.optDouble("triggerPress", 0.35).toFloat().coerceIn(0.05f, 1.0f)
            val release = obj.optDouble("triggerRelease", 0.18).toFloat().coerceIn(0.0f, (press - 0.01f).coerceAtLeast(0f))
            val tuning = MappingTuning(
                leftDeadZone = obj.optDouble("leftDeadZone", 0.12).toFloat().coerceIn(0f, 0.8f),
                rightDeadZone = obj.optDouble("rightDeadZone", 0.15).toFloat().coerceIn(0f, 0.8f),
                maxOutput = obj.optDouble("maxOutput", 1.0).toFloat().coerceIn(0.1f, 1.0f),
                rightSensX = obj.optDouble("rightSensX", 1.0).toFloat().coerceIn(0.1f, 3.0f),
                rightSensY = obj.optDouble("rightSensY", 1.0).toFloat().coerceIn(0.1f, 3.0f),
                invertRightY = obj.optBoolean("invertRightY", false),
                responseCurve = obj.optDouble("responseCurve", 1.0).toFloat().coerceIn(0.5f, 3.0f),
                triggerPressThreshold = press,
                triggerReleaseThreshold = release,
                refreshRateHz = hz,
                buildModeOverrides = buildOverrides,
                pcSchemeEnabled = obj.optBoolean("pcSchemeEnabled", false),
                pcHybridTouch = obj.optBoolean("pcHybridTouch", true),
                pcFullTouch = obj.optBoolean("pcFullTouch", false),
                hapticsEnabled = obj.optBoolean("hapticsEnabled", true),
                hapticsIntensity = obj.optDouble("hapticsIntensity", 0.65).toFloat().coerceIn(0f, 1f),
                showInGameHints = obj.optBoolean("showInGameHints", true),
                showTouchDebugOverlay = obj.optBoolean("showTouchDebugOverlay", false),
                mvpDirectMode = obj.optBoolean("mvpDirectMode", false),
            )
            val bus = obj.optString("bus", "").takeIf { it.isNotBlank() }
            val toggle = obj.optString("buildToggle", "").takeIf { it.isNotBlank() }
                ?.let { runCatching { GamepadButton.valueOf(it) }.getOrNull() }
            val lMinT = obj.optDouble("calLeftMinTravel", 0.0).toFloat().coerceIn(0f, 0.6f)
            val lMaxT = obj.optDouble("calLeftMaxTravel", 1.0).toFloat().coerceIn((lMinT + 0.15f).coerceAtMost(1f), 1f)
            val rMinT = obj.optDouble("calRightMinTravel", 0.0).toFloat().coerceIn(0f, 0.6f)
            val rMaxT = obj.optDouble("calRightMaxTravel", 1.0).toFloat().coerceIn((rMinT + 0.15f).coerceAtMost(1f), 1f)
            val swapNintendo = if (obj.has("calSwapNintendo") && !obj.isNull("calSwapNintendo")) {
                obj.optBoolean("calSwapNintendo")
            } else null
            return GameRuntimeConfig(
                bindings = bindings,
                tuning = tuning,
                analogLeftStick = obj.optBoolean("analogLeft", false),
                leftCenterU = obj.optDouble("leftCenterU", 0.16).toFloat().coerceIn(0.05f, 0.95f),
                leftCenterV = obj.optDouble("leftCenterV", 0.72).toFloat().coerceIn(0.05f, 0.95f),
                leftRadiusFraction = obj.optDouble("leftRadius", 0.14).toFloat().coerceIn(0.02f, 0.30f),
                leftSensitivity = obj.optDouble("leftSens", 1.0).toFloat().coerceIn(0.1f, 3.0f),
                targetSpec = GamepadTargetSpec(
                    vendorId = obj.optInt("vid", 0),
                    productId = obj.optInt("pid", 0),
                    preferredBusHex = bus,
                    deviceName = obj.optString("deviceName", ""),
                ),
                buildModeToggleButton = toggle,
                evdevCalibration = EvdevCalibrationConfig(
                    leftCenterX = obj.optDouble("calLeftCenterX", 0.0).toFloat().coerceIn(-0.35f, 0.35f),
                    leftCenterY = obj.optDouble("calLeftCenterY", 0.0).toFloat().coerceIn(-0.35f, 0.35f),
                    rightCenterX = obj.optDouble("calRightCenterX", 0.0).toFloat().coerceIn(-0.35f, 0.35f),
                    rightCenterY = obj.optDouble("calRightCenterY", 0.0).toFloat().coerceIn(-0.35f, 0.35f),
                    leftMinTravel = lMinT,
                    leftMaxTravel = lMaxT,
                    rightMinTravel = rMinT,
                    rightMaxTravel = rMaxT,
                    swapNintendoFace = swapNintendo,
                ),
            )
        }
    }
}

/**
 * Facade orchestrator composing the strictly decoupled 5-layer architecture while maintaining
 * 100% backward compatibility with all existing callers and tests:
 * - Layer 2 · Mapping Engine ([MappingSession]): coordinate-free action/chord/mode resolution
 * - Layer 3 · Touch Engine ([TouchExecutionSession]): brand-free multi-touch/stick/camera/cursor geometry
 * - Layer 4 · Feedback Engine ([FeedbackEngine] / [onHaptics]): recognition-free tactile & trigger feedback
 * - Layer 5 · Game Profile ([GameRuleSet], default [PetitPlanetGameRuleSet]): game-specific action & coordinate rules
 */
internal class GameMappingRuntime(
    val config: GameRuntimeConfig,
    initialRect: ContentRect,
    private val clockMs: () -> Long,
    private val emitKey: (code: Int, down: Boolean) -> Boolean,
    private val emitTouchFrame: (Frame) -> Boolean,
    private val onHaptics: (HapticsEventKind) -> Unit = {},
    val supportsKeyEmission: Boolean = true,
    private val isForegroundGameActive: () -> Boolean = { true },
    private val onMenuCursorChanged: (visible: Boolean, x: Float, y: Float) -> Unit = { _, _, _ -> },
    private val ruleSet: GameRuleSet = PetitPlanetGameRuleSet,
    private val feedbackEngine: FeedbackEngine? = null,
    private val minTapDwellMs: Long = 0L,
    private val adaptiveHudPoints: Boolean = false,
    private val onSystemBack: (() -> Boolean)? = null,
    private val recenterGapMs: Long = 0L,
    private val stickEngageRampMs: Long = 0L,
) {
    private val touchSession = TouchExecutionSession(
        geometry = TouchGeometryConfig(
            leftCenterU = config.leftCenterU,
            leftCenterV = config.leftCenterV,
            leftRadiusFraction = config.leftRadiusFraction,
            leftDeadZone = config.tuning.leftDeadZone,
            leftSensitivity = config.leftSensitivity,
            maxOutput = config.tuning.maxOutput,
            rightDeadZone = config.tuning.rightDeadZone,
            rightSensX = config.tuning.rightSensX,
            rightSensY = config.tuning.rightSensY,
            invertRightY = config.tuning.invertRightY,
            responseCurve = config.tuning.responseCurve,
            leftStickAnchor = ruleSet.resolveDefaultLeftStickAnchor(
                leftCenterU = config.leftCenterU,
                leftCenterV = config.leftCenterV,
                fullTouchScheme = config.tuning.mvpDirectMode || (config.tuning.pcSchemeEnabled && config.tuning.pcFullTouch),
            ),
            minTapDwellMs = minTapDwellMs,
            adaptiveHudPoints = adaptiveHudPoints,
            recenterGapMs = recenterGapMs,
            stickEngageRampMs = stickEngageRampMs,
        ),
        initialRect = initialRect,
        clockMs = clockMs,
        emitTouchFrame = emitTouchFrame,
        isForegroundGameActive = isForegroundGameActive,
        onMenuCursorChanged = onMenuCursorChanged,
    )

    private val mappingSession = MappingSession(
        config = config,
        ruleSet = ruleSet,
        clockMs = clockMs,
        dispatch = ::executeCommand,
    )

    // Reference-counted key output layer shared across buttons + directional sticks
    private val keyHolders = linkedMapOf<Int, MutableSet<String>>()

    val contentRect: ContentRect get() = touchSession.contentRect
    val needsTick: Boolean get() = touchSession.hasPendingTouchWork || mappingSession.needsTick(touchSession.isCameraTouching)
    fun hasWorkDue(nowMs: Long): Boolean =
        touchSession.hasWorkDue(nowMs) || mappingSession.needsTick(touchSession.isCameraTouching)

    fun nextWorkDelayMs(nowMs: Long, defaultIntervalMs: Long = config.tickIntervalMs): Long {
        val touchDelay = if (touchSession.hasPendingTouchWork) {
            touchSession.nextWorkDelayMs(nowMs, defaultIntervalMs)
        } else {
            Long.MAX_VALUE
        }
        val mappingDelay = if (mappingSession.needsTick(touchSession.isCameraTouching)) {
            defaultIntervalMs
        } else {
            Long.MAX_VALUE
        }
        val minDelay = minOf(touchDelay, mappingDelay)
        return if (minDelay == Long.MAX_VALUE) defaultIntervalMs.coerceIn(1L, 40L) else minDelay.coerceIn(1L, 40L)
    }

    fun <T> runTouchBatch(block: () -> T): T = touchSession.runBatch(block)

    fun runTouchBatchStatus(block: () -> Boolean): Boolean = touchSession.runBatchStatus(block)

    val activeTouchCount: Int get() = touchSession.activeTouchCount
    val activeKeyCount: Int get() = keyHolders.size
    val buildMode: Boolean get() = mappingSession.buildMode
    val buildToolGroup: Int get() = mappingSession.buildToolGroup
    val isMenuMode: Boolean get() = mappingSession.isMenuMode
    val menuCursorActive: Boolean get() = touchSession.menuCursorActive
    val menuCursorX: Float get() = touchSession.menuCursorX
    val menuCursorY: Float get() = touchSession.menuCursorY

    fun exitMenuMode(): Boolean = mappingSession.exitMenuMode(clockMs())

    fun isButtonMapped(button: GamepadButton): Boolean = mappingSession.isButtonMapped(button)

    fun metricsSnapshot(): LatencySnapshot = touchSession.metricsSnapshot()

    fun updateContentRect(newRect: ContentRect): Boolean = touchSession.updateContentRect(newRect)

    fun toggleBuildMode(): Boolean = mappingSession.toggleBuildMode()

    fun onEvent(event: EvdevNormalizedEvent): Boolean = when (event) {
        is EvdevNormalizedEvent.ButtonChange -> mappingSession.onButton(event.button, event.down, event.timestampMs)
        is EvdevNormalizedEvent.LeftStick -> mappingSession.onLeftStick(event.x, event.y, event.timestampMs)
        is EvdevNormalizedEvent.RightStick -> mappingSession.onRightStick(event.x, event.y, event.timestampMs)
        is EvdevNormalizedEvent.TriggerChange -> mappingSession.onTrigger(event.left, event.value, event.timestampMs)
    }

    fun tick(nowMs: Long): Boolean = touchSession.runBatchStatus {
        val workOk = touchSession.stepPendingWork(nowMs)
        val mapOk = mappingSession.tick(nowMs)
        workOk && mapOk
    }

    fun releaseAll(): Boolean = mappingSession.releaseAll()

    private fun executeCommand(command: MappingCommand): Boolean = when (command) {
        is MappingCommand.SetKey -> setKeyHeld(command.sourceId, command.keyCode, command.down)
        is MappingCommand.SetGameActionHold -> executeGameActionHold(command.actionId, command.down)
        is MappingCommand.TriggerGameActionTap -> executeGameActionTap(command.actionId)
        MappingCommand.TriggerSystemBack -> executeSystemBack()
        is MappingCommand.SetCustomTouchHold -> executeCustomTouchHold(command.buttonKey, command.buildMode, command.down)
        is MappingCommand.UpdateMoveVector -> touchSession.updateMoveStick(command.x, command.y)
        is MappingCommand.UpdateCameraVector -> touchSession.updateCameraStick(command.x, command.y, command.nowMs)
        is MappingCommand.UpdateToolWheelVector -> executeToolWheelVector(command.x, command.y)
        is MappingCommand.StopCamera -> touchSession.stopCamera(command.nowMs)
        is MappingCommand.StepCamera -> touchSession.stepCamera(command.nowMs)
        is MappingCommand.SetMenuMode -> touchSession.setMenuMode(command.active, command.nowMs)
        is MappingCommand.MenuMoveVector -> touchSession.stepMenuMove(command.x, command.y, command.nowMs)
        is MappingCommand.MenuSwipeVector -> touchSession.stepMenuSwipe(command.x, command.y, command.nowMs)
        MappingCommand.MenuConfirm -> touchSession.tapMenuConfirm()
        MappingCommand.MenuCancel -> touchSession.cancelMenuMode()
        is MappingCommand.EmitFeedback -> {
            dispatchFeedback(command.event)
            true
        }
        MappingCommand.ReleaseAllOutputs -> releaseAllOutputs()
    }

    private fun executeGameActionHold(actionId: String, down: Boolean): Boolean {
        val output = ruleSet.resolveOutput(
            actionId = actionId,
            customBindings = config.bindings,
            fullTouch = config.tuning.mvpDirectMode || config.tuning.pcFullTouch,
            hybridTouch = config.tuning.mvpDirectMode || config.tuning.pcHybridTouch,
        )
        return when (output) {
            is ResolvedActionOutput.Keys -> {
                val seq = if (down) output.keyCodes else output.keyCodes.asReversed()
                var ok = true
                for (code in seq) {
                    if (!setKeyHeld("pc_hold_$actionId", code, down)) {
                        ok = false
                        if (down) break
                    }
                }
                ok
            }
            is ResolvedActionOutput.Touch ->
                touchSession.setActionSlot(
                    slotId = output.target.slotId,
                    u = output.target.u,
                    v = output.target.v,
                    down = down,
                    isUserCalibrated = output.target.isUserCalibrated,
                )
            ResolvedActionOutput.SystemBack -> if (down) executeSystemBack() else true
            ResolvedActionOutput.ToggleBuildMode,
            ResolvedActionOutput.CycleBuildToolGroup,
            ResolvedActionOutput.None -> true
        }
    }

    private fun executeGameActionTap(actionId: String): Boolean {
        val output = ruleSet.resolveOutput(
            actionId = actionId,
            customBindings = config.bindings,
            fullTouch = config.tuning.mvpDirectMode || config.tuning.pcFullTouch,
            hybridTouch = config.tuning.mvpDirectMode || config.tuning.pcHybridTouch,
        )
        return when (output) {
            is ResolvedActionOutput.Keys -> {
                val tag = "pc_tap_$actionId"
                val pressedCodes = mutableListOf<Int>()
                var ok = true
                for (code in output.keyCodes) {
                    if (setKeyHeld(tag, code, true)) {
                        pressedCodes.add(code)
                    } else {
                        ok = false
                        break
                    }
                }
                for (code in pressedCodes.asReversed()) {
                    if (!setKeyHeld(tag, code, false)) ok = false
                }
                ok
            }
            is ResolvedActionOutput.Touch ->
                touchSession.tapActionSlot(
                    slotId = output.target.slotId,
                    u = output.target.u,
                    v = output.target.v,
                    isUserCalibrated = output.target.isUserCalibrated,
                )
            ResolvedActionOutput.SystemBack -> executeSystemBack()
            ResolvedActionOutput.ToggleBuildMode,
            ResolvedActionOutput.CycleBuildToolGroup,
            ResolvedActionOutput.None -> true
        }
    }

    private fun executeToolWheelVector(x: Float, y: Float): Boolean {
        val output = ruleSet.resolveOutput(
            actionId = "tool_wheel",
            customBindings = config.bindings,
            fullTouch = config.tuning.mvpDirectMode || config.tuning.pcFullTouch,
            hybridTouch = config.tuning.mvpDirectMode || config.tuning.pcHybridTouch,
        )
        return if (output is ResolvedActionOutput.Touch) {
            touchSession.updateRadialSlot(
                slotId = output.target.slotId,
                centerU = output.target.u,
                centerV = output.target.v,
                x = x,
                y = y,
                isUserCalibrated = output.target.isUserCalibrated,
            )
        } else true
    }

    private fun executeSystemBack(): Boolean {
        onSystemBack?.let { return it() }
        if (supportsKeyEmission) {
            val downOk = setKeyHeld("pc_sys_back", android.view.KeyEvent.KEYCODE_BACK, true)
            val upOk = setKeyHeld("pc_sys_back", android.view.KeyEvent.KEYCODE_BACK, false)
            return downOk && upOk
        }
        return true
    }

    private fun executeCustomTouchHold(buttonKey: String, isBuildMode: Boolean, down: Boolean): Boolean {
        val padBtn = runCatching { PadButton.valueOf(buttonKey) }.getOrNull() ?: return true
        val bindings = if (isBuildMode) config.tuning.buildModeOverrides else config.bindings
        val code = if (isBuildMode) bindings.overrides[padBtn] ?: return true else bindings[padBtn]
        if (!PadTouch.isPoint(code)) return true
        val slotId = SLOT_BUTTON_BASE + padBtn.ordinal
        return touchSession.setActionSlot(slotId, PadTouch.x(code), PadTouch.y(code), down, isUserCalibrated = true)
    }

    private fun dispatchFeedback(event: FeedbackEvent) {
        feedbackEngine?.emit(event)
        val kind = when (event) {
            is FeedbackEvent.ActionCue -> event.kind
            is FeedbackEvent.BuildModeChanged -> HapticsEventKind.MENU
            is FeedbackEvent.MenuCursorToggled -> HapticsEventKind.MENU
            is FeedbackEvent.AdaptiveTriggerCue, FeedbackEvent.ClearAll -> null
        }
        if (kind != null) onHaptics(kind)
    }

    private fun setKeyHeld(sourceId: String, keyCode: Int, down: Boolean): Boolean {
        if (keyCode <= 0) return true
        if (!supportsKeyEmission) {
            emitKey(keyCode, down)
            return false
        }
        val holders = keyHolders.getOrPut(keyCode) { mutableSetOf() }
        return if (down) {
            val wasEmpty = holders.isEmpty()
            holders.add(sourceId)
            if (!wasEmpty) true else emitKey(keyCode, true).also { ok ->
                if (!ok) {
                    holders.remove(sourceId)
                    if (holders.isEmpty()) keyHolders.remove(keyCode)
                }
            }
        } else {
            holders.remove(sourceId)
            if (holders.isNotEmpty()) true
            else {
                keyHolders.remove(keyCode)
                emitKey(keyCode, false)
            }
        }
    }

    private fun releaseAllOutputs(): Boolean {
        val remainingKeys = keyHolders.keys.toList().asReversed()
        keyHolders.clear()
        var keysOk = true
        for (code in remainingKeys) {
            if (!emitKey(code, false)) keysOk = false
        }
        val touchOk = touchSession.resetMenuAndTouches()
        return keysOk && touchOk
    }

    companion object {
        private const val SLOT_BUTTON_BASE = 100
    }
}
