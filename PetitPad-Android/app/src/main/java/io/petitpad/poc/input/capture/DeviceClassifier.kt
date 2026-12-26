package io.petitpad.poc.input.capture

import android.view.InputDevice
import android.view.KeyEvent
import io.petitpad.poc.controller.ControllerDeviceRegistry
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.DeviceClassificationResult
import io.petitpad.poc.input.model.InputDeviceClass
import io.petitpad.poc.input.profile.DeviceProfile
import java.util.Locale

/**
 * Capability + event-verified device classifier.
 * Rules enforced:
 * 1. Never relies solely on `SOURCE_GAMEPAD || SOURCE_JOYSTICK`.
 * 2. Never unconditionally treats `SOURCE_KEYBOARD` as a gamepad.
 * 3. Suspected keyboard-like gamepads are separated from plain keyboards and require explicit user confirmation
 *    via [DeviceProfile.confirmedAsGamepad] before emitting game actions.
 * 4. System keys (volume, power, navigation, media) are strictly protected and never intercepted or learned.
 */
object DeviceClassifier {

    /**
     * System & navigation keys that PetitPad must NEVER intercept or bind to gamepad controls.
     */
    val SYSTEM_PROTECTED_KEYCODES: Set<Int> = setOf(
        KeyEvent.KEYCODE_VOLUME_UP,
        KeyEvent.KEYCODE_VOLUME_DOWN,
        KeyEvent.KEYCODE_VOLUME_MUTE,
        KeyEvent.KEYCODE_MUTE,
        KeyEvent.KEYCODE_POWER,
        KeyEvent.KEYCODE_SLEEP,
        KeyEvent.KEYCODE_WAKEUP,
        KeyEvent.KEYCODE_SOFT_SLEEP,
        KeyEvent.KEYCODE_HOME,
        KeyEvent.KEYCODE_BACK,
        KeyEvent.KEYCODE_APP_SWITCH,
        KeyEvent.KEYCODE_MENU,
        KeyEvent.KEYCODE_CAMERA,
        KeyEvent.KEYCODE_FOCUS,
        KeyEvent.KEYCODE_ASSIST,
        KeyEvent.KEYCODE_VOICE_ASSIST,
        KeyEvent.KEYCODE_NOTIFICATION,
        KeyEvent.KEYCODE_BRIGHTNESS_UP,
        KeyEvent.KEYCODE_BRIGHTNESS_DOWN,
        KeyEvent.KEYCODE_HEADSETHOOK,
        KeyEvent.KEYCODE_CALL,
        KeyEvent.KEYCODE_ENDCALL,
        KeyEvent.KEYCODE_MEDIA_PLAY,
        KeyEvent.KEYCODE_MEDIA_PAUSE,
        KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE,
        KeyEvent.KEYCODE_MEDIA_NEXT,
        KeyEvent.KEYCODE_MEDIA_PREVIOUS,
        KeyEvent.KEYCODE_MEDIA_STOP,
        KeyEvent.KEYCODE_SYSRQ,
    )

    val GAMEPAD_PROBE_KEYCODES: IntArray = intArrayOf(
        KeyEvent.KEYCODE_BUTTON_A,
        KeyEvent.KEYCODE_BUTTON_B,
        KeyEvent.KEYCODE_BUTTON_X,
        KeyEvent.KEYCODE_BUTTON_Y,
        KeyEvent.KEYCODE_BUTTON_L1,
        KeyEvent.KEYCODE_BUTTON_R1,
        KeyEvent.KEYCODE_BUTTON_START,
        KeyEvent.KEYCODE_BUTTON_SELECT,
    )

    val DPAD_PROBE_KEYCODES: IntArray = intArrayOf(
        KeyEvent.KEYCODE_DPAD_UP,
        KeyEvent.KEYCODE_DPAD_DOWN,
        KeyEvent.KEYCODE_DPAD_LEFT,
        KeyEvent.KEYCODE_DPAD_RIGHT,
    )

