package io.petitpad.poc.input.model

import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import io.petitpad.poc.controller.GamepadButton
import java.util.Locale

/**
 * Unified standard controller button enumeration covering face buttons, shoulders, triggers,
 * thumbsticks, system buttons, D-pad, touchpad (when reported by device/API), and unknown fallback.
 */
enum class StandardButton(val label: String) {
    SOUTH("A / ×"),
    EAST("B / ○"),
    WEST("X / □"),
    NORTH("Y / △"),
    L1("L1 / LB"),
    R1("R1 / RB"),
    L2("L2 / LT"),
    R2("R2 / RT"),
    L3("L3"),
    R3("R3"),
    START("Start / Options"),
    BACK("Back / Select"),
    GUIDE("Guide / PS"),
    SHARE("Share / Create"),
    DPAD_UP("方向键 ↑"),
    DPAD_DOWN("方向键 ↓"),
    DPAD_LEFT("方向键 ←"),
    DPAD_RIGHT("方向键 →"),
    TOUCHPAD("触控板"),
    UNKNOWN("未知按键");

    fun toGamepadButton(): GamepadButton? = when (this) {
        SOUTH -> GamepadButton.SOUTH
        EAST -> GamepadButton.EAST
        WEST -> GamepadButton.WEST
        NORTH -> GamepadButton.NORTH
        L1 -> GamepadButton.LB
        R1 -> GamepadButton.RB
        L2 -> GamepadButton.LT
        R2 -> GamepadButton.RT
        L3 -> GamepadButton.L3
        R3 -> GamepadButton.R3
        START -> GamepadButton.START
        BACK, SHARE -> GamepadButton.SELECT
        GUIDE -> GamepadButton.GUIDE
        DPAD_UP -> GamepadButton.DPAD_UP
        DPAD_DOWN -> GamepadButton.DPAD_DOWN
        DPAD_LEFT -> GamepadButton.DPAD_LEFT
        DPAD_RIGHT -> GamepadButton.DPAD_RIGHT
        TOUCHPAD, UNKNOWN -> null
    }

    companion object {
        val LEARNABLE_BUTTONS: List<StandardButton> = listOf(
            SOUTH, EAST, WEST, NORTH,
            L1, R1, L2, R2,
            L3, R3,
            START, BACK, GUIDE, SHARE,
            DPAD_UP, DPAD_DOWN, DPAD_LEFT, DPAD_RIGHT,
            TOUCHPAD,
        )

        fun fromGamepadButton(button: GamepadButton): StandardButton = when (button) {
            GamepadButton.SOUTH -> SOUTH
            GamepadButton.EAST -> EAST
            GamepadButton.WEST -> WEST
            GamepadButton.NORTH -> NORTH
            GamepadButton.LB -> L1
            GamepadButton.RB -> R1
            GamepadButton.LT -> L2
            GamepadButton.RT -> R2
            GamepadButton.L3 -> L3
            GamepadButton.R3 -> R3
            GamepadButton.START -> START
            GamepadButton.SELECT -> BACK
            GamepadButton.GUIDE -> GUIDE
            GamepadButton.DPAD_UP -> DPAD_UP
            GamepadButton.DPAD_DOWN -> DPAD_DOWN
            GamepadButton.DPAD_LEFT -> DPAD_LEFT
            GamepadButton.DPAD_RIGHT -> DPAD_RIGHT
        }
    }
}

enum class InputDeviceClass(val title: String) {
    CONFIRMED_GAMEPAD("明确游戏手柄"),
    SUSPECTED_KEYBOARD_GAMEPAD("疑似键盘型手柄"),
    PLAIN_KEYBOARD("普通键盘"),
    POINTER_DEVICE("鼠标/触控板/触屏"),
    VIRTUAL_DEVICE("虚拟输入设备"),
    UNKNOWN_DEVICE("未知设备"),
}

