package io.petitpad.poc.backend

import io.petitpad.poc.controller.ControllerDeviceRegistry
import io.petitpad.poc.controller.ControllerProfile
import io.petitpad.poc.controller.ControllerTransport
import java.io.BufferedReader

data class EvdevAxisRange(val min: Int, val max: Int, val flat: Int = 0)

data class EvdevDeviceDescriptor(
    val node: String,
    val busHex: String,
    val vendorId: Int,
    val productId: Int,
    val name: String,
    val transport: ControllerTransport,
    val profile: ControllerProfile,
    val hasGamepadKeys: Boolean,
    val absRanges: Map<String, EvdevAxisRange> = emptyMap(),
)

data class GamepadTargetSpec(
    val vendorId: Int = 0,
    val productId: Int = 0,
    val preferredBusHex: String? = null,
    val deviceName: String = "",
)

/**
 * Per-device stick center offset, trigger travel range, and face-layout overrides forwarded
 * from [io.petitpad.poc.input.profile.DeviceProfile] to the evdev reader (Wireless ADB / Shizuku).
 */
data class EvdevCalibrationConfig(
    val leftCenterX: Float = 0f,
    val leftCenterY: Float = 0f,
    val rightCenterX: Float = 0f,
    val rightCenterY: Float = 0f,
    val leftMinTravel: Float = 0f,
    val leftMaxTravel: Float = 1f,
    val rightMinTravel: Float = 0f,
    val rightMaxTravel: Float = 1f,
    val swapNintendoFace: Boolean? = null,
)

/**
 * Discovers Bluetooth (bus 0005) and USB (bus 0003) gamepad evdev nodes via `getevent -i`,
 * matching by VID/PID, bus, input capabilities, and strictly excluding touchscreens,
 * keyboards, mice, sensors, and DualSense Touchpad sibling nodes.
 */
internal class GamepadEvdevIdentity {
    var node: String? = null
    private var bus = ""
    private var vendor = -1
    private var product = -1
    private var name = ""
    private var hasGamepadKeys = false
    private var hasMultiTouchScreen = false
    private val absRanges = mutableMapOf<String, EvdevAxisRange>()

    fun put(line: String) {
        val text = line.trim()
        val candidate = NODE_REGEX.find(text)
        when {
            candidate != null -> {
                reset()
                node = candidate.value
            }
            text.startsWith("bus:") -> bus = text.substringAfter(':').trim().lowercase()
            text.startsWith("vendor ") -> vendor = text.substringAfter(' ').trim().toIntOrNull(16) ?: -1
            text.startsWith("product ") -> product = text.substringAfter(' ').trim().toIntOrNull(16) ?: -1
            text.startsWith("name:") -> name = text.substringAfter(':').trim().trim('"')
            "BTN_SOUTH" in text || "BTN_GAMEPAD" in text || "BTN_A" in text || "0130" in text -> {
                hasGamepadKeys = true
            }
            "ABS_MT_POSITION_X" in text || "ABS_MT_TRACKING_ID" in text -> {
                hasMultiTouchScreen = true
            }
            text.startsWith("ABS_") || "min " in text -> {
                val named = ABS_LINE_REGEX.find(text)
                if (named != null) {
                    val axisName = named.groupValues[1]
                    val min = named.groupValues[2].toIntOrNull()
                    val max = named.groupValues[3].toIntOrNull()
                    val flat = named.groupValues[4].toIntOrNull() ?: 0
                    if (min != null && max != null && max > min) {
                        absRanges[axisName] = EvdevAxisRange(min, max, flat)
                    }
                } else {
                    HEX_ABS_LINE_REGEX.find(text)?.let { m ->
                        val hexCode = m.groupValues[1].lowercase()
                        if (hexCode == "0035" || hexCode == "0039") {
                            hasMultiTouchScreen = true
                        }
                        val axisName = HEX_TO_ABS_NAME[hexCode] ?: return@let
                        val min = m.groupValues[2].toIntOrNull() ?: return@let
                        val max = m.groupValues[3].toIntOrNull() ?: return@let
                        val flat = m.groupValues[4].toIntOrNull() ?: 0
                        if (max > min) absRanges[axisName] = EvdevAxisRange(min, max, flat)
                    }
                }
            }
        }
    }

    private fun reset() {
        node = null
        bus = ""
        vendor = -1
        product = -1
        name = ""
        hasGamepadKeys = false
        hasMultiTouchScreen = false
        absRanges.clear()
    }

    /**
     * Verifies the lightweight header printed by `getevent -v15 -l /dev/input/eventX`,
     * which outputs device path, bus, vendor, product, and name (without repeating the `events:` block).
     */
    fun matchesExpectedHeader(expected: EvdevDeviceDescriptor): Boolean =
        node == expected.node &&
            bus == expected.busHex &&
            vendor == expected.vendorId &&
            product == expected.productId &&
            name.isNotEmpty() &&
            !ControllerDeviceRegistry.isAuxiliarySiblingNode(name)

