package io.petitpad.poc.controller

import android.content.Context
import android.hardware.input.InputManager
import android.hardware.usb.UsbManager
import android.os.SystemClock
import android.util.Log
import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import androidx.compose.runtime.mutableStateOf
import io.petitpad.poc.input.capture.DeviceCapabilityBuilder
import io.petitpad.poc.input.capture.DeviceClassifier
import io.petitpad.poc.input.capture.KeyInputAdapter
import io.petitpad.poc.input.capture.MotionInputAdapter
import io.petitpad.poc.input.diagnostic.DeviceCompatibilityReport
import io.petitpad.poc.input.diagnostic.InputDiagnostics
import io.petitpad.poc.input.diagnostic.InputDiagnosticsRuntime
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.DeviceClassificationResult
import io.petitpad.poc.input.model.InputCodeNames
import io.petitpad.poc.input.model.InputDeviceClass
import io.petitpad.poc.input.model.NormalizedGamepadState
import io.petitpad.poc.input.model.RawInputEvent
import io.petitpad.poc.input.normalize.InputNormalizer
import io.petitpad.poc.input.normalize.UncalibratedTelemetry
import io.petitpad.poc.input.profile.DeviceProfileFileStore
import io.petitpad.poc.input.profile.DeviceProfileRepository
import java.util.Locale
import kotlinx.coroutines.flow.StateFlow

data class ControllerReading(
    val id: Int,
    val name: String,
    val descriptor: String = "",
    val vendor: Int,
    val product: Int,
    val transport: String,
    val transportType: ControllerTransport = ControllerTransport.UNKNOWN,
    val dualSense: String?,
    val profile: ControllerProfile = ControllerDeviceRegistry.resolve(vendor, product, name),
    val axes: String,
    val state: ControllerState = ControllerState(),
    val lastKey: String = "等待按键",
    val lastMotion: String = "等待摇杆",
    val keys: Int = 0,
    val motions: Int = 0,
    val eventRateHz: Float = 0f,
    val usbMatch: Boolean = false,
    val deviceSignature: String = "",
    val deviceClass: InputDeviceClass = InputDeviceClass.CONFIRMED_GAMEPAD,
    val confirmedByUser: Boolean = false,
) {
    val inputVerified: Boolean get() = keys > 0 || motions > 0
    val usableForGame: Boolean
        get() = confirmedByUser ||
            (deviceClass == InputDeviceClass.CONFIRMED_GAMEPAD && profile.compatibility != GamepadCompatibility.UNCONFIRMED)
}

/**
 * Pure transport classifier separating Bluetooth vs USB accurately even when two controllers
 * of the EXACT same VID/PID are connected simultaneously (Issue #1).
 */
internal object ControllerTransportClassifier {
    data class UsbCandidate(val vendorId: Int, val productId: Int, val productName: String?)
    data class InputCandidate(
        val id: Int,
        val name: String,
        val descriptor: String,
        val vendorId: Int,
        val productId: Int,
        val isExternal: Boolean,
    )

    fun classifyAll(
        inputs: List<InputCandidate>,
        usbDevices: List<UsbCandidate>,
    ): Map<Int, ControllerTransport> {
        val result = mutableMapOf<Int, ControllerTransport>()
        val byVidPid = inputs.groupBy { it.vendorId to it.productId }
        for ((vidPid, group) in byVidPid) {
            val matchingUsb = usbDevices.filter { it.vendorId == vidPid.first && it.productId == vidPid.second }
            if (matchingUsb.isEmpty()) {
                for (dev in group) {
                    result[dev.id] = if (!dev.isExternal) ControllerTransport.INTERNAL else ControllerTransport.BLUETOOTH
                }
                continue
            }
            val external = group.filter { it.isExternal }
            for (dev in group.filter { !it.isExternal }) {
                result[dev.id] = ControllerTransport.INTERNAL
            }
            if (external.size <= matchingUsb.size) {
                // Every external device of this VID:PID has a backing USB device
                for (dev in external) result[dev.id] = ControllerTransport.USB
            } else {
                // Coexistence of same-model USB + Bluetooth controllers!
                // Score candidates most likely to be USB: exact productName match or non-wireless/USB descriptor clues.
                val usbNames = matchingUsb.mapNotNull { it.productName?.lowercase(Locale.ROOT) }.toSet()
                val ranked = external.sortedByDescending { cand ->
                    var score = 0
                    val lowerName = cand.name.lowercase(Locale.ROOT)
                    if (lowerName in usbNames) score += 10
                    if ("usb" in lowerName || "wired" in lowerName) score += 6
                    if ("wireless" in lowerName || "bluetooth" in lowerName) score -= 2
                    if ("bt" in cand.descriptor.lowercase(Locale.ROOT)) score -= 5
                    score
                }
                val usbIds = ranked.take(matchingUsb.size).map { it.id }.toSet()
                for (dev in external) {
                    result[dev.id] = if (dev.id in usbIds) ControllerTransport.USB else ControllerTransport.BLUETOOTH
                }
            }
        }
        return result
    }
}