enum class DeviceTransportInference(val label: String) {
    USB("USB（系统匹配）"),
    BLUETOOTH("蓝牙（系统特征）"),
    INTERNAL("内置"),
    UNKNOWN("外接（未确认链路）"),
}

data class AxisRangeInfo(
    val axis: Int,
    val source: Int,
    val min: Float,
    val max: Float,
    val flat: Float = 0f,
    val fuzz: Float = 0f,
    val resolution: Float = 0f,
) {
    val isValid: Boolean get() = min.isFinite() && max.isFinite() && max > min
}

data class DeviceCapabilities(
    val deviceId: Int,
    val name: String,
    val vendorId: Int = 0,
    val productId: Int = 0,
    val descriptor: String = "",
    val sources: Int = 0,
    val keyboardType: Int = InputDevice.KEYBOARD_TYPE_NONE,
    val isVirtual: Boolean = false,
    val isExternal: Boolean = true,
    val hasGamepadKeys: Boolean = false,
    val hasDpadKeys: Boolean = false,
    val hasAlphaNumericKeys: Boolean = false,
    val hasJoystickAxes: Boolean = false,
    val hasHatAxes: Boolean = false,
    val motionRanges: List<AxisRangeInfo> = emptyList(),
    val connected: Boolean = true,
    val lastEventTimeMs: Long = 0L,
    val transport: DeviceTransportInference = DeviceTransportInference.UNKNOWN,
    val deviceSignature: String = computeSignature(descriptor, vendorId, productId, name),
) {
    fun supportsSource(source: Int): Boolean = (sources and source) == source

    fun rangeFor(axis: Int, preferredSource: Int? = null): AxisRangeInfo? {
        if (preferredSource != null) {
            motionRanges.firstOrNull { it.axis == axis && (it.source and preferredSource) == preferredSource && it.isValid }
                ?.let { return it }
        }
        return motionRanges.firstOrNull { it.axis == axis && it.isValid }
    }

    fun availableAxes(): Set<Int> = motionRanges.asSequence().filter { it.isValid }.map { it.axis }.toSet()

    companion object {
        fun computeSignature(
            descriptor: String,
            vendorId: Int,
            productId: Int,
            name: String,
        ): String {
            val cleanDesc = descriptor.trim()
            val cleanName = name.trim().lowercase(Locale.ROOT).replace(Regex("\\s+"), "_")
            return when {
                cleanDesc.isNotEmpty() -> String.format(
                    Locale.ROOT,
                    "desc:%s|vp:%04x:%04x",
                    cleanDesc,
                    vendorId.coerceAtLeast(0),
                    productId.coerceAtLeast(0),
                )
                vendorId > 0 || productId > 0 -> String.format(
                    Locale.ROOT,
                    "vp:%04x:%04x|name:%s",
                    vendorId.coerceAtLeast(0),
                    productId.coerceAtLeast(0),
                    cleanName.ifEmpty { "unknown" },
                )
                else -> "name:${cleanName.ifEmpty { "unknown" }}"
            }
        }
    }
}

data class DeviceClassificationResult(
    val deviceClass: InputDeviceClass,
    val reasons: List<String>,
    val missingCapabilities: List<String> = emptyList(),
    val usableByDefault: Boolean = false,
    val canLearnAsGamepad: Boolean = false,
)

/**
 * Low-allocation axis sample frame representing a single chronological MotionEvent sample
 * (either from `getHistoricalAxisValue` or current frame `getAxisValue`).
 */