    val ALPHA_PROBE_KEYCODES: IntArray = intArrayOf(
        KeyEvent.KEYCODE_A,
        KeyEvent.KEYCODE_E,
        KeyEvent.KEYCODE_Q,
        KeyEvent.KEYCODE_SPACE,
        KeyEvent.KEYCODE_ENTER,
    )

    private val GAMEPAD_NAME_CLUES = listOf(
        "gamepad", "controller", "joystick", "joypad", "joy-con", "pro controller",
        "dualsense", "dualshock", "xbox", "8bitdo", "flydigi", "gamesir", "betop",
        "beitong", "pxn", "ipega", "mocute", "shanwan", "icade", "bsp-d", "easySMX".lowercase(Locale.ROOT),
        "gulikit", "bigbig won", "mobapad", "backbone", "kishi", "razer", "手柄",
    )

    private val AUXILIARY_SENSOR_OR_TOUCH_CLUES = listOf(
        "touchpad", "motion sensor", "imu", "accelerometer", "gyro",
        "audio", "headset", "touchscreen", "goodix", "fts_ts", "synaptics",
        "fingerprint", "gpio-keys", "qpnp_pon", "consumer control", "system control",
    )

    fun isSystemProtectedKey(keyCode: Int): Boolean = keyCode in SYSTEM_PROTECTED_KEYCODES

    fun isStandardGamepadKeyCode(keyCode: Int): Boolean = when (keyCode) {
        KeyEvent.KEYCODE_BUTTON_A,
        KeyEvent.KEYCODE_BUTTON_B,
        KeyEvent.KEYCODE_BUTTON_C,
        KeyEvent.KEYCODE_BUTTON_X,
        KeyEvent.KEYCODE_BUTTON_Y,
        KeyEvent.KEYCODE_BUTTON_Z,
        KeyEvent.KEYCODE_BUTTON_L1,
        KeyEvent.KEYCODE_BUTTON_R1,
        KeyEvent.KEYCODE_BUTTON_L2,
        KeyEvent.KEYCODE_BUTTON_R2,
        KeyEvent.KEYCODE_BUTTON_THUMBL,
        KeyEvent.KEYCODE_BUTTON_THUMBR,
        KeyEvent.KEYCODE_BUTTON_START,
        KeyEvent.KEYCODE_BUTTON_SELECT,
        KeyEvent.KEYCODE_BUTTON_MODE,
        in KeyEvent.KEYCODE_BUTTON_1..KeyEvent.KEYCODE_BUTTON_16 -> true
        else -> false
    }

