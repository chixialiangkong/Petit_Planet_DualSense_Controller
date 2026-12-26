package io.petitpad.poc.controller

import android.view.MotionEvent
import java.util.Locale

enum class ButtonLayoutFamily(
    val title: String,
    val southLabel: String,
    val eastLabel: String,
    val westLabel: String,
    val northLabel: String,
    val swapFaceNintendo: Boolean = false,
) {
    PLAYSTATION("PlayStation", "×", "○", "□", "△", false),
    XBOX("Xbox", "A", "B", "X", "Y", false),
    NINTENDO("Nintendo", "B", "A", "Y", "X", true),
    GENERIC("标准 HID", "A", "B", "X", "Y", false),
}

enum class ControllerTransport(val label: String, val evdevBusHex: String?) {
    BLUETOOTH("蓝牙", "0005"),
    USB("USB 有线", "0003"),
    INTERNAL("内置", null),
    UNKNOWN("外接", null),
}

enum class GamepadCompatibility(val label: String) {
    VERIFIED_PROFILE("已适配映射"),
    STANDARD_HID("标准 HID 兼容"),
    UNCONFIRMED("暂未确认兼容"),
}

data class ControllerProfile(
    val modelName: String,
    val brand: String,
    val vendorId: Int,
    val productId: Int,
    val layout: ButtonLayoutFamily,
    val compatibility: GamepadCompatibility = GamepadCompatibility.VERIFIED_PROFILE,
    val rightStickXAxes: List<Int> = listOf(MotionEvent.AXIS_Z, MotionEvent.AXIS_RX),
    val rightStickYAxes: List<Int> = listOf(MotionEvent.AXIS_RZ, MotionEvent.AXIS_RY),
    val leftTriggerAxes: List<Int> = listOf(MotionEvent.AXIS_LTRIGGER, MotionEvent.AXIS_BRAKE, MotionEvent.AXIS_RX),
    val rightTriggerAxes: List<Int> = listOf(MotionEvent.AXIS_RTRIGGER, MotionEvent.AXIS_GAS, MotionEvent.AXIS_RY),
    val evdevRightStickX: List<String> = listOf("ABS_RX", "ABS_Z"),
    val evdevRightStickY: List<String> = listOf("ABS_RY", "ABS_RZ"),
    val evdevLeftTrigger: List<String> = listOf("ABS_Z", "ABS_BRAKE"),
    val evdevRightTrigger: List<String> = listOf("ABS_RZ", "ABS_GAS"),
    val digitalTriggersOnly: Boolean = false,
    val invertLeftY: Boolean = false,
    val invertRightY: Boolean = false,
    val preferredEvdevStickMax: Int = 255,
)

/**
 * Pure-Kotlin controller identification registry covering 12+ mainstream BT/USB controller families
 * by VID/PID, input capabilities, and fallback name clues (never assuming identical layouts solely by brand).
 */
object ControllerDeviceRegistry {
    private const val VID_SONY = 0x054C
    private const val VID_MICROSOFT = 0x045E
    private const val VID_NINTENDO = 0x057E
    private const val VID_8BITDO = 0x2DC8
    private const val VID_FLYDIGI_A = 0x04B4
    private const val VID_FLYDIGI_B = 0x2E24
    private const val VID_GAMESIR = 0x3537
    private const val VID_BETOP_A = 0x20BC
    private const val VID_BETOP_B = 0x11C0
    private const val VID_DRAGONRISE_PXN = 0x0079
    private const val VID_POWERA_PXN = 0x20D6
    private const val VID_PXN_ALT = 0x11FF
    private const val VID_RAZER = 0x1532
    private const val VID_BACKBONE = 0x358A
    private const val VID_GULIKIT = 0x045E // Often spoofs Xbox/Switch VID; also matched by name
    private const val VID_MOBAPAD = 0x2F24

