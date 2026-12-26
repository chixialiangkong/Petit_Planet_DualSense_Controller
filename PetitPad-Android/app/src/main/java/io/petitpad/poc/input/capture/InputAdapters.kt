package io.petitpad.poc.input.capture

import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import io.petitpad.poc.input.model.AxisRangeInfo
import io.petitpad.poc.input.model.AxisSampleFrame
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.DeviceTransportInference
import io.petitpad.poc.input.model.RawInputEvent

/**
 * Extracts full hardware capabilities from Android [InputDevice] without mutating or inventing
 * unsupported fields. Only marks USB/INTERNAL when reliably backed by system APIs; never asserts
 * Bluetooth solely from a device name string.
 */
object DeviceCapabilityBuilder {

    private val STICK_AXIS_SET = setOf(
        MotionEvent.AXIS_X,
        MotionEvent.AXIS_Y,
        MotionEvent.AXIS_Z,
        MotionEvent.AXIS_RX,
        MotionEvent.AXIS_RY,
        MotionEvent.AXIS_RZ,
    )

    fun fromInputDevice(
        device: InputDevice,
        usbVidPids: Set<Pair<Int, Int>> = emptySet(),
        lastEventTimeMs: Long = 0L,
    ): DeviceCapabilities {
        val descriptor = runCatching { device.descriptor.orEmpty() }.getOrDefault("")
        val vendorId = runCatching { device.vendorId }.getOrDefault(0)
        val productId = runCatching { device.productId }.getOrDefault(0)
        val keyboardType = runCatching { device.keyboardType }.getOrDefault(InputDevice.KEYBOARD_TYPE_NONE)
        val isExternal = runCatching { device.isExternal }.getOrDefault(true)
        val isVirtual = runCatching { device.isVirtual }.getOrDefault(false)

        val hasGamepadKeys = runCatching {
            device.hasKeys(*DeviceClassifier.GAMEPAD_PROBE_KEYCODES).any { it }
        }.getOrDefault(false)
        val hasDpadKeys = runCatching {
            device.hasKeys(*DeviceClassifier.DPAD_PROBE_KEYCODES).any { it }
        }.getOrDefault(false)
        val hasAlphaNumericKeys = runCatching {
            device.hasKeys(*DeviceClassifier.ALPHA_PROBE_KEYCODES).count { it } >= 4
        }.getOrDefault(false)

        val ranges = runCatching {
            device.motionRanges.orEmpty().map { r ->
                AxisRangeInfo(
                    axis = r.axis,
                    source = r.source,
                    min = r.min,
                    max = r.max,
                    flat = r.flat,
                    fuzz = r.fuzz,
                    resolution = r.resolution,
                )
            }
        }.getOrDefault(emptyList())

        val hasJoystickAxes = ranges.any { it.isValid && it.axis in STICK_AXIS_SET }
        val hasHatAxes = ranges.any {
            it.isValid && (it.axis == MotionEvent.AXIS_HAT_X || it.axis == MotionEvent.AXIS_HAT_Y)
        }

        val usbMatch = isExternal && vendorId > 0 && productId > 0 &&
            (vendorId to productId) in usbVidPids
        val transport = when {
            !isExternal -> DeviceTransportInference.INTERNAL
            usbMatch -> DeviceTransportInference.USB
            else -> DeviceTransportInference.UNKNOWN
        }

        return DeviceCapabilities(
            deviceId = device.id,
            name = device.name.orEmpty(),
            vendorId = vendorId,
            productId = productId,
            descriptor = descriptor,
            sources = device.sources,
            keyboardType = keyboardType,
            isVirtual = isVirtual,
            isExternal = isExternal,
            hasGamepadKeys = hasGamepadKeys,
            hasDpadKeys = hasDpadKeys,
            hasAlphaNumericKeys = hasAlphaNumericKeys,
            hasJoystickAxes = hasJoystickAxes,
            hasHatAxes = hasHatAxes,
            motionRanges = ranges,
            connected = true,
            lastEventTimeMs = lastEventTimeMs,
            transport = transport,
        )
    }
}

/**
 * Converts Android [KeyEvent] to [RawInputEvent.RawKeyEvent] without performing any game action logic.
 */
object KeyInputAdapter {
    fun fromAndroid(event: KeyEvent, deviceSignature: String): RawInputEvent.RawKeyEvent =
        RawInputEvent.RawKeyEvent(
            deviceId = event.deviceId,
            deviceSignature = deviceSignature,
            keyCode = event.keyCode,
            scanCode = event.scanCode,
            action = event.action,
            repeatCount = event.repeatCount,
            metaState = event.metaState,
            source = event.source,
            eventTimeMs = event.eventTime,
            isCanceled = event.isCanceled,
        )
}

/**
 * Converts Android [MotionEvent] to [RawInputEvent.RawMotionEvent], consuming all chronological
 * historical samples (`0 until historySize`) before the current sample, and reading ONLY axes
 * present in [trackedAxes] so missing axes are never synthesized as 0.
 */
object MotionInputAdapter {
    fun fromAndroid(
        event: MotionEvent,
        deviceSignature: String,
        trackedAxes: IntArray,
    ): RawInputEvent.RawMotionEvent {
        val hist = event.historySize.coerceAtLeast(0)
        val sampleCount = hist + 1
        val samples = ArrayList<AxisSampleFrame>(sampleCount)
        val axisCount = trackedAxes.size

        if (axisCount > 0) {
            for (h in 0 until hist) {
                val vals = FloatArray(axisCount)
                for (i in 0 until axisCount) {
                    vals[i] = event.getHistoricalAxisValue(trackedAxes[i], h)
                }
                samples.add(
                    AxisSampleFrame(
                        eventTimeMs = event.getHistoricalEventTime(h),
                        axes = trackedAxes,
                        values = vals,
                        count = axisCount,
                    ),
                )
            }
            val currentVals = FloatArray(axisCount)
            for (i in 0 until axisCount) {
                currentVals[i] = event.getAxisValue(trackedAxes[i])
            }
            samples.add(
                AxisSampleFrame(
                    eventTimeMs = event.eventTime,
                    axes = trackedAxes,
                    values = currentVals,
                    count = axisCount,
                ),
            )
        }

        return RawInputEvent.RawMotionEvent(
            deviceId = event.deviceId,
            deviceSignature = deviceSignature,
            source = event.source,
            actionMasked = event.actionMasked,
            eventTimeMs = event.eventTime,
            samples = samples,
            historySize = hist,
        )
    }
}
