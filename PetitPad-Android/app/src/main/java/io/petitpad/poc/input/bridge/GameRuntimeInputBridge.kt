package io.petitpad.poc.input.bridge

import io.petitpad.poc.backend.EvdevCalibrationConfig
import io.petitpad.poc.backend.EvdevNormalizedEvent
import io.petitpad.poc.input.model.NormalizedInputEvent
import io.petitpad.poc.input.profile.DeviceProfile
import io.petitpad.poc.input.profile.DeviceProfileSource
import io.petitpad.poc.mapping.GameMappingRuntime
import io.petitpad.poc.mapping.GameRuntimeConfig
import kotlin.math.abs

/**
 * Compatibility adapter bridging the unified [NormalizedInputEvent] stream into the existing
 * [GameMappingRuntime] without modifying any《星布谷地》action IDs, chord semantics,
 * default bindings, or touch execution logic.
 *
 * Important: Passes range-normalized, Y-inverted pre-deadzone stick values (`rawX`, `rawY`)
 * when [runtimeAppliesOwnDeadzone] is true (default), preventing double deadzone clipping while
 * preserving exact existing game feel.
 */
internal object GameRuntimeInputBridge {

    /**
     * Merges optional per-device deadzone, sensitivity, curve, and trigger hysteresis calibration
     * from [deviceProfile] into [baseConfig] without altering game actions or bindings.
     *
     * - When [deviceProfile.source] is [DeviceProfileSource.AUTO_MATCHED], preserves non-default
     *   user GameProfile deadzones so auto-matching never clobbers an explicit game-level setting.
     * - When [normalizerAppliesAxisInvert] is `true` (e.g., Accessibility / InputNormalizer pipeline),
     *   `deviceProfile.axes.rightY?.invert` is already applied inside [AxisNormalizerEngine] and is
     *   NOT copied into `tuning.invertRightY`, preventing double-inversion.
     */
    fun applyDeviceCalibration(
        baseConfig: GameRuntimeConfig,
        deviceProfile: DeviceProfile?,
        normalizerAppliesAxisInvert: Boolean = true,
    ): GameRuntimeConfig {
        if (deviceProfile == null) return baseConfig
        val dz = deviceProfile.deadzone
        val tr = deviceProfile.trigger
        val isAutoOnly = deviceProfile.source == DeviceProfileSource.AUTO_MATCHED

        val useProfileLeftDz = !isAutoOnly || abs(baseConfig.tuning.leftDeadZone - 0.12f) < 1e-4f
        val useProfileRightDz = !isAutoOnly || abs(baseConfig.tuning.rightDeadZone - 0.15f) < 1e-4f

        val press = maxOf(tr.leftActivation, tr.rightActivation).coerceIn(0.05f, 1.0f)
        val release = minOf(tr.leftRelease, tr.rightRelease).coerceIn(0.0f, (press - 0.01f).coerceAtLeast(0f))
        val effectiveInvertRightY = if (normalizerAppliesAxisInvert) {
            baseConfig.tuning.invertRightY
        } else {
            deviceProfile.axes.rightY?.invert ?: baseConfig.tuning.invertRightY
        }
        return baseConfig.copy(
            leftSensitivity = if (isAutoOnly) baseConfig.leftSensitivity else dz.leftSensitivity.coerceIn(0.1f, 3.0f),
            tuning = baseConfig.tuning.copy(
                leftDeadZone = if (useProfileLeftDz) dz.leftDeadzone.coerceIn(0f, 0.8f) else baseConfig.tuning.leftDeadZone,
                rightDeadZone = if (useProfileRightDz) dz.rightDeadzone.coerceIn(0f, 0.8f) else baseConfig.tuning.rightDeadZone,
                rightSensX = if (isAutoOnly) baseConfig.tuning.rightSensX else (baseConfig.tuning.rightSensX * dz.rightSensitivity).coerceIn(0.1f, 3.0f),
                rightSensY = if (isAutoOnly) baseConfig.tuning.rightSensY else (baseConfig.tuning.rightSensY * dz.rightSensitivity).coerceIn(0.1f, 3.0f),
                responseCurve = if (isAutoOnly) baseConfig.tuning.responseCurve else dz.rightCurve.coerceIn(0.5f, 3.0f),
                invertRightY = effectiveInvertRightY,
                triggerPressThreshold = if (isAutoOnly) baseConfig.tuning.triggerPressThreshold else press,
                triggerReleaseThreshold = if (isAutoOnly) baseConfig.tuning.triggerReleaseThreshold else release,
            ),
            evdevCalibration = EvdevCalibrationConfig(
                leftCenterX = (deviceProfile.axes.leftX?.centerOffset?.takeIf { it != 0f } ?: dz.leftCenterX).coerceIn(-0.35f, 0.35f),
                leftCenterY = (deviceProfile.axes.leftY?.centerOffset?.takeIf { it != 0f } ?: dz.leftCenterY).coerceIn(-0.35f, 0.35f),
                rightCenterX = (deviceProfile.axes.rightX?.centerOffset?.takeIf { it != 0f } ?: dz.rightCenterX).coerceIn(-0.35f, 0.35f),
                rightCenterY = (deviceProfile.axes.rightY?.centerOffset?.takeIf { it != 0f } ?: dz.rightCenterY).coerceIn(-0.35f, 0.35f),
                leftMinTravel = tr.leftMinTravel.coerceIn(0f, 0.6f),
                leftMaxTravel = tr.leftMaxTravel.coerceIn((tr.leftMinTravel + 0.15f).coerceAtMost(1f), 1f),
                rightMinTravel = tr.rightMinTravel.coerceIn(0f, 0.6f),
                rightMaxTravel = tr.rightMaxTravel.coerceIn((tr.rightMinTravel + 0.15f).coerceAtMost(1f), 1f),
                swapNintendoFace = deviceProfile.swapNintendoFace,
            ),
        )
    }