data class AxisSampleFrame(
    val eventTimeMs: Long,
    val axes: IntArray,
    val values: FloatArray,
    val count: Int = minOf(axes.size, values.size),
) {
    fun getOrNull(axis: Int): Float? {
        for (i in 0 until count) {
            if (axes[i] == axis) return values[i]
        }
        return null
    }

    fun hasAxis(axis: Int): Boolean = getOrNull(axis) != null

    fun toDisplayString(): String = buildString {
        for (i in 0 until count) {
            if (i > 0) append(' ')
            append(InputCodeNames.axisName(axes[i]))
            append('=')
            append(String.format(Locale.ROOT, "%+.2f", values[i]))
        }
    }

    override fun equals(other: Any?): Boolean {
        if (this === other) return true
        if (other !is AxisSampleFrame) return false
        if (eventTimeMs != other.eventTimeMs || count != other.count) return false
        for (i in 0 until count) {
            if (axes[i] != other.axes[i] || values[i].toBits() != other.values[i].toBits()) return false
        }
        return true
    }

    override fun hashCode(): Int {
        var result = eventTimeMs.hashCode()
        result = 31 * result + count
        for (i in 0 until count) {
            result = 31 * result + axes[i]
            result = 31 * result + values[i].toBits()
        }
        return result
    }

    companion object {
        fun of(eventTimeMs: Long, vararg pairs: Pair<Int, Float>): AxisSampleFrame {
            val axes = IntArray(pairs.size)
            val values = FloatArray(pairs.size)
            for (i in pairs.indices) {
                axes[i] = pairs[i].first
                values[i] = pairs[i].second
            }
            return AxisSampleFrame(eventTimeMs, axes, values, pairs.size)
        }
    }
}

sealed interface RawInputEvent {
    val deviceId: Int
    val deviceSignature: String
    val eventTimeMs: Long

    data class RawKeyEvent(
        override val deviceId: Int,
        override val deviceSignature: String,
        val keyCode: Int,
        val scanCode: Int,
        val action: Int,
        val repeatCount: Int = 0,
        val metaState: Int = 0,
        val source: Int = 0,
        override val eventTimeMs: Long = 0L,
        val isCanceled: Boolean = false,
    ) : RawInputEvent {
        val isRelease: Boolean
            get() = action == KeyEvent.ACTION_UP || isCanceled
    }

    data class RawMotionEvent(
        override val deviceId: Int,
        override val deviceSignature: String,
        val source: Int,
        val actionMasked: Int = MotionEvent.ACTION_MOVE,
        override val eventTimeMs: Long = 0L,
        val samples: List<AxisSampleFrame>,
        val historySize: Int = (samples.size - 1).coerceAtLeast(0),
    ) : RawInputEvent

    data class RawDeviceDisconnected(
        override val deviceId: Int,
        override val deviceSignature: String,
        val reason: String,
        override val eventTimeMs: Long = 0L,
    ) : RawInputEvent
}

enum class NormalizedControlType {
    BUTTON,
    STICK,
    TRIGGER,
    HAT,
    STATE_RESET,
}

enum class ButtonPhase {
    DOWN,
    UP,
}

sealed interface NormalizedInputEvent {
    val deviceKey: String
    val deviceId: Int
    val control: NormalizedControlType
    val eventTimeMs: Long
    val source: Int

    data class ButtonEvent(
        override val deviceKey: String,
        override val deviceId: Int,
        val button: StandardButton,
        val value: Float,
        val phase: ButtonPhase,
        override val eventTimeMs: Long,
        override val source: Int,
        val rawKeyCode: Int = 0,
        val rawScanCode: Int = 0,
        val fromHat: Boolean = false,
    ) : NormalizedInputEvent {
        override val control: NormalizedControlType = NormalizedControlType.BUTTON
        val isDown: Boolean get() = phase == ButtonPhase.DOWN
    }

    data class StickEvent(
        override val deviceKey: String,
        override val deviceId: Int,
        val isLeft: Boolean,
        val x: Float,
        val y: Float,
        val rawX: Float,
        val rawY: Float,
        override val eventTimeMs: Long,
        override val source: Int,
    ) : NormalizedInputEvent {
        override val control: NormalizedControlType = NormalizedControlType.STICK
    }

    data class TriggerEvent(
        override val deviceKey: String,
        override val deviceId: Int,
        val isLeft: Boolean,
        val value: Float,
        val active: Boolean,
        val activeChanged: Boolean,
        override val eventTimeMs: Long,
        override val source: Int,
        val isDigital: Boolean = false,
    ) : NormalizedInputEvent {
        override val control: NormalizedControlType = NormalizedControlType.TRIGGER
    }

