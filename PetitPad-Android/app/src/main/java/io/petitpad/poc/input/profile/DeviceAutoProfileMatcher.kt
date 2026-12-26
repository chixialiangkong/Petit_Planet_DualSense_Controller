package io.petitpad.poc.input.profile

import io.petitpad.poc.input.normalize.AxisNormalizerEngine
import android.view.InputDevice
import android.view.MotionEvent
import io.petitpad.poc.controller.ButtonLayoutFamily
import io.petitpad.poc.controller.ControllerDeviceRegistry
import io.petitpad.poc.controller.ControllerProfile
import io.petitpad.poc.input.capture.DeviceClassifier
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.InputCodeNames
import io.petitpad.poc.input.model.InputDeviceClass

enum class AutoMatchConfidence(val label: String) {
    EXACT_MODEL("精确型号匹配"),
    BRAND_FAMILY("品牌系列匹配"),
    STANDARD_HID_AUTO("标准 HID 自动适配"),
    NEEDS_USER_LEARNING("需用户确认/学习"),
    NOT_APPLICABLE("非手柄设备"),
}

data class AutoMatchResult(
    val profile: DeviceProfile,
    val controllerProfile: ControllerProfile,
    val confidence: AutoMatchConfidence,
    val summary: String,
)

/**
 * Automatically identifies controller brand/model and synthesizes an out-of-the-box [DeviceProfile]
 * based on hardware VID:PID, input capabilities, and actual MotionRanges so players never need
 * to manually inspect axis numbers or keycodes for mainstream Bluetooth/USB gamepads.
 *
 * Strictly preserves safety:
 * - Never auto-confirms `SUSPECTED_KEYBOARD_GAMEPAD`, `UNKNOWN_DEVICE`, or `PLAIN_KEYBOARD`.
 * - Never overwrites an existing user-saved profile unless the user explicitly resets/re-matches.
 */
object DeviceAutoProfileMatcher {