    private val knownByVidPid: Map<Pair<Int, Int>, ControllerProfile> = listOf(
        // 1. Sony PS5 DualSense & Edge
        ControllerProfile(
            modelName = "PS5 DualSense", brand = "Sony",
            vendorId = VID_SONY, productId = 0x0CE6,
            layout = ButtonLayoutFamily.PLAYSTATION,
            rightStickXAxes = listOf(MotionEvent.AXIS_Z, MotionEvent.AXIS_RX),
            rightStickYAxes = listOf(MotionEvent.AXIS_RZ, MotionEvent.AXIS_RY),
            leftTriggerAxes = listOf(MotionEvent.AXIS_LTRIGGER, MotionEvent.AXIS_RX, MotionEvent.AXIS_BRAKE),
            rightTriggerAxes = listOf(MotionEvent.AXIS_RTRIGGER, MotionEvent.AXIS_RY, MotionEvent.AXIS_GAS),
            evdevRightStickX = listOf("ABS_RX", "ABS_Z"),
            evdevRightStickY = listOf("ABS_RY", "ABS_RZ"),
            evdevLeftTrigger = listOf("ABS_Z", "ABS_BRAKE"),
            evdevRightTrigger = listOf("ABS_RZ", "ABS_GAS"),
        ),
        ControllerProfile(
            modelName = "PS5 DualSense Edge", brand = "Sony",
            vendorId = VID_SONY, productId = 0x0DF2,
            layout = ButtonLayoutFamily.PLAYSTATION,
            evdevRightStickX = listOf("ABS_RX", "ABS_Z"),
            evdevRightStickY = listOf("ABS_RY", "ABS_RZ"),
            evdevLeftTrigger = listOf("ABS_Z", "ABS_BRAKE"),
            evdevRightTrigger = listOf("ABS_RZ", "ABS_GAS"),
        ),
        // 2. Sony PS4 DualShock 4
        ControllerProfile(
            modelName = "PS4 DualShock 4", brand = "Sony",
            vendorId = VID_SONY, productId = 0x05C4,
            layout = ButtonLayoutFamily.PLAYSTATION,
            evdevRightStickX = listOf("ABS_RX", "ABS_Z"),
            evdevRightStickY = listOf("ABS_RY", "ABS_RZ"),
            evdevLeftTrigger = listOf("ABS_Z", "ABS_BRAKE"),
            evdevRightTrigger = listOf("ABS_RZ", "ABS_GAS"),
        ),
        ControllerProfile(
            modelName = "PS4 DualShock 4 v2", brand = "Sony",
            vendorId = VID_SONY, productId = 0x09CC,
            layout = ButtonLayoutFamily.PLAYSTATION,
            evdevRightStickX = listOf("ABS_RX", "ABS_Z"),
            evdevRightStickY = listOf("ABS_RY", "ABS_RZ"),
            evdevLeftTrigger = listOf("ABS_Z", "ABS_BRAKE"),
            evdevRightTrigger = listOf("ABS_RZ", "ABS_GAS"),
        ),
        // 3. Microsoft Xbox One & Series & Elite
        ControllerProfile(
            modelName = "Xbox Series X|S", brand = "Microsoft",
            vendorId = VID_MICROSOFT, productId = 0x0B12,
            layout = ButtonLayoutFamily.XBOX,
            leftTriggerAxes = listOf(MotionEvent.AXIS_BRAKE, MotionEvent.AXIS_LTRIGGER),
            rightTriggerAxes = listOf(MotionEvent.AXIS_GAS, MotionEvent.AXIS_RTRIGGER),
            evdevRightStickX = listOf("ABS_Z", "ABS_RX"),
            evdevRightStickY = listOf("ABS_RZ", "ABS_RY"),
            evdevLeftTrigger = listOf("ABS_BRAKE", "ABS_Z"),
            evdevRightTrigger = listOf("ABS_GAS", "ABS_RZ"),
            preferredEvdevStickMax = 65535,
        ),
        ControllerProfile(
            modelName = "Xbox Series X|S (蓝牙)", brand = "Microsoft",
            vendorId = VID_MICROSOFT, productId = 0x0B13,
            layout = ButtonLayoutFamily.XBOX,
            leftTriggerAxes = listOf(MotionEvent.AXIS_BRAKE, MotionEvent.AXIS_LTRIGGER),
            rightTriggerAxes = listOf(MotionEvent.AXIS_GAS, MotionEvent.AXIS_RTRIGGER),
            evdevRightStickX = listOf("ABS_Z", "ABS_RX"),
            evdevRightStickY = listOf("ABS_RZ", "ABS_RY"),
            evdevLeftTrigger = listOf("ABS_BRAKE", "ABS_Z"),
            evdevRightTrigger = listOf("ABS_GAS", "ABS_RZ"),
            preferredEvdevStickMax = 65535,
        ),
        ControllerProfile(
            modelName = "Xbox One S", brand = "Microsoft",
            vendorId = VID_MICROSOFT, productId = 0x02EA,
            layout = ButtonLayoutFamily.XBOX,
            leftTriggerAxes = listOf(MotionEvent.AXIS_BRAKE, MotionEvent.AXIS_LTRIGGER),
            rightTriggerAxes = listOf(MotionEvent.AXIS_GAS, MotionEvent.AXIS_RTRIGGER),
            evdevRightStickX = listOf("ABS_Z", "ABS_RX"),
            evdevRightStickY = listOf("ABS_RZ", "ABS_RY"),
            evdevLeftTrigger = listOf("ABS_BRAKE", "ABS_Z"),
            evdevRightTrigger = listOf("ABS_GAS", "ABS_RZ"),
            preferredEvdevStickMax = 65535,
        ),
        ControllerProfile(
            modelName = "Xbox One 蓝牙手柄", brand = "Microsoft",
            vendorId = VID_MICROSOFT, productId = 0x02FD,
            layout = ButtonLayoutFamily.XBOX,
            leftTriggerAxes = listOf(MotionEvent.AXIS_BRAKE, MotionEvent.AXIS_LTRIGGER),
            rightTriggerAxes = listOf(MotionEvent.AXIS_GAS, MotionEvent.AXIS_RTRIGGER),
            evdevRightStickX = listOf("ABS_Z", "ABS_RX"),
            evdevRightStickY = listOf("ABS_RZ", "ABS_RY"),
            evdevLeftTrigger = listOf("ABS_BRAKE", "ABS_Z"),
            evdevRightTrigger = listOf("ABS_GAS", "ABS_RZ"),
            preferredEvdevStickMax = 65535,
        ),
        ControllerProfile(
            modelName = "Xbox One (旧版蓝牙)", brand = "Microsoft",
            vendorId = VID_MICROSOFT, productId = 0x02E0,
            layout = ButtonLayoutFamily.XBOX,
            leftTriggerAxes = listOf(MotionEvent.AXIS_BRAKE, MotionEvent.AXIS_LTRIGGER),
            rightTriggerAxes = listOf(MotionEvent.AXIS_GAS, MotionEvent.AXIS_RTRIGGER),
            evdevRightStickX = listOf("ABS_Z", "ABS_RX"),
            evdevRightStickY = listOf("ABS_RZ", "ABS_RY"),
            evdevLeftTrigger = listOf("ABS_BRAKE", "ABS_Z"),
            evdevRightTrigger = listOf("ABS_GAS", "ABS_RZ"),
            preferredEvdevStickMax = 65535,
        ),
        ControllerProfile(
            modelName = "Xbox Elite Series 2", brand = "Microsoft",
            vendorId = VID_MICROSOFT, productId = 0x0B00,
            layout = ButtonLayoutFamily.XBOX,
            evdevRightStickX = listOf("ABS_Z", "ABS_RX"),
            evdevRightStickY = listOf("ABS_RZ", "ABS_RY"),
            evdevLeftTrigger = listOf("ABS_BRAKE", "ABS_Z"),
            evdevRightTrigger = listOf("ABS_GAS", "ABS_RZ"),
            preferredEvdevStickMax = 65535,
        ),
        ControllerProfile(
            modelName = "Xbox Elite Series 2 (蓝牙)", brand = "Microsoft",
            vendorId = VID_MICROSOFT, productId = 0x0B05,
            layout = ButtonLayoutFamily.XBOX,
            evdevRightStickX = listOf("ABS_Z", "ABS_RX"),
            evdevRightStickY = listOf("ABS_RZ", "ABS_RY"),
            evdevLeftTrigger = listOf("ABS_BRAKE", "ABS_Z"),
            evdevRightTrigger = listOf("ABS_GAS", "ABS_RZ"),
            preferredEvdevStickMax = 65535,
        ),
        // 4. Nintendo Switch / Switch 2 Pro
        ControllerProfile(
            modelName = "Switch Pro Controller", brand = "Nintendo",
            vendorId = VID_NINTENDO, productId = 0x2009,
            layout = ButtonLayoutFamily.NINTENDO,
            digitalTriggersOnly = true,
            evdevRightStickX = listOf("ABS_RX", "ABS_Z"),
            evdevRightStickY = listOf("ABS_RY", "ABS_RZ"),
            preferredEvdevStickMax = 65535,
        ),
        ControllerProfile(
            modelName = "Switch 2 Pro Controller", brand = "Nintendo",
            vendorId = VID_NINTENDO, productId = 0x2069,
            layout = ButtonLayoutFamily.NINTENDO,
            digitalTriggersOnly = true,
            evdevRightStickX = listOf("ABS_RX", "ABS_Z"),
            evdevRightStickY = listOf("ABS_RY", "ABS_RZ"),
            preferredEvdevStickMax = 65535,
        ),
        // 5. PXN
        ControllerProfile(
            modelName = "莱仕达 PXN-P50S", brand = "PXN",
            vendorId = VID_DRAGONRISE_PXN, productId = 0x181C,
            layout = ButtonLayoutFamily.XBOX,
        ),
        ControllerProfile(
            modelName = "莱仕达 PXN-P50S (HID)", brand = "PXN",
            vendorId = VID_PXN_ALT, productId = 0x3331,
            layout = ButtonLayoutFamily.XBOX,
        ),
        ControllerProfile(
            modelName = "莱仕达 PXN-P50S (Switch)", brand = "PXN",
            vendorId = VID_POWERA_PXN, productId = 0xA711,
            layout = ButtonLayoutFamily.NINTENDO,
            digitalTriggersOnly = true,
        ),
    ).associateBy { it.vendorId to it.productId }