    data class HatEvent(
        override val deviceKey: String,
        override val deviceId: Int,
        val x: Int,
        val y: Int,
        override val eventTimeMs: Long,
        override val source: Int,
    ) : NormalizedInputEvent {
        override val control: NormalizedControlType = NormalizedControlType.HAT
    }

    data class StateResetEvent(
        override val deviceKey: String,
        override val deviceId: Int,
        val reason: String,
        override val eventTimeMs: Long,
    ) : NormalizedInputEvent {
        override val control: NormalizedControlType = NormalizedControlType.STATE_RESET
        override val source: Int = 0
    }
}

/**
 * Immutable normalized snapshot for a single controller device.
 * Exposes both post-deadzone values (`leftX/Y`, `rightX/Y`) and range-normalized raw values
 * (`rawLeftX/Y`, `rawRightX/Y`) so UI visualizers and downstream bridges never double-apply deadzones.
 */
data class NormalizedGamepadState(
    val deviceKey: String = "",
    val deviceId: Int = -1,
    val timestampMs: Long = 0L,
    val leftX: Float = 0f,
    val leftY: Float = 0f,
    val rightX: Float = 0f,
    val rightY: Float = 0f,
    val rawLeftX: Float = 0f,
    val rawLeftY: Float = 0f,
    val rawRightX: Float = 0f,
    val rawRightY: Float = 0f,
    val leftTrigger: Float = 0f,
    val rightTrigger: Float = 0f,
    val leftTriggerActive: Boolean = false,
    val rightTriggerActive: Boolean = false,
    val south: Boolean = false,
    val east: Boolean = false,
    val west: Boolean = false,
    val north: Boolean = false,
    val l1: Boolean = false,
    val r1: Boolean = false,
    val l2: Boolean = false,
    val r2: Boolean = false,
    val l3: Boolean = false,
    val r3: Boolean = false,
    val start: Boolean = false,
    val back: Boolean = false,
    val guide: Boolean = false,
    val share: Boolean = false,
    val touchpad: Boolean = false,
    val dpadUp: Boolean = false,
    val dpadDown: Boolean = false,
    val dpadLeft: Boolean = false,
    val dpadRight: Boolean = false,
    val hatX: Int = 0,
    val hatY: Int = 0,
) {
    fun pressedButtons(): Set<StandardButton> = buildSet {
        if (south) add(StandardButton.SOUTH)
        if (east) add(StandardButton.EAST)
        if (west) add(StandardButton.WEST)
        if (north) add(StandardButton.NORTH)
        if (l1) add(StandardButton.L1)
        if (r1) add(StandardButton.R1)
        if (l2 || leftTriggerActive) add(StandardButton.L2)
        if (r2 || rightTriggerActive) add(StandardButton.R2)
        if (l3) add(StandardButton.L3)
        if (r3) add(StandardButton.R3)
        if (start) add(StandardButton.START)
        if (back) add(StandardButton.BACK)
        if (guide) add(StandardButton.GUIDE)
        if (share) add(StandardButton.SHARE)
        if (touchpad) add(StandardButton.TOUCHPAD)
        if (dpadUp) add(StandardButton.DPAD_UP)
        if (dpadDown) add(StandardButton.DPAD_DOWN)
        if (dpadLeft) add(StandardButton.DPAD_LEFT)
        if (dpadRight) add(StandardButton.DPAD_RIGHT)
    }

    fun isPressed(button: StandardButton): Boolean = when (button) {
        StandardButton.SOUTH -> south
        StandardButton.EAST -> east
        StandardButton.WEST -> west
        StandardButton.NORTH -> north
        StandardButton.L1 -> l1
        StandardButton.R1 -> r1
        StandardButton.L2 -> l2 || leftTriggerActive
        StandardButton.R2 -> r2 || rightTriggerActive
        StandardButton.L3 -> l3
        StandardButton.R3 -> r3
        StandardButton.START -> start
        StandardButton.BACK -> back
        StandardButton.GUIDE -> guide
        StandardButton.SHARE -> share
        StandardButton.TOUCHPAD -> touchpad
        StandardButton.DPAD_UP -> dpadUp
        StandardButton.DPAD_DOWN -> dpadDown
        StandardButton.DPAD_LEFT -> dpadLeft
        StandardButton.DPAD_RIGHT -> dpadRight
        StandardButton.UNKNOWN -> false
    }
}