    fun match(
        capabilities: DeviceCapabilities,
        observedGamepadKeyEvent: Boolean = false,
    ): AutoMatchResult {
        val classification = DeviceClassifier.classify(capabilities, observedGamepadKeyEvent)
        val availableAxes = capabilities.availableAxes()
        val hasAnalogTriggers = availableAxes.any {
            it == MotionEvent.AXIS_LTRIGGER ||
                it == MotionEvent.AXIS_RTRIGGER ||
                it == MotionEvent.AXIS_BRAKE ||
                it == MotionEvent.AXIS_GAS
        }
        val controllerProfile = ControllerDeviceRegistry.resolve(
            vendorId = capabilities.vendorId,
            productId = capabilities.productId,
            deviceName = capabilities.name,
            hasAnalogTriggers = hasAnalogTriggers,
            hasGamepadSource = capabilities.supportsSource(InputDevice.SOURCE_GAMEPAD) || capabilities.hasGamepadKeys,
            hasJoystickAxes = capabilities.hasJoystickAxes,
        )

        val isConfirmedGamepad = classification.deviceClass == InputDeviceClass.CONFIRMED_GAMEPAD
        val confidence = when {
            classification.deviceClass == InputDeviceClass.PLAIN_KEYBOARD ||
                classification.deviceClass == InputDeviceClass.POINTER_DEVICE ||
                classification.deviceClass == InputDeviceClass.VIRTUAL_DEVICE -> AutoMatchConfidence.NOT_APPLICABLE
            !isConfirmedGamepad -> AutoMatchConfidence.NEEDS_USER_LEARNING
            ControllerDeviceRegistry.isKnownGamepadVendor(capabilities.vendorId) &&
                controllerProfile.brand != "HID" -> {
                if (controllerProfile.vendorId == capabilities.vendorId &&
                    controllerProfile.productId == capabilities.productId &&
                    !controllerProfile.modelName.endsWith("手柄")
                ) AutoMatchConfidence.EXACT_MODEL
                else AutoMatchConfidence.BRAND_FAMILY
            }
            else -> AutoMatchConfidence.STANDARD_HID_AUTO
        }

        val resolved = AxisNormalizerEngine.resolveAxes(capabilities, controllerProfile)
        val leftXAxis = resolved.leftX?.axis
        val leftYAxis = resolved.leftY?.axis
        val rightXAxis = resolved.rightX?.axis
        val rightYAxis = resolved.rightY?.axis
        val leftTriggerAxis = resolved.leftTriggerCandidates.firstOrNull()?.axis
        val rightTriggerAxis = resolved.rightTriggerCandidates.firstOrNull()?.axis
        val hatXAxis = resolved.hatX?.axis
        val hatYAxis = resolved.hatY?.axis

        val axesConfig = AxisMappingConfig(
            leftX = leftXAxis?.let { AxisBinding(it, invert = false) },
            leftY = leftYAxis?.let { AxisBinding(it, invert = controllerProfile.invertLeftY) },
            rightX = rightXAxis?.let { AxisBinding(it, invert = false) },
            rightY = rightYAxis?.let { AxisBinding(it, invert = controllerProfile.invertRightY) },
            leftTrigger = leftTriggerAxis?.let { AxisBinding(it, invert = false) },
            rightTrigger = rightTriggerAxis?.let { AxisBinding(it, invert = false) },
            hatX = hatXAxis?.let { AxisBinding(it, invert = false) },
            hatY = hatYAxis?.let { AxisBinding(it, invert = false) },
        )

        // Tailored default stick deadzones by controller family (preserving default 12%/15% baseline)
        val lowerName = capabilities.name.lowercase()
        val isHallEffectHint = "kk3" in lowerName || "kingkong" in lowerName || "gulikit" in lowerName ||
            "vader 4" in lowerName || "apex 4" in lowerName || "cyclone" in lowerName || "nova" in lowerName
        val leftDz = if (isHallEffectHint) 0.08f else 0.12f
        val rightDz = if (isHallEffectHint) 0.10f else 0.15f

        val triggerLabel = when {
            leftTriggerAxis != null || rightTriggerAxis != null ->
                "模拟扳机 ${listOfNotNull(leftTriggerAxis, rightTriggerAxis).joinToString("/") { InputCodeNames.axisName(it) }}"
            controllerProfile.digitalTriggersOnly -> "数字扳机 L2/R2"
            else -> "数字/自动扳机"
        }
        val rightStickLabel = if (rightXAxis != null && rightYAxis != null) {
            "右摇杆 ${InputCodeNames.axisName(rightXAxis)}/${InputCodeNames.axisName(rightYAxis)}"
        } else "无模拟右摇杆"

        val summary = when (confidence) {
            AutoMatchConfidence.NOT_APPLICABLE -> "非手柄设备（${classification.deviceClass.title}）"
            AutoMatchConfidence.NEEDS_USER_LEARNING ->
                "${classification.deviceClass.title} · 需确认并学习按键（默认不自动映射）"
            else ->
                "${controllerProfile.brand} ${controllerProfile.modelName} · ${controllerProfile.layout.title} 布局 · " +
                    "$rightStickLabel · $triggerLabel · 死区 ${(leftDz * 100).toInt()}%/${(rightDz * 100).toInt()}%"
        }

        val profile = DeviceProfile(
            profileVersion = DeviceProfile.CURRENT_VERSION,
            deviceSignature = capabilities.deviceSignature,
            displayName = controllerProfile.modelName.ifBlank { capabilities.name.ifBlank { "Controller" } },
            confirmedAsGamepad = isConfirmedGamepad,
            enableLearnedButtons = false,
            swapNintendoFace = if (controllerProfile.layout == ButtonLayoutFamily.NINTENDO) true else null,
            buttons = emptyMap(),
            axes = axesConfig,
            deadzone = StickCalibrationConfig(
                leftDeadzone = leftDz,
                rightDeadzone = rightDz,
                leftCurve = 1.0f,
                rightCurve = 1.0f,
                leftSensitivity = 1.0f,
                rightSensitivity = 1.0f,
                enableDriftGuard = false,
            ),
            trigger = TriggerCalibrationConfig(
                leftActivation = 0.35f,
                leftRelease = 0.18f,
                rightActivation = 0.35f,
                rightRelease = 0.18f,
                leftMinTravel = 0f,
                leftMaxTravel = 1f,
                rightMinTravel = 0f,
                rightMaxTravel = 1f,
            ),
            source = DeviceProfileSource.AUTO_MATCHED,
            matchedModel = "${controllerProfile.brand} ${controllerProfile.modelName}".trim(),
            matchSummary = summary,
        )

        return AutoMatchResult(
            profile = profile,
            controllerProfile = controllerProfile,
            confidence = confidence,
            summary = summary,
        )
    }

    /**
     * Resolves the effective profile for a device:
     * returns the persisted user-calibrated profile if present, otherwise returns the auto-matched profile.
     */
    fun resolveEffectiveProfile(
        capabilities: DeviceCapabilities,
        store: DeviceProfileFileStore?,
        observedGamepadKeyEvent: Boolean = false,
    ): Pair<DeviceProfile, AutoMatchResult> {
        val auto = match(capabilities, observedGamepadKeyEvent)
        val saved = store?.load(capabilities.deviceSignature)
        return if (saved != null) saved to auto else auto.profile to auto
    }


}
