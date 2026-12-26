package io.petitpad.poc.input.normalize

import android.view.KeyEvent
import io.petitpad.poc.controller.ControllerProfile
import io.petitpad.poc.input.capture.DeviceClassifier
import io.petitpad.poc.input.model.DeviceClassificationResult
import io.petitpad.poc.input.model.InputDeviceClass
import io.petitpad.poc.input.model.InputDisposition
import io.petitpad.poc.input.model.StandardButton
import io.petitpad.poc.input.profile.DeviceProfile

sealed interface ButtonLookupResult {
    data class Mapped(val button: StandardButton, val fromLearnedProfile: Boolean) : ButtonLookupResult
    data class Ignored(val disposition: InputDisposition, val reason: String) : ButtonLookupResult
    data class UnknownKey(val rawKeyCode: Int, val rawScanCode: Int, val reason: String) : ButtonLookupResult
}

/**
 * Normalizes raw Android KeyEvents (`keyCode` + `scanCode`) to [StandardButton]:
 * 1. Never intercepts system-protected keys (volume, power, navigation, media).
 * 2. Applies learned button bindings ONLY when [DeviceProfile.confirmedAsGamepad] AND
 *    [DeviceProfile.enableLearnedButtons] are both explicitly enabled by the user.
 * 3. Never auto-maps plain keyboard WASD/Space/Enter to gamepad buttons.
 * 4. Preserves unknown keycodes in [ButtonLookupResult.UnknownKey] for diagnostics & learning.
 */
object ButtonNormalizer {

    fun lookup(
        rawKeyCode: Int,
        rawScanCode: Int,
        classification: DeviceClassificationResult,
        controllerProfile: ControllerProfile,
        deviceProfile: DeviceProfile?,
    ): ButtonLookupResult {
        // 1. System keys are strictly protected across ALL device classes
        if (DeviceClassifier.isSystemProtectedKey(rawKeyCode)) {
            return ButtonLookupResult.Ignored(
                InputDisposition.IGNORED_SYSTEM_KEY,
                "系统保护键（keyCode=$rawKeyCode）绝不拦截",
            )
        }

        // 2. Check authorization for mapping
        if (!DeviceClassifier.isAuthorizedForMapping(classification, deviceProfile)) {
            val disposition = when (classification.deviceClass) {
                InputDeviceClass.SUSPECTED_KEYBOARD_GAMEPAD,
                InputDeviceClass.UNKNOWN_DEVICE -> InputDisposition.IGNORED_DEVICE_UNCONFIRMED
                else -> InputDisposition.IGNORED_DEVICE_EXCLUDED
            }
            return ButtonLookupResult.Ignored(
                disposition,
                "设备分类为 ${classification.deviceClass.title}，尚未由用户确认为手柄",
            )
        }

        // 3. Learned per-device button mappings (ONLY when explicitly enabled!)
        if (deviceProfile != null && deviceProfile.enableLearnedButtons && deviceProfile.buttons.isNotEmpty()) {
            // Priority A: exact keyCode + scanCode match
            deviceProfile.buttons.entries.firstOrNull { (_, binding) ->
                binding.keyCode != null && binding.keyCode > 0 &&
                    binding.scanCode != null && binding.scanCode > 0 &&
                    binding.keyCode == rawKeyCode && binding.scanCode == rawScanCode
            }?.let { return ButtonLookupResult.Mapped(it.key, fromLearnedProfile = true) }

            // Priority B: keyCode-only or scanCode-only learned match
            deviceProfile.buttons.entries.firstOrNull { (_, binding) ->
                binding.matches(rawKeyCode, rawScanCode)
            }?.let { return ButtonLookupResult.Mapped(it.key, fromLearnedProfile = true) }
        }

        // 4. Standard Android gamepad & D-pad keycodes
        val swapNintendo = deviceProfile?.swapNintendoFace ?: controllerProfile.layout.swapFaceNintendo
        val standard = mapStandardKeyCode(rawKeyCode, swapNintendo)
        if (standard != null) {
            return ButtonLookupResult.Mapped(standard, fromLearnedProfile = false)
        }

        // 5. Unknown keycode: never swallow silently, return for diagnostic reporting & learning
        return ButtonLookupResult.UnknownKey(
            rawKeyCode = rawKeyCode,
            rawScanCode = rawScanCode,
            reason = "未映射键码 keyCode=$rawKeyCode scanCode=$rawScanCode",
        )
    }

    fun mapStandardKeyCode(keyCode: Int, swapNintendoFace: Boolean = false): StandardButton? = when (keyCode) {
        KeyEvent.KEYCODE_BUTTON_A -> if (swapNintendoFace) StandardButton.EAST else StandardButton.SOUTH
        KeyEvent.KEYCODE_BUTTON_B -> if (swapNintendoFace) StandardButton.SOUTH else StandardButton.EAST
        KeyEvent.KEYCODE_BUTTON_X -> if (swapNintendoFace) StandardButton.NORTH else StandardButton.WEST
        KeyEvent.KEYCODE_BUTTON_Y -> if (swapNintendoFace) StandardButton.WEST else StandardButton.NORTH
        KeyEvent.KEYCODE_BUTTON_L1 -> StandardButton.L1
        KeyEvent.KEYCODE_BUTTON_R1 -> StandardButton.R1
        KeyEvent.KEYCODE_BUTTON_L2 -> StandardButton.L2
        KeyEvent.KEYCODE_BUTTON_R2 -> StandardButton.R2
        KeyEvent.KEYCODE_BUTTON_THUMBL -> StandardButton.L3
        KeyEvent.KEYCODE_BUTTON_THUMBR -> StandardButton.R3
        KeyEvent.KEYCODE_BUTTON_START -> StandardButton.START
        KeyEvent.KEYCODE_BUTTON_SELECT -> StandardButton.BACK
        KeyEvent.KEYCODE_BUTTON_MODE -> StandardButton.GUIDE
        KeyEvent.KEYCODE_DPAD_UP -> StandardButton.DPAD_UP
        KeyEvent.KEYCODE_DPAD_DOWN -> StandardButton.DPAD_DOWN
        KeyEvent.KEYCODE_DPAD_LEFT -> StandardButton.DPAD_LEFT
        KeyEvent.KEYCODE_DPAD_RIGHT -> StandardButton.DPAD_RIGHT
        // Generic HID numbered buttons fallback (when Android reports generic button indices)
        KeyEvent.KEYCODE_BUTTON_1 -> StandardButton.SOUTH
        KeyEvent.KEYCODE_BUTTON_2 -> StandardButton.EAST
        KeyEvent.KEYCODE_BUTTON_3 -> StandardButton.WEST
        KeyEvent.KEYCODE_BUTTON_4 -> StandardButton.NORTH
        KeyEvent.KEYCODE_BUTTON_5 -> StandardButton.L1
        KeyEvent.KEYCODE_BUTTON_6 -> StandardButton.R1
        KeyEvent.KEYCODE_BUTTON_7 -> StandardButton.L2
        KeyEvent.KEYCODE_BUTTON_8 -> StandardButton.R2
        KeyEvent.KEYCODE_BUTTON_9 -> StandardButton.BACK
        KeyEvent.KEYCODE_BUTTON_10 -> StandardButton.START
        KeyEvent.KEYCODE_BUTTON_11 -> StandardButton.L3
        KeyEvent.KEYCODE_BUTTON_12 -> StandardButton.R3
        else -> null
    }
}