enum class InputDisposition(val label: String) {
    ACCEPTED("已标准化"),
    IGNORED_DEVICE_UNCONFIRMED("已忽略：设备未确认为手柄"),
    IGNORED_DEVICE_EXCLUDED("已忽略：非手柄/虚拟设备"),
    IGNORED_DEVICE_NOT_ACTIVE("已忽略：非当前活动设备"),
    IGNORED_SYSTEM_KEY("已忽略：系统保护按键"),
    IGNORED_REPEAT("已忽略：重复长按事件"),
    IGNORED_UNKNOWN_KEY("已记录诊断：未知键码"),
    IGNORED_NO_VALID_AXES("已忽略：无有效映射轴"),
    IGNORED_DUPLICATE_EVENT("已忽略：重复来源去重"),
}

enum class PipelineStageStatus(val title: String) {
    DEVICE_NOT_RECOGNIZED("1. 设备未识别 / 未确认"),
    EVENT_NOT_RECEIVED("2. 未收到输入事件"),
    NORMALIZATION_FAILED("3. 标准化未命中 / 未知键码或轴缺失"),
    ACTION_NOT_TRIGGERED("4. 动作未触发（无绑定或未在前台/暂停）"),
    TOUCH_NOT_EXECUTED("5. 触控未执行（诊断只读或触控后端未就绪）"),
    READY_AND_ACTIVE("链路正常"),
}

/**
 * Pure-Kotlin human-readable naming helpers safe in offline JVM unit tests
 * (never invokes unmocked Android framework stub methods).
 */
object InputCodeNames {
    fun keyCodeName(keyCode: Int): String = when (keyCode) {
        KeyEvent.KEYCODE_BUTTON_A -> "BUTTON_A"
        KeyEvent.KEYCODE_BUTTON_B -> "BUTTON_B"
        KeyEvent.KEYCODE_BUTTON_C -> "BUTTON_C"
        KeyEvent.KEYCODE_BUTTON_X -> "BUTTON_X"
        KeyEvent.KEYCODE_BUTTON_Y -> "BUTTON_Y"
        KeyEvent.KEYCODE_BUTTON_Z -> "BUTTON_Z"
        KeyEvent.KEYCODE_BUTTON_L1 -> "BUTTON_L1"
        KeyEvent.KEYCODE_BUTTON_R1 -> "BUTTON_R1"
        KeyEvent.KEYCODE_BUTTON_L2 -> "BUTTON_L2"
        KeyEvent.KEYCODE_BUTTON_R2 -> "BUTTON_R2"
        KeyEvent.KEYCODE_BUTTON_THUMBL -> "BUTTON_THUMBL"
        KeyEvent.KEYCODE_BUTTON_THUMBR -> "BUTTON_THUMBR"
        KeyEvent.KEYCODE_BUTTON_START -> "BUTTON_START"
        KeyEvent.KEYCODE_BUTTON_SELECT -> "BUTTON_SELECT"
        KeyEvent.KEYCODE_BUTTON_MODE -> "BUTTON_MODE"
        KeyEvent.KEYCODE_DPAD_UP -> "DPAD_UP"
        KeyEvent.KEYCODE_DPAD_DOWN -> "DPAD_DOWN"
        KeyEvent.KEYCODE_DPAD_LEFT -> "DPAD_LEFT"
        KeyEvent.KEYCODE_DPAD_RIGHT -> "DPAD_RIGHT"
        KeyEvent.KEYCODE_DPAD_CENTER -> "DPAD_CENTER"
        KeyEvent.KEYCODE_VOLUME_UP -> "VOLUME_UP"
        KeyEvent.KEYCODE_VOLUME_DOWN -> "VOLUME_DOWN"
        KeyEvent.KEYCODE_VOLUME_MUTE -> "VOLUME_MUTE"
        KeyEvent.KEYCODE_POWER -> "POWER"
        KeyEvent.KEYCODE_HOME -> "HOME"
        KeyEvent.KEYCODE_BACK -> "BACK"
        KeyEvent.KEYCODE_APP_SWITCH -> "APP_SWITCH"
        KeyEvent.KEYCODE_SPACE -> "SPACE"
        KeyEvent.KEYCODE_ENTER -> "ENTER"
        KeyEvent.KEYCODE_ESCAPE -> "ESCAPE"
        KeyEvent.KEYCODE_W -> "KEY_W"
        KeyEvent.KEYCODE_A -> "KEY_A"
        KeyEvent.KEYCODE_S -> "KEY_S"
        KeyEvent.KEYCODE_D -> "KEY_D"
        in KeyEvent.KEYCODE_BUTTON_1..KeyEvent.KEYCODE_BUTTON_16 ->
            "BUTTON_${keyCode - KeyEvent.KEYCODE_BUTTON_1 + 1}"
        else -> "KEYCODE_$keyCode"
    }