class ControllerMonitor(
    context: Context,
    private val profileStore: DeviceProfileFileStore = DeviceProfileRepository.get(context),
    private val diagnostics: InputDiagnostics = InputDiagnosticsRuntime.shared,
) : InputManager.InputDeviceListener {
    private val input = context.getSystemService(InputManager::class.java)
    private val usb = context.getSystemService(UsbManager::class.java)

    val readings = mutableStateOf<List<ControllerReading>>(emptyList())
    val suspectedKeyboardGamepads = mutableStateOf<List<DeviceCompatibilityReport>>(emptyList())
    val diagnosticReports: StateFlow<List<DeviceCompatibilityReport>> = diagnostics.snapshot
    val connectionNotice: StateFlow<String> = diagnostics.lastDisconnectOrReconnectNotice

    /**
     * Optional read-only raw key hook for the Controller Test / Learning UI.
     * System-protected keys (volume/power/navigation) are still excluded before invoking this callback.
     */
    @Volatile
    var onRawKeyObserved: ((RawInputEvent.RawKeyEvent) -> Unit)? = null

    /**
     * Optional read-only hook fired on each normalized motion update with uncalibrated hardware
     * stick & trigger telemetry so interactive center/travel calibrators can sample live hardware values.
     */
    @Volatile
    var onUncalibratedTelemetry: ((deviceId: Int, telemetry: UncalibratedTelemetry) -> Unit)? = null

    fun uncalibratedTelemetry(deviceId: Int): UncalibratedTelemetry =
        normalizer.uncalibratedTelemetryFor(deviceId) ?: UncalibratedTelemetry()

    private val normalizer = InputNormalizer(profileLookup = { sig -> profileStore.load(sig) })
    private val capabilitiesById = linkedMapOf<Int, DeviceCapabilities>()
    private val rateWindowStart = mutableMapOf<Int, Long>()
    private val rateWindowCount = mutableMapOf<Int, Int>()
    private val lastRateHz = mutableMapOf<Int, Float>()
    @Volatile
    private var registered = false

    @Synchronized
    fun start() {
        if (!registered) {
            input.registerInputDeviceListener(this, null)
            registered = true
        }
        refresh()
    }

    @Synchronized
    fun stop() {
        if (registered) {
            runCatching { input.unregisterInputDeviceListener(this) }
            registered = false
        }
        clearHeldState("停止前台监测，清空按键与摇杆状态")
    }

    fun clearHeldState(reason: String = "窗口失焦，已清空按键与摇杆状态") {
        val now = SystemClock.uptimeMillis()
        normalizer.resetAll(reason, now)
        for (id in capabilitiesById.keys.toList()) {
            diagnostics.recordReset(id, reason)
        }
        readings.value = readings.value.map { it.copy(state = ControllerState(), eventRateHz = 0f) }
    }

    fun reloadDeviceProfile(deviceSignature: String) {
        profileStore.invalidateCache()
        normalizer.reloadProfileForSignature(deviceSignature)
        refresh()
    }

    private fun recordEventRate(deviceId: Int): Float {
        val now = SystemClock.elapsedRealtime()
        val start = rateWindowStart.getOrPut(deviceId) { now }
        val count = (rateWindowCount[deviceId] ?: 0) + 1
        rateWindowCount[deviceId] = count
        val elapsed = now - start
        if (elapsed >= 500L) {
            val hz = count * 1000f / elapsed
            lastRateHz[deviceId] = hz
            rateWindowStart[deviceId] = now
            rateWindowCount[deviceId] = 0
            return hz
        }
        return lastRateHz[deviceId] ?: (if (elapsed > 0) count * 1000f / elapsed else 0f)
    }

    fun refresh() {
        val previous = readings.value.associateBy { it.id }
        val usbDevices = usb?.deviceList?.values.orEmpty().map {
            ControllerTransportClassifier.UsbCandidate(it.vendorId, it.productId, it.productName)
        }
        val usbVidPids = usbDevices.map { it.vendorId to it.productId }.toSet()
        val allInputDevices = input.inputDeviceIds.asSequence()
            .mapNotNull(input::getInputDevice)
            .sortedBy { it.id }
            .toList()

        val classifiedDevices = mutableListOf<Triple<DeviceCapabilities, DeviceClassificationResult, io.petitpad.poc.input.profile.DeviceProfile?>>()
        val activeIds = mutableSetOf<Int>()
        val usableInputDevices = mutableListOf<Triple<InputDevice, DeviceCapabilities, DeviceClassificationResult>>()

        for (device in allInputDevices) {
            val caps = DeviceCapabilityBuilder.fromInputDevice(device, usbVidPids)
            activeIds.add(device.id)
            capabilitiesById[device.id] = caps
            val cls = normalizer.registerOrUpdateDevice(caps)
            val savedProfile = profileStore.load(caps.deviceSignature)
            classifiedDevices.add(Triple(caps, cls, savedProfile))
            if (DeviceClassifier.isAuthorizedForMapping(cls, savedProfile)) {
                usableInputDevices.add(Triple(device, caps, cls))
            }
        }

        // Remove stale disconnected devices from normalizer & tracking maps
        val removedIds = capabilitiesById.keys.filter { it !in activeIds }
        for (id in removedIds) {
            capabilitiesById.remove(id)
            normalizer.onDeviceRemoved(id, "设备已移除", SystemClock.uptimeMillis())
        }

        diagnostics.syncDevices(
            devices = classifiedDevices,
            resolvedAxesProvider = { id -> normalizer.resolvedAxesFor(id) },
            autoMatchProvider = { id -> normalizer.autoMatchFor(id) },
        )
        suspectedKeyboardGamepads.value = diagnostics.snapshot.value.filter {
            it.isSuspectedKeyboardGamepad && !it.authorizedForMapping
        }

        val transportMap = ControllerTransportClassifier.classifyAll(
            inputs = usableInputDevices.map { (dev, caps, _) ->
                ControllerTransportClassifier.InputCandidate(
                    id = dev.id,
                    name = dev.name,
                    descriptor = caps.descriptor,
                    vendorId = dev.vendorId,
                    productId = dev.productId,
                    isExternal = dev.isExternal,
                )
            },
            usbDevices = usbDevices,
        )

        readings.value = usableInputDevices.map { (device, caps, cls) ->
            val old = previous[device.id]?.takeIf {
                it.name == device.name && it.vendor == device.vendorId && it.product == device.productId
            }
            val savedProfile = profileStore.load(caps.deviceSignature)
            val confirmedByUser = savedProfile?.confirmedAsGamepad == true
            val transportType = transportMap[device.id] ?: ControllerTransport.UNKNOWN
            val usbMatch = transportType == ControllerTransport.USB
            val resolvedAxes = normalizer.resolvedAxesFor(device.id)
            val hasAnalogTriggers = resolvedAxes?.let {
                it.leftTriggerCandidates.isNotEmpty() || it.rightTriggerCandidates.isNotEmpty()
            } == true
            val joystickRanges = device.motionRanges.filter { it.source == InputDevice.SOURCE_JOYSTICK }
            val profile = ControllerDeviceRegistry.resolve(
                vendorId = device.vendorId,
                productId = device.productId,
                deviceName = device.name,
                hasAnalogTriggers = hasAnalogTriggers,
                hasGamepadSource = device.supportsSource(InputDevice.SOURCE_GAMEPAD) || caps.hasGamepadKeys || confirmedByUser,
                hasJoystickAxes = joystickRanges.isNotEmpty() || caps.hasJoystickAxes,
            )
            val dualSense = if (device.vendorId == 0x054c) when (device.productId) {
                0x0ce6 -> "DualSense"
                0x0df2 -> "DualSense Edge"
                else -> null
            } else null
            val normState = normalizer.snapshotFor(device.id)?.toControllerState() ?: old?.state ?: ControllerState()
            ControllerReading(
                id = device.id,
                name = device.name,
                descriptor = caps.descriptor,
                vendor = device.vendorId,
                product = device.productId,
                transport = transportType.label,
                transportType = transportType,
                dualSense = dualSense,
                profile = profile,
                axes = joystickRanges.joinToString { MotionEvent.axisToString(it.axis).removePrefix("AXIS_") },
                state = normState,
                lastKey = old?.lastKey ?: "等待按键",
                lastMotion = old?.lastMotion ?: "等待摇杆",
                keys = old?.keys ?: 0,
                motions = old?.motions ?: 0,
                eventRateHz = old?.eventRateHz ?: 0f,
                usbMatch = usbMatch,
                deviceSignature = caps.deviceSignature,
                deviceClass = cls.deviceClass,
                confirmedByUser = confirmedByUser,
            )
        }

        val connected = activeIds
        rateWindowStart.keys.retainAll(connected)
        rateWindowCount.keys.retainAll(connected)
        lastRateHz.keys.retainAll(connected)
    }

    fun key(event: KeyEvent) {
        val device = event.device ?: return
        if (device.isVirtual) return
        if (event.action != KeyEvent.ACTION_DOWN && event.action != KeyEvent.ACTION_UP) return

        val caps = capabilitiesById[device.id] ?: run {
            refresh()
            capabilitiesById[device.id]
        } ?: return

        val raw = KeyInputAdapter.fromAndroid(event, caps.deviceSignature)

        // Feed learning observer for non-system keys so suspected keyboard gamepads can be learned safely
        if (!DeviceClassifier.isSystemProtectedKey(raw.keyCode)) {
            onRawKeyObserved?.invoke(raw)
        }

        val outcome = normalizer.process(raw)
        diagnostics.recordKey(
            raw = raw,
            outcome = outcome,
            touchBackendReady = false,
            inDiagnosticReadOnly = true,
        )

        // Re-check suspected keyboard gamepad promotion if a keyboard device emitted a gamepad keycode
        val updatedCls = normalizer.classificationFor(device.id)
        if (updatedCls != null && updatedCls.deviceClass == InputDeviceClass.SUSPECTED_KEYBOARD_GAMEPAD) {
            suspectedKeyboardGamepads.value = diagnostics.snapshot.value.filter {
                it.isSuspectedKeyboardGamepad && !it.authorizedForMapping
            }
        }

        if (readings.value.none { it.id == event.deviceId }) return
        val hz = recordEventRate(event.deviceId)
        val countDelta = if (event.action == KeyEvent.ACTION_DOWN && event.repeatCount > 0) 0 else 1
        update(event.deviceId) {
            it.copy(
                state = outcome.state.toControllerState(),
                lastKey = "${InputCodeNames.keyCodeName(event.keyCode)} / scan ${event.scanCode} / " +
                    "${if (event.action == KeyEvent.ACTION_DOWN) "DOWN" else "UP"}" +
                    (if (event.repeatCount > 0) " (rep=${event.repeatCount})" else "") +
                    " · ${outcome.disposition.label}",
                keys = it.keys + countDelta,
                eventRateHz = hz,
            )
        }
    }

    fun motion(event: MotionEvent) {
        val device = event.device ?: return
        if (device.isVirtual) return

        val caps = capabilitiesById[device.id] ?: run {
            refresh()
            capabilitiesById[device.id]
        } ?: return

        val trackedAxes = normalizer.resolvedAxesFor(device.id)?.trackedAxes() ?: IntArray(0)
        if (trackedAxes.isEmpty()) return

        val raw = MotionInputAdapter.fromAndroid(event, caps.deviceSignature, trackedAxes)
        val outcome = normalizer.process(raw)
        normalizer.uncalibratedTelemetryFor(device.id)?.let { telemetry ->
            onUncalibratedTelemetry?.invoke(device.id, telemetry)
        }
        diagnostics.recordMotion(
            raw = raw,
            outcome = outcome,
            touchBackendReady = false,
            inDiagnosticReadOnly = true,
        )

        if (readings.value.none { it.id == event.deviceId }) return
        val hz = recordEventRate(event.deviceId)
        update(event.deviceId) { reading ->
            reading.copy(
                state = outcome.state.toControllerState(),
                lastMotion = "source 0x${event.source.toString(16)} / hist=${event.historySize} / ${event.eventTime} ms",
                motions = reading.motions + 1,
                eventRateHz = hz,
            )
        }
    }

    private inline fun update(id: Int, transform: (ControllerReading) -> ControllerReading) {
        readings.value = readings.value.map { if (it.id == id) transform(it) else it }
    }

    override fun onInputDeviceAdded(id: Int) {
        refresh()
        if (readings.value.any { it.id == id }) Log.i("PetitPad", "Controller added id=$id")
    }

    override fun onInputDeviceRemoved(id: Int) {
        normalizer.onDeviceRemoved(id, "手柄已断开连接", SystemClock.uptimeMillis())
        diagnostics.recordReset(id, "手柄已断开连接，按键与摇杆状态已清空")
        if (readings.value.any { it.id == id }) Log.i("PetitPad", "Controller removed id=$id")
        refresh()
    }

    override fun onInputDeviceChanged(id: Int) {
        normalizer.resetDevice(id, "设备能力变化，重置输入状态", SystemClock.uptimeMillis())
        diagnostics.recordReset(id, "设备能力变化，已重新读取轴范围")
        refresh()
    }

    companion object {
        /**
         * Capability-aware check replacing the old rigid `SOURCE_GAMEPAD || SOURCE_JOYSTICK` whitelist.
         * Returns `true` for confirmed gamepads (and excludes virtual, pointer, and plain keyboard devices).
         * For user-confirmed keyboard-like gamepads, call [isUsableGamepad].
         */
        fun isController(device: InputDevice): Boolean {
            val caps = DeviceCapabilityBuilder.fromInputDevice(device)
            val cls = DeviceClassifier.classify(caps)
            return cls.deviceClass == InputDeviceClass.CONFIRMED_GAMEPAD
        }

        /**
         * Returns `true` for both confirmed gamepads AND suspected keyboard-like/unknown devices
         * explicitly confirmed by the user in [profileStore].
         */
        fun isUsableGamepad(device: InputDevice, profileStore: DeviceProfileFileStore): Boolean {
            val caps = DeviceCapabilityBuilder.fromInputDevice(device)
            val cls = DeviceClassifier.classify(caps)
            val saved = profileStore.load(caps.deviceSignature)
            return DeviceClassifier.isAuthorizedForMapping(cls, saved)
        }

        fun usbId(vendor: Int, product: Int): String = String.format(Locale.ROOT, "%04X:%04X", vendor, product)

        internal fun NormalizedGamepadState.toControllerState(): ControllerState = ControllerState(
            leftStickX = rawLeftX,
            leftStickY = rawLeftY,
            rightStickX = rawRightX,
            rightStickY = rawRightY,
            leftTrigger = leftTrigger,
            rightTrigger = rightTrigger,
            buttonSouth = south,
            buttonEast = east,
            buttonWest = west,
            buttonNorth = north,
            dpad = Dpad(
                x = when {
                    dpadLeft -> -1
                    dpadRight -> 1
                    else -> 0
                },
                y = when {
                    dpadUp -> -1
                    dpadDown -> 1
                    else -> 0
                },
            ),
            leftShoulder = l1,
            rightShoulder = r1,
            leftStickButton = l3,
            rightStickButton = r3,
            options = start,
            share = back || share,
            ps = guide,
            touchpad = if (touchpad) true else null,
        )
    }
}