    fun resolve(
        vendorId: Int,
        productId: Int,
        deviceName: String,
        hasAnalogTriggers: Boolean = true,
        hasGamepadSource: Boolean = true,
        hasJoystickAxes: Boolean = true,
    ): ControllerProfile {
        val lower = deviceName.lowercase(Locale.ROOT)
        val compat = when {
            !hasGamepadSource && !hasJoystickAxes -> GamepadCompatibility.UNCONFIRMED
            else -> GamepadCompatibility.VERIFIED_PROFILE
        }

        // Brand-specific multi-mode controllers (can spoof Xbox/Switch/HID VID:PID)
        if ("p50s" in lower || "pxn" in lower || "莱仕达" in lower) {
            val layout = detectMultiModeLayout(vendorId, lower, ButtonLayoutFamily.XBOX)
            val model = if ("p50s" in lower) "莱仕达 PXN-P50S" else deviceName.ifBlank { "莱仕达 PXN 手柄" }
            return ControllerProfile(
                modelName = model, brand = "PXN",
                vendorId = vendorId, productId = productId, layout = layout,
                compatibility = compat,
                digitalTriggersOnly = !hasAnalogTriggers || layout == ButtonLayoutFamily.NINTENDO,
            )
        }
        if (vendorId == VID_8BITDO || "8bitdo" in lower || "八位堂" in lower) {
            val layout = detectMultiModeLayout(vendorId, lower, ButtonLayoutFamily.XBOX)
            return ControllerProfile(
                modelName = deviceName.ifBlank { "八位堂 8BitDo 手柄" }, brand = "8BitDo",
                vendorId = vendorId, productId = productId, layout = layout,
                compatibility = compat,
                evdevRightStickX = listOf("ABS_Z", "ABS_RX"),
                evdevRightStickY = listOf("ABS_RZ", "ABS_RY"),
                evdevLeftTrigger = listOf("ABS_BRAKE", "ABS_Z"),
                evdevRightTrigger = listOf("ABS_GAS", "ABS_RZ"),
                digitalTriggersOnly = !hasAnalogTriggers || layout == ButtonLayoutFamily.NINTENDO,
            )
        }
        if (vendorId == VID_FLYDIGI_A || vendorId == VID_FLYDIGI_B ||
            "flydigi" in lower || "vader" in lower || "apex" in lower || "direwolf" in lower || "飞智" in lower
        ) {
            val layout = detectMultiModeLayout(vendorId, lower, ButtonLayoutFamily.XBOX)
            return ControllerProfile(
                modelName = deviceName.ifBlank { "飞智 Flydigi 手柄" }, brand = "Flydigi",
                vendorId = vendorId, productId = productId, layout = layout,
                compatibility = compat,
                evdevRightStickX = listOf("ABS_Z", "ABS_RX"),
                evdevRightStickY = listOf("ABS_RZ", "ABS_RY"),
                evdevLeftTrigger = listOf("ABS_BRAKE", "ABS_Z"),
                evdevRightTrigger = listOf("ABS_GAS", "ABS_RZ"),
                digitalTriggersOnly = !hasAnalogTriggers || layout == ButtonLayoutFamily.NINTENDO,
            )
        }
        if (vendorId == VID_GAMESIR || "gamesir" in lower || "nova" in lower || "cyclone" in lower ||
            "g8" in lower || "小鸡" in lower
        ) {
            val layout = detectMultiModeLayout(vendorId, lower, ButtonLayoutFamily.XBOX)
            return ControllerProfile(
                modelName = deviceName.ifBlank { "盖世小鸡 GameSir 手柄" }, brand = "GameSir",
                vendorId = vendorId, productId = productId, layout = layout,
                compatibility = compat,
                evdevRightStickX = listOf("ABS_Z", "ABS_RX"),
                evdevRightStickY = listOf("ABS_RZ", "ABS_RY"),
                evdevLeftTrigger = listOf("ABS_BRAKE", "ABS_Z"),
                evdevRightTrigger = listOf("ABS_GAS", "ABS_RZ"),
                digitalTriggersOnly = !hasAnalogTriggers || layout == ButtonLayoutFamily.NINTENDO,
            )
        }
        if (vendorId == VID_BETOP_A || vendorId == VID_BETOP_B ||
            "betop" in lower || "beitong" in lower || "北通" in lower || "asura" in lower ||
            "zeus" in lower || "kunpeng" in lower
        ) {
            val layout = detectMultiModeLayout(vendorId, lower, ButtonLayoutFamily.XBOX)
            return ControllerProfile(
                modelName = deviceName.ifBlank { "北通 BeiTong 手柄" }, brand = "BeiTong",
                vendorId = vendorId, productId = productId, layout = layout,
                compatibility = compat,
                evdevRightStickX = listOf("ABS_Z", "ABS_RX"),
                evdevRightStickY = listOf("ABS_RZ", "ABS_RY"),
                evdevLeftTrigger = listOf("ABS_BRAKE", "ABS_Z"),
                evdevRightTrigger = listOf("ABS_GAS", "ABS_RZ"),
                digitalTriggersOnly = !hasAnalogTriggers || layout == ButtonLayoutFamily.NINTENDO,
            )
        }
        if (vendorId == VID_RAZER || "razer" in lower || "kishi" in lower || "wolverine" in lower) {
            return ControllerProfile(
                modelName = deviceName.ifBlank { "Razer 雷蛇手柄" }, brand = "Razer",
                vendorId = vendorId, productId = productId, layout = ButtonLayoutFamily.XBOX,
                compatibility = compat,
                leftTriggerAxes = listOf(MotionEvent.AXIS_LTRIGGER, MotionEvent.AXIS_BRAKE),
                rightTriggerAxes = listOf(MotionEvent.AXIS_RTRIGGER, MotionEvent.AXIS_GAS),
                evdevRightStickX = listOf("ABS_Z", "ABS_RX"),
                evdevRightStickY = listOf("ABS_RZ", "ABS_RY"),
                evdevLeftTrigger = listOf("ABS_BRAKE", "ABS_Z"),
                evdevRightTrigger = listOf("ABS_GAS", "ABS_RZ"),
                digitalTriggersOnly = !hasAnalogTriggers,
            )
        }
        if (vendorId == VID_BACKBONE || "backbone" in lower) {
            val layout = if ("playstation" in lower || "ps" in lower) ButtonLayoutFamily.PLAYSTATION else ButtonLayoutFamily.XBOX
            return ControllerProfile(
                modelName = deviceName.ifBlank { "Backbone One 手柄" }, brand = "Backbone",
                vendorId = vendorId, productId = productId, layout = layout,
                compatibility = compat,
                leftTriggerAxes = listOf(MotionEvent.AXIS_LTRIGGER, MotionEvent.AXIS_BRAKE),
                rightTriggerAxes = listOf(MotionEvent.AXIS_RTRIGGER, MotionEvent.AXIS_GAS),
                digitalTriggersOnly = !hasAnalogTriggers,
            )
        }
        if ("gulikit" in lower || "谷粒" in lower || "kingkong" in lower || "kk3" in lower) {
            val layout = detectMultiModeLayout(vendorId, lower, ButtonLayoutFamily.XBOX)
            return ControllerProfile(
                modelName = deviceName.ifBlank { "谷粒 GuliKit 手柄" }, brand = "GuliKit",
                vendorId = vendorId, productId = productId, layout = layout,
                compatibility = compat,
                digitalTriggersOnly = !hasAnalogTriggers || layout == ButtonLayoutFamily.NINTENDO,
            )
        }
        if ("bigbig" in lower || "墨将" in lower || "rainbow" in lower || "gale" in lower || "blitz" in lower) {
            val layout = detectMultiModeLayout(vendorId, lower, ButtonLayoutFamily.XBOX)
            return ControllerProfile(
                modelName = deviceName.ifBlank { "墨将 BIGBIG WON 手柄" }, brand = "BIGBIG WON",
                vendorId = vendorId, productId = productId, layout = layout,
                compatibility = compat,
                digitalTriggersOnly = !hasAnalogTriggers || layout == ButtonLayoutFamily.NINTENDO,
            )
        }
        if (vendorId == VID_MOBAPAD || "mobapad" in lower || "魔派" in lower || "easysmx" in lower ||
            "ipega" in lower || "mocute" in lower || "shanwan" in lower || "leadjoy" in lower
        ) {
            val brand = when {
                vendorId == VID_MOBAPAD || "mobapad" in lower || "魔派" in lower -> "Mobapad"
                "easysmx" in lower -> "EasySMX"
                "ipega" in lower -> "iPega"
                "mocute" in lower -> "Mocute"
                "shanwan" in lower -> "ShanWan"
                else -> "LeadJoy"
            }
            val layout = detectMultiModeLayout(vendorId, lower, ButtonLayoutFamily.XBOX)
            return ControllerProfile(
                modelName = deviceName.ifBlank { "$brand 手柄" }, brand = brand,
                vendorId = vendorId, productId = productId, layout = layout,
                compatibility = compat,
                digitalTriggersOnly = !hasAnalogTriggers || layout == ButtonLayoutFamily.NINTENDO,
            )
        }

        knownByVidPid[vendorId to productId]?.let { known ->
            return if (compat == GamepadCompatibility.UNCONFIRMED) known.copy(compatibility = compat) else known
        }

        return when (vendorId) {
            VID_SONY -> ControllerProfile(
                modelName = deviceName.ifBlank { "PlayStation 手柄" }, brand = "Sony",
                vendorId = vendorId, productId = productId,
                layout = ButtonLayoutFamily.PLAYSTATION, compatibility = compat,
            )
            VID_MICROSOFT -> ControllerProfile(
                modelName = deviceName.ifBlank { "Xbox 手柄" }, brand = "Microsoft",
                vendorId = vendorId, productId = productId,
                layout = ButtonLayoutFamily.XBOX, compatibility = compat,
                leftTriggerAxes = listOf(MotionEvent.AXIS_BRAKE, MotionEvent.AXIS_LTRIGGER),
                rightTriggerAxes = listOf(MotionEvent.AXIS_GAS, MotionEvent.AXIS_RTRIGGER),
                evdevRightStickX = listOf("ABS_Z", "ABS_RX"),
                evdevRightStickY = listOf("ABS_RZ", "ABS_RY"),
                evdevLeftTrigger = listOf("ABS_BRAKE", "ABS_Z"),
                evdevRightTrigger = listOf("ABS_GAS", "ABS_RZ"),
            )
            VID_NINTENDO -> ControllerProfile(
                modelName = deviceName.ifBlank { "Nintendo 手柄" }, brand = "Nintendo",
                vendorId = vendorId, productId = productId,
                layout = ButtonLayoutFamily.NINTENDO, compatibility = compat,
                digitalTriggersOnly = true,
            )
            else -> {
                val genericCompat = when {
                    hasGamepadSource && hasJoystickAxes -> GamepadCompatibility.STANDARD_HID
                    else -> GamepadCompatibility.UNCONFIRMED
                }
                ControllerProfile(
                    modelName = deviceName.ifBlank { "标准 HID 手柄" }, brand = "HID",
                    vendorId = vendorId, productId = productId,
                    layout = if ("nintendo" in lower || "switch" in lower) ButtonLayoutFamily.NINTENDO else ButtonLayoutFamily.GENERIC,
                    compatibility = genericCompat,
                    digitalTriggersOnly = !hasAnalogTriggers,
                )
            }
        }
    }