    /**
     * Explains how [capabilities] is classified.
     * [observedGamepadKeyEvent] may be set true when runtime diagnostics have actually observed
     * gamepad keycodes coming from this device during the current connection.
     */
    fun classify(
        capabilities: DeviceCapabilities,
        observedGamepadKeyEvent: Boolean = false,
    ): DeviceClassificationResult {
        val reasons = mutableListOf<String>()
        val missing = mutableListOf<String>()
        val lowerName = capabilities.name.lowercase(Locale.ROOT)

        // 1. Virtual devices excluded by default
        if (capabilities.isVirtual || capabilities.deviceId < 0) {
            reasons.add("系统标记为虚拟输入设备（isVirtual=${capabilities.isVirtual}, id=${capabilities.deviceId}）")
            return DeviceClassificationResult(
                deviceClass = InputDeviceClass.VIRTUAL_DEVICE,
                reasons = reasons,
                missingCapabilities = listOf("非物理外设"),
                usableByDefault = false,
                canLearnAsGamepad = false,
            )
        }

        val hasGamepadSource = capabilities.supportsSource(InputDevice.SOURCE_GAMEPAD)
        val hasJoystickSource = capabilities.supportsSource(InputDevice.SOURCE_JOYSTICK)
        val hasKeyboardSource = capabilities.supportsSource(InputDevice.SOURCE_KEYBOARD)
        val hasDpadSource = capabilities.supportsSource(InputDevice.SOURCE_DPAD)
        val hasTouchscreen = capabilities.supportsSource(InputDevice.SOURCE_TOUCHSCREEN)
        val hasMouseOrPointer = capabilities.supportsSource(InputDevice.SOURCE_MOUSE) ||
            capabilities.supportsSource(InputDevice.SOURCE_TOUCHPAD) ||
            capabilities.supportsSource(InputDevice.SOURCE_STYLUS) ||
            capabilities.supportsSource(InputDevice.SOURCE_TRACKBALL)

        val knownVendor = ControllerDeviceRegistry.isKnownGamepadVendor(capabilities.vendorId)
        val nameSuggestsGamepad = GAMEPAD_NAME_CLUES.any { it in lowerName }
        val isAuxNode = AUXILIARY_SENSOR_OR_TOUCH_CLUES.any { it in lowerName }

        // 2. Auxiliary sibling nodes (DualSense Touchpad/IMU, touchscreen, fingerprint, gpio-keys)
        if (isAuxNode && !hasGamepadSource && !capabilities.hasGamepadKeys) {
            reasons.add("名称匹配辅助伴生节点或系统按键/传感器（${capabilities.name}）")
            return DeviceClassificationResult(
                deviceClass = InputDeviceClass.POINTER_DEVICE,
                reasons = reasons,
                missingCapabilities = listOf("无标准手柄按键与摇杆能力"),
                usableByDefault = false,
                canLearnAsGamepad = false,
            )
        }

        // 3. Pure pointer / touchscreen / mouse devices without gamepad or joystick capability
        if ((hasTouchscreen || hasMouseOrPointer) && !hasGamepadSource && !hasJoystickSource && !capabilities.hasGamepadKeys) {
            reasons.add("设备来源为指针/触控设备且无手柄按键或摇杆轴")
            return DeviceClassificationResult(
                deviceClass = InputDeviceClass.POINTER_DEVICE,
                reasons = reasons,
                missingCapabilities = listOf("缺少手柄按键", "缺少摇杆轴"),
                usableByDefault = false,
                canLearnAsGamepad = false,
            )
        }

        // 4. Confirmed game controller (capability-verified, not just a single source whitelist!)
        val confirmedByCapabilities = hasGamepadSource ||
            (hasJoystickSource && (capabilities.hasJoystickAxes || capabilities.hasHatAxes || capabilities.hasGamepadKeys)) ||
            (capabilities.hasGamepadKeys && (capabilities.hasJoystickAxes || capabilities.hasHatAxes || knownVendor)) ||
            (knownVendor && capabilities.hasJoystickAxes)

        if (confirmedByCapabilities) {
            if (hasGamepadSource) reasons.add("包含 SOURCE_GAMEPAD")
            if (hasJoystickSource) reasons.add("包含 SOURCE_JOYSTICK")
            if (capabilities.hasGamepadKeys) reasons.add("检测到标准手柄按键能力")
            if (capabilities.hasJoystickAxes) reasons.add("检测到有效摇杆轴（${capabilities.motionRanges.size} 项）")
            if (capabilities.hasHatAxes) reasons.add("检测到 HAT 方向轴")
            if (knownVendor) reasons.add("匹配已知手柄厂商 VID=0x${capabilities.vendorId.toString(16).uppercase(Locale.ROOT)}")
            if (!capabilities.hasJoystickAxes) missing.add("未报告模拟摇杆轴")
            if (!capabilities.hasGamepadKeys && !hasGamepadSource) missing.add("未报告标准手柄按键")
            return DeviceClassificationResult(
                deviceClass = InputDeviceClass.CONFIRMED_GAMEPAD,
                reasons = reasons,
                missingCapabilities = missing,
                usableByDefault = true,
                canLearnAsGamepad = true,
            )
        }

        // 5. Keyboard-reporting devices: carefully separate Suspected Keyboard Gamepad vs Plain Keyboard
        if (hasKeyboardSource || hasDpadSource || capabilities.keyboardType != InputDevice.KEYBOARD_TYPE_NONE) {
            val isNonAlphabeticKeyboard = capabilities.keyboardType == InputDevice.KEYBOARD_TYPE_NON_ALPHABETIC ||
                !capabilities.hasAlphaNumericKeys
            val suspectedKeyboardGamepad = capabilities.hasGamepadKeys ||
                observedGamepadKeyEvent ||
                knownVendor ||
                nameSuggestsGamepad ||
                (hasDpadSource && isNonAlphabeticKeyboard) ||
                (capabilities.hasDpadKeys && isNonAlphabeticKeyboard && capabilities.isExternal)

            if (suspectedKeyboardGamepad) {
                reasons.add("设备以键盘/方向键模式上报，但具备手柄特征（保守识别，需用户在测试页确认并学习映射）")
                if (capabilities.hasGamepadKeys || observedGamepadKeyEvent) reasons.add("检测到手柄键码能力/事件")
                if (knownVendor) reasons.add("厂商 VID 属于常见手柄品牌")
                if (nameSuggestsGamepad) reasons.add("设备名包含手柄特征词（${capabilities.name}）")
                if (isNonAlphabeticKeyboard) reasons.add("非完整字母键盘（keyboardType=${capabilities.keyboardType}）")
                missing.add("未上报 SOURCE_GAMEPAD / SOURCE_JOYSTICK")
                if (!capabilities.hasJoystickAxes) missing.add("无模拟摇杆轴（键盘模式手柄常见）")
                return DeviceClassificationResult(
                    deviceClass = InputDeviceClass.SUSPECTED_KEYBOARD_GAMEPAD,
                    reasons = reasons,
                    missingCapabilities = missing,
                    usableByDefault = false,
                    canLearnAsGamepad = true,
                )
            }

            // Plain physical keyboard -> NEVER auto-recognized as gamepad
            reasons.add("识别为普通键盘（SOURCE_KEYBOARD 且具备完整字母键，无手柄特征）")
            return DeviceClassificationResult(
                deviceClass = InputDeviceClass.PLAIN_KEYBOARD,
                reasons = reasons,
                missingCapabilities = listOf("普通键盘默认不作为游戏手柄"),
                usableByDefault = false,
                canLearnAsGamepad = false,
            )
        }

        // 6. Unknown physical device -> keep visible for diagnostics and optional user confirmation
        reasons.add("物理设备未命中已知手柄/键盘/鼠标规则，已保留至诊断列表")
        if (!capabilities.hasGamepadKeys) missing.add("未报告手柄按键")
        if (!capabilities.hasJoystickAxes) missing.add("未报告摇杆轴")
        return DeviceClassificationResult(
            deviceClass = InputDeviceClass.UNKNOWN_DEVICE,
            reasons = reasons,
            missingCapabilities = missing,
            usableByDefault = false,
            canLearnAsGamepad = true,
        )
    }