    /**
     * Dispatches a list of [NormalizedInputEvent]s in strict order into [runtime].
     * Returns `true` if all dispatched events succeeded.
     */
    fun dispatchAll(
        events: List<NormalizedInputEvent>,
        runtime: GameMappingRuntime,
        runtimeAppliesOwnDeadzone: Boolean = true,
    ): Boolean {
        if (events.isEmpty()) return true
        if (events.size == 1) {
            return dispatch(events[0], runtime, runtimeAppliesOwnDeadzone)
        }
        return runtime.runTouchBatchStatus {
            var allOk = true
            for (ev in events) {
                if (!dispatch(ev, runtime, runtimeAppliesOwnDeadzone)) {
                    allOk = false
                }
            }
            allOk
        }
    }

    fun dispatch(
        event: NormalizedInputEvent,
        runtime: GameMappingRuntime,
        runtimeAppliesOwnDeadzone: Boolean = true,
    ): Boolean = when (event) {
        is NormalizedInputEvent.ButtonEvent -> {
            val gb = event.button.toGamepadButton() ?: return true
            runtime.onEvent(EvdevNormalizedEvent.ButtonChange(gb, event.isDown, event.eventTimeMs))
        }

        is NormalizedInputEvent.StickEvent -> {
            val x = if (runtimeAppliesOwnDeadzone) event.rawX else event.x
            val y = if (runtimeAppliesOwnDeadzone) event.rawY else event.y
            if (event.isLeft) {
                runtime.onEvent(EvdevNormalizedEvent.LeftStick(x, y, event.eventTimeMs))
            } else {
                runtime.onEvent(EvdevNormalizedEvent.RightStick(x, y, event.eventTimeMs))
            }
        }

        is NormalizedInputEvent.TriggerEvent -> {
            // Digital triggers emit a paired ButtonEvent(L2/R2) on edge transitions.
            // On release (active == false), also sync TriggerChange so MappingSession's analog
            // latch can NEVER stick after an analog-first -> digital-hold -> analog-zero -> digital-up sequence!
            if (event.isDigital) {
                if (!event.active) {
                    runtime.onEvent(EvdevNormalizedEvent.TriggerChange(event.isLeft, event.value, event.eventTimeMs))
                } else true
            } else {
                runtime.onEvent(EvdevNormalizedEvent.TriggerChange(event.isLeft, event.value, event.eventTimeMs))
            }
        }

        is NormalizedInputEvent.HatEvent -> {
            // Individual D-pad edges are already arbitrated and emitted as ButtonEvent(fromHat=true).
            true
        }

        is NormalizedInputEvent.StateResetEvent -> {
            runtime.releaseAll()
        }
    }
}