    private fun detectMultiModeLayout(vendorId: Int, lowerName: String, defaultLayout: ButtonLayoutFamily): ButtonLayoutFamily = when {
        vendorId == VID_NINTENDO -> ButtonLayoutFamily.NINTENDO
        vendorId == VID_MICROSOFT || "xinput" in lowerName || "x-input" in lowerName || "xbox" in lowerName ->
            ButtonLayoutFamily.XBOX
        "switch" in lowerName || "ns mode" in lowerName || "nintendo" in lowerName ->
            ButtonLayoutFamily.NINTENDO
        vendorId == VID_SONY || "dualsense" in lowerName || "dualshock" in lowerName || "ps4" in lowerName || "ps5" in lowerName ->
            ButtonLayoutFamily.PLAYSTATION
        else -> defaultLayout
    }

    fun isKnownGamepadVendor(vendorId: Int): Boolean = vendorId in setOf(
        VID_SONY, VID_MICROSOFT, VID_NINTENDO, VID_8BITDO,
        VID_FLYDIGI_A, VID_FLYDIGI_B, VID_GAMESIR, VID_BETOP_A, VID_BETOP_B,
        VID_DRAGONRISE_PXN, VID_POWERA_PXN, VID_PXN_ALT,
        VID_RAZER, VID_BACKBONE, VID_MOBAPAD,
    )

    /**
     * Filters out auxiliary sibling nodes (DualSense Touchpad, IMU/Motion Sensors, Audio)
     * and non-gamepad system devices (touchscreens, keyboards, mice, accelerometers, fingerprint, power keys).
     */
    fun isAuxiliarySiblingNode(deviceName: String): Boolean {
        val lower = deviceName.lowercase(Locale.ROOT)
        return "touchpad" in lower || "motion sensor" in lower || "imu" in lower ||
            "accelerometer" in lower || "gyro" in lower || "audio" in lower || "headset" in lower ||
            "touchscreen" in lower || "goodix" in lower || "fts_ts" in lower || "synaptics" in lower ||
            "fingerprint" in lower || "gpio-keys" in lower || "qpnp_pon" in lower ||
            "consumer control" in lower || "system control" in lower ||
            ("keyboard" in lower && "controller" !in lower && "gamepad" !in lower) ||
            ("mouse" in lower && "controller" !in lower && "gamepad" !in lower)
    }
}