    fun axisName(axis: Int): String = when (axis) {
        MotionEvent.AXIS_X -> "X"
        MotionEvent.AXIS_Y -> "Y"
        MotionEvent.AXIS_Z -> "Z"
        MotionEvent.AXIS_RX -> "RX"
        MotionEvent.AXIS_RY -> "RY"
        MotionEvent.AXIS_RZ -> "RZ"
        MotionEvent.AXIS_HAT_X -> "HAT_X"
        MotionEvent.AXIS_HAT_Y -> "HAT_Y"
        MotionEvent.AXIS_LTRIGGER -> "LTRIGGER"
        MotionEvent.AXIS_RTRIGGER -> "RTRIGGER"
        MotionEvent.AXIS_BRAKE -> "BRAKE"
        MotionEvent.AXIS_GAS -> "GAS"
        MotionEvent.AXIS_THROTTLE -> "THROTTLE"
        MotionEvent.AXIS_RUDDER -> "RUDDER"
        MotionEvent.AXIS_WHEEL -> "WHEEL"
        else -> "AXIS_$axis"
    }

    fun sourcesSummary(sources: Int): String {
        val parts = mutableListOf<String>()
        if ((sources and InputDevice.SOURCE_GAMEPAD) == InputDevice.SOURCE_GAMEPAD) parts.add("GAMEPAD")
        if ((sources and InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK) parts.add("JOYSTICK")
        if ((sources and InputDevice.SOURCE_DPAD) == InputDevice.SOURCE_DPAD) parts.add("DPAD")
        if ((sources and InputDevice.SOURCE_KEYBOARD) == InputDevice.SOURCE_KEYBOARD) parts.add("KEYBOARD")
        if ((sources and InputDevice.SOURCE_MOUSE) == InputDevice.SOURCE_MOUSE) parts.add("MOUSE")
        if ((sources and InputDevice.SOURCE_TOUCHSCREEN) == InputDevice.SOURCE_TOUCHSCREEN) parts.add("TOUCHSCREEN")
        if ((sources and InputDevice.SOURCE_TOUCHPAD) == InputDevice.SOURCE_TOUCHPAD) parts.add("TOUCHPAD")
        if ((sources and InputDevice.SOURCE_STYLUS) == InputDevice.SOURCE_STYLUS) parts.add("STYLUS")
        if (parts.isEmpty()) parts.add("0x${sources.toString(16)}")
        return parts.joinToString(" | ")
    }
}