    fun currentDescriptor(): EvdevDeviceDescriptor? {
        val path = node ?: return null
        if (bus != BUS_BLUETOOTH && bus != BUS_USB) return null
        if (vendor <= 0 || product <= 0) return null
        if (ControllerDeviceRegistry.isAuxiliarySiblingNode(name)) return null
        // Reject touchscreens & touchpads that report MT slots without gamepad buttons
        if (hasMultiTouchScreen && !hasGamepadKeys) return null
        val knownVendor = ControllerDeviceRegistry.isKnownGamepadVendor(vendor)
        val hasStickAxes = "ABS_X" in absRanges || "ABS_Y" in absRanges || "ABS_RX" in absRanges || "ABS_Z" in absRanges
        if (!knownVendor && !hasGamepadKeys && !hasStickAxes) return null
        val transport = when (bus) {
            BUS_BLUETOOTH -> ControllerTransport.BLUETOOTH
            BUS_USB -> ControllerTransport.USB
            else -> ControllerTransport.UNKNOWN
        }
        val hasAnalogTriggers = "ABS_Z" in absRanges || "ABS_RZ" in absRanges ||
            "ABS_BRAKE" in absRanges || "ABS_GAS" in absRanges
        val profile = ControllerDeviceRegistry.resolve(
            vendorId = vendor,
            productId = product,
            deviceName = name,
            hasAnalogTriggers = hasAnalogTriggers,
            hasGamepadSource = hasGamepadKeys || knownVendor,
            hasJoystickAxes = hasStickAxes || knownVendor,
        )
        return EvdevDeviceDescriptor(
            node = path,
            busHex = bus,
            vendorId = vendor,
            productId = product,
            name = name,
            transport = transport,
            profile = profile,
            hasGamepadKeys = hasGamepadKeys,
            absRanges = absRanges.toMap(),
        )
    }

    companion object {
        const val BUS_USB = "0003"
        const val BUS_BLUETOOTH = "0005"
        private val NODE_REGEX = Regex("/dev/input/event[0-9]+$")
        private val ABS_LINE_REGEX = Regex("(ABS_[A-Z0-9_]+).*?min\\s+(-?\\d+).*?max\\s+(-?\\d+)(?:.*?flat\\s+(\\d+))?")
        private val HEX_ABS_LINE_REGEX = Regex("(?:^|\\s)([0-9a-fA-F]{4})\\s*:.*?min\\s+(-?\\d+).*?max\\s+(-?\\d+)(?:.*?flat\\s+(\\d+))?")
        private val HEX_TO_ABS_NAME = mapOf(
            "0000" to "ABS_X",
            "0001" to "ABS_Y",
            "0002" to "ABS_Z",
            "0003" to "ABS_RX",
            "0004" to "ABS_RY",
            "0005" to "ABS_RZ",
            "0009" to "ABS_GAS",
            "000a" to "ABS_BRAKE",
            "0010" to "ABS_HAT0X",
            "0011" to "ABS_HAT0Y",
            "0035" to "ABS_MT_POSITION_X",
            "0039" to "ABS_MT_TRACKING_ID",
        )

        fun discoverAll(reader: BufferedReader): List<EvdevDeviceDescriptor> {
            val parser = GamepadEvdevIdentity()
            val results = mutableListOf<EvdevDeviceDescriptor>()
            var lastEmittedNode: String? = null
            fun flush() {
                val desc = parser.currentDescriptor()
                if (desc != null && desc.node != lastEmittedNode) {
                    results.add(desc)
                    lastEmittedNode = desc.node
                }
            }
            reader.lineSequence().forEach { line ->
                if (NODE_REGEX.containsMatchIn(line.trim())) flush()
                parser.put(line)
            }
            flush()
            return results
        }

        fun discoverMatching(
            reader: BufferedReader,
            vendorId: Int? = null,
            productId: Int? = null,
            allowUsb: Boolean = true,
            preferredBusHex: String? = null,
            deviceName: String? = null,
        ): EvdevDeviceDescriptor? {
            val candidates = discoverAll(reader).filter { desc ->
                (allowUsb || desc.transport == ControllerTransport.BLUETOOTH) &&
                    (vendorId == null || vendorId <= 0 || desc.vendorId == vendorId) &&
                    (productId == null || productId <= 0 || desc.productId == productId)
            }
            if (candidates.isEmpty()) return null
            // Exact bus match takes priority (fixes BT + USB same-model coexistence!)
            if (!preferredBusHex.isNullOrBlank()) {
                candidates.firstOrNull { it.busHex.equals(preferredBusHex, ignoreCase = true) }?.let { return it }
            }
            if (!deviceName.isNullOrBlank()) {
                candidates.firstOrNull { it.name.equals(deviceName, ignoreCase = true) }?.let { return it }
            }
            // Prefer Bluetooth over USB if unspecified
            return candidates.firstOrNull { it.transport == ControllerTransport.BLUETOOTH } ?: candidates.first()
        }

        fun discoverForTarget(reader: BufferedReader, target: GamepadTargetSpec): EvdevDeviceDescriptor? {
            // Never silently take over an unrelated controller when the requested one disappears.
            val identified = target.vendorId > 0 || target.productId > 0
            val matches = discoverAll(reader).filter { device ->
                (target.vendorId <= 0 || device.vendorId == target.vendorId) &&
                    (target.productId <= 0 || device.productId == target.productId) &&
                    (identified || target.deviceName.isBlank() || device.name.equals(target.deviceName, true))
            }
            return matches.maxByOrNull { device ->
                val bus = if (device.busHex.equals(target.preferredBusHex, true)) 16 else 0
                val keys = if (device.hasGamepadKeys) 8 else 0
                val sticks = if ("ABS_X" in device.absRanges && "ABS_Y" in device.absRanges) 4 else 0
                val name = if (device.name.equals(target.deviceName, true)) 2 else 0
                bus + keys + sticks + name + if (device.transport == ControllerTransport.BLUETOOTH) 1 else 0
            }
        }
    }
}