    /**
     * Determines whether a device is authorized to drive game mapping right now:
     * - [InputDeviceClass.CONFIRMED_GAMEPAD] -> allowed by default (unless profile explicitly exists; still allowed).
     * - [InputDeviceClass.SUSPECTED_KEYBOARD_GAMEPAD] / [InputDeviceClass.UNKNOWN_DEVICE] -> allowed ONLY when
     *   the user explicitly confirmed & saved a [DeviceProfile] with `confirmedAsGamepad = true`.
     * - [InputDeviceClass.PLAIN_KEYBOARD], [InputDeviceClass.POINTER_DEVICE], [InputDeviceClass.VIRTUAL_DEVICE] -> never allowed.
     */
    fun isAuthorizedForMapping(
        classification: DeviceClassificationResult,
        profile: DeviceProfile?,
    ): Boolean = when (classification.deviceClass) {
        InputDeviceClass.CONFIRMED_GAMEPAD -> true
        InputDeviceClass.SUSPECTED_KEYBOARD_GAMEPAD,
        InputDeviceClass.UNKNOWN_DEVICE -> profile?.confirmedAsGamepad == true
        InputDeviceClass.PLAIN_KEYBOARD,
        InputDeviceClass.POINTER_DEVICE,
        InputDeviceClass.VIRTUAL_DEVICE -> false
    }
}
