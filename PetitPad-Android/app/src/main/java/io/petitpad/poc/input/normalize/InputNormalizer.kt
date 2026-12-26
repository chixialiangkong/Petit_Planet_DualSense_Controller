package io.petitpad.poc.input.normalize

import android.view.InputDevice
import android.view.KeyEvent
import io.petitpad.poc.controller.ControllerDeviceRegistry
import io.petitpad.poc.controller.ControllerProfile
import io.petitpad.poc.input.capture.DeviceClassifier
import io.petitpad.poc.input.model.AxisSampleFrame
import io.petitpad.poc.input.model.ButtonPhase
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.DeviceClassificationResult
import io.petitpad.poc.input.model.InputDisposition
import io.petitpad.poc.input.model.NormalizedGamepadState
import io.petitpad.poc.input.model.NormalizedInputEvent
import io.petitpad.poc.input.model.RawInputEvent
import io.petitpad.poc.input.model.StandardButton
import io.petitpad.poc.input.profile.AutoMatchResult
import io.petitpad.poc.input.profile.DeviceAutoProfileMatcher
import io.petitpad.poc.input.profile.DeviceProfile

data class UncalibratedTelemetry(
    val leftX: Float = 0f,
    val leftY: Float = 0f,
    val rightX: Float = 0f,
    val rightY: Float = 0f,
    val leftTrigger: Float = 0f,
    val rightTrigger: Float = 0f,
)

data class NormalizationOutcome(
    val deviceId: Int,
    val deviceKey: String,
    val disposition: InputDisposition,
    val reason: String,
    val events: List<NormalizedInputEvent>,
    val state: NormalizedGamepadState,
    val unknownKeyCode: Int? = null,
    val unknownScanCode: Int? = null,
    val processedSamples: Int = 0,
)

/**
 * Stateful, per-device isolated input normalizer turning raw Android KeyEvent / MotionEvent
 * streams into BOTH an ordered [NormalizedInputEvent] stream AND an immutable
 * [NormalizedGamepadState] snapshot.
 *
 * Guarantees:
 * - Multi-device isolation: events from device A never merge with or pollute device B.
 * - Optional active-device gating: switching active devices resets the previous device cleanly
 *   and rejects stale late events from old/disconnected devices.
 * - Chronological consumption of all MotionEvent historical samples without duplicate replay.
 * - Missing axes never overwrite existing valid stick/trigger values with synthetic 0.
 * - HAT & DPAD KeyEvent arbitration prevents double triggers and stuck directions.
 * - Digital + analog trigger arbitration with hysteresis and multi-axis deduplication.
 * - Explicit `resetDevice` / `resetAll` emits clean UP/zero release events for every held control.
 */
class InputNormalizer(
    private val profileLookup: (deviceSignature: String) -> DeviceProfile? = { null },
) {
    private class DeviceSlot(
        var capabilities: DeviceCapabilities,
        var controllerProfile: ControllerProfile,
        var classification: DeviceClassificationResult,
        var autoMatch: AutoMatchResult,
        var savedProfile: DeviceProfile?,
        var deviceProfile: DeviceProfile?,
        var resolvedAxes: ResolvedAxisMap,
        var observedGamepadKey: Boolean = false,
    ) {
        val leftDeadzone = DeadzoneProcessor()
        val rightDeadzone = DeadzoneProcessor()
        val leftTrigger = SingleTriggerNormalizer()
        val rightTrigger = SingleTriggerNormalizer()
        val dpad = DpadArbitrator()
        val heldButtons = linkedSetOf<StandardButton>()
        val activeRawKeysToButton = hashMapOf<Int, StandardButton>()
        var emittedL2ButtonDown = false
        var emittedR2ButtonDown = false

        var uncalibratedLeftX = 0f
        var uncalibratedLeftY = 0f
        var uncalibratedRightX = 0f
        var uncalibratedRightY = 0f
        var rawLeftX = 0f
        var rawLeftY = 0f
        var rawRightX = 0f
        var rawRightY = 0f
        var leftX = 0f
        var leftY = 0f
        var rightX = 0f
        var rightY = 0f
        var lastMotionTimeMs = Long.MIN_VALUE
        var lastSampleFrame: AxisSampleFrame? = null
        var lastEventTimeMs = 0L

        init {
            applyProfileTuning()
        }

        fun applyProfileTuning() {
            val dz = deviceProfile?.deadzone
            leftDeadzone.updateConfig(
                DeadzoneConfig(
                    deadZone = dz?.leftDeadzone ?: 0.12f,
                    responseCurve = dz?.leftCurve ?: 1.0f,
                    sensitivity = dz?.leftSensitivity ?: 1.0f,
                    enableDriftGuard = dz?.enableDriftGuard ?: false,
                    driftGuardThreshold = dz?.driftGuardThreshold ?: 0.03f,
                ),
            )
            rightDeadzone.updateConfig(
                DeadzoneConfig(
                    deadZone = dz?.rightDeadzone ?: 0.15f,
                    responseCurve = dz?.rightCurve ?: 1.0f,
                    sensitivity = dz?.rightSensitivity ?: 1.0f,
                    enableDriftGuard = dz?.enableDriftGuard ?: false,
                    driftGuardThreshold = dz?.driftGuardThreshold ?: 0.03f,
                ),
            )
            val tr = deviceProfile?.trigger
            leftTrigger.updateConfig(
                TriggerHysteresisConfig(
                    activationThreshold = tr?.leftActivation ?: 0.35f,
                    releaseThreshold = tr?.leftRelease ?: 0.18f,
                    minTravel = tr?.leftMinTravel ?: 0f,
                    maxTravel = tr?.leftMaxTravel ?: 1f,
                ),
            )
            rightTrigger.updateConfig(
                TriggerHysteresisConfig(
                    activationThreshold = tr?.rightActivation ?: 0.35f,
                    releaseThreshold = tr?.rightRelease ?: 0.18f,
                    minTravel = tr?.rightMinTravel ?: 0f,
                    maxTravel = tr?.rightMaxTravel ?: 1f,
                ),
            )
        }

        fun snapshot(): NormalizedGamepadState = NormalizedGamepadState(
            deviceKey = capabilities.deviceSignature,
            deviceId = capabilities.deviceId,
            timestampMs = lastEventTimeMs,
            leftX = leftX,
            leftY = leftY,
            rightX = rightX,
            rightY = rightY,
            rawLeftX = rawLeftX,
            rawLeftY = rawLeftY,
            rawRightX = rawRightX,
            rawRightY = rawRightY,
            leftTrigger = leftTrigger.effectiveValue,
            rightTrigger = rightTrigger.effectiveValue,
            leftTriggerActive = leftTrigger.active,
            rightTriggerActive = rightTrigger.active,
            south = StandardButton.SOUTH in heldButtons,
            east = StandardButton.EAST in heldButtons,
            west = StandardButton.WEST in heldButtons,
            north = StandardButton.NORTH in heldButtons,
            l1 = StandardButton.L1 in heldButtons,
            r1 = StandardButton.R1 in heldButtons,
            l2 = StandardButton.L2 in heldButtons || leftTrigger.active,
            r2 = StandardButton.R2 in heldButtons || rightTrigger.active,
            l3 = StandardButton.L3 in heldButtons,
            r3 = StandardButton.R3 in heldButtons,
            start = StandardButton.START in heldButtons,
            back = StandardButton.BACK in heldButtons,
            guide = StandardButton.GUIDE in heldButtons,
            share = StandardButton.SHARE in heldButtons,
            touchpad = StandardButton.TOUCHPAD in heldButtons,
            dpadUp = dpad.isPressed(StandardButton.DPAD_UP),
            dpadDown = dpad.isPressed(StandardButton.DPAD_DOWN),
            dpadLeft = dpad.isPressed(StandardButton.DPAD_LEFT),
            dpadRight = dpad.isPressed(StandardButton.DPAD_RIGHT),
            hatX = dpad.hatX,
            hatY = dpad.hatY,
        )
    }

    private val slots = linkedMapOf<Int, DeviceSlot>()
    private var activeDeviceId: Int? = null

    @Synchronized
    fun registerOrUpdateDevice(capabilities: DeviceCapabilities): DeviceClassificationResult {
        val existing = slots[capabilities.deviceId]
        val observedKey = existing?.observedGamepadKey == true
        val classification = DeviceClassifier.classify(capabilities, observedKey)
        val autoMatch = DeviceAutoProfileMatcher.match(capabilities, observedKey)
        val savedProfile = profileLookup(capabilities.deviceSignature)
        val effectiveProfile = savedProfile ?: autoMatch.profile
        val controllerProfile = autoMatch.controllerProfile
        val resolvedAxes = AxisNormalizerEngine.resolveAxes(capabilities, controllerProfile, savedProfile)

        if (existing != null && existing.capabilities.deviceSignature == capabilities.deviceSignature) {
            existing.capabilities = capabilities
            existing.controllerProfile = controllerProfile
            existing.classification = classification
            existing.autoMatch = autoMatch
            existing.savedProfile = savedProfile
            existing.deviceProfile = effectiveProfile
            existing.resolvedAxes = resolvedAxes
            existing.applyProfileTuning()
        } else {
            slots[capabilities.deviceId] = DeviceSlot(
                capabilities = capabilities,
                controllerProfile = controllerProfile,
                classification = classification,
                autoMatch = autoMatch,
                savedProfile = savedProfile,
                deviceProfile = effectiveProfile,
                resolvedAxes = resolvedAxes,
                observedGamepadKey = observedKey,
            )
        }
        return classification
    }

    @Synchronized
    fun reloadProfileForSignature(deviceSignature: String) {
        val updated = profileLookup(deviceSignature)
        for (slot in slots.values) {
            if (slot.capabilities.deviceSignature == deviceSignature) {
                slot.savedProfile = updated
                slot.deviceProfile = updated ?: slot.autoMatch.profile
                slot.resolvedAxes = AxisNormalizerEngine.resolveAxes(slot.capabilities, slot.controllerProfile, updated)
                slot.applyProfileTuning()
            }
        }
    }

    @Synchronized
    fun resolvedAxesFor(deviceId: Int): ResolvedAxisMap? = slots[deviceId]?.resolvedAxes

    @Synchronized
    fun classificationFor(deviceId: Int): DeviceClassificationResult? = slots[deviceId]?.classification

    @Synchronized
    fun autoMatchFor(deviceId: Int): AutoMatchResult? = slots[deviceId]?.autoMatch

    @Synchronized
    fun effectiveProfileFor(deviceId: Int): DeviceProfile? = slots[deviceId]?.deviceProfile

    @Synchronized
    fun uncalibratedTelemetryFor(deviceId: Int): UncalibratedTelemetry? = slots[deviceId]?.let { s ->
        UncalibratedTelemetry(
            leftX = s.uncalibratedLeftX,
            leftY = s.uncalibratedLeftY,
            rightX = s.uncalibratedRightX,
            rightY = s.uncalibratedRightY,
            leftTrigger = s.leftTrigger.rawAnalogValue,
            rightTrigger = s.rightTrigger.rawAnalogValue,
        )
    }

    @Synchronized
    fun snapshotFor(deviceId: Int): NormalizedGamepadState? = slots[deviceId]?.snapshot()

    @Synchronized
    fun activeDeviceId(): Int? = activeDeviceId

    /**
     * Switches the active device filter. If another device was previously active, emits clean
     * release events for that old device BEFORE activating [newDeviceId].
     */
    @Synchronized
    fun setActiveDevice(newDeviceId: Int?, nowMs: Long = 0L): List<NormalizedInputEvent> {
        val prev = activeDeviceId
        if (prev == newDeviceId) return emptyList()
        val releaseEvents = if (prev != null) {
            resetDeviceLocked(prev, "切换活动手柄，释放旧设备状态", nowMs)
        } else emptyList()
        activeDeviceId = newDeviceId
        return releaseEvents
    }

    @Synchronized
    fun onDeviceRemoved(deviceId: Int, reason: String = "设备已断开", nowMs: Long = 0L): List<NormalizedInputEvent> {
        val events = resetDeviceLocked(deviceId, reason, nowMs)
        slots.remove(deviceId)
        if (activeDeviceId == deviceId) {
            activeDeviceId = null
        }
        return events
    }

    @Synchronized
    fun resetDevice(deviceId: Int, reason: String = "重置设备状态", nowMs: Long = 0L): List<NormalizedInputEvent> =
        resetDeviceLocked(deviceId, reason, nowMs)

    @Synchronized
    fun resetAll(reason: String = "全部状态重置", nowMs: Long = 0L): List<NormalizedInputEvent> {
        val all = mutableListOf<NormalizedInputEvent>()
        for (id in slots.keys.toList()) {
            all.addAll(resetDeviceLocked(id, reason, nowMs))
        }
        return all
    }

    @Synchronized
    fun process(raw: RawInputEvent): NormalizationOutcome {
        return when (raw) {
            is RawInputEvent.RawDeviceDisconnected -> {
                val events = onDeviceRemoved(raw.deviceId, raw.reason, raw.eventTimeMs)
                NormalizationOutcome(
                    deviceId = raw.deviceId,
                    deviceKey = raw.deviceSignature,
                    disposition = InputDisposition.ACCEPTED,
                    reason = raw.reason,
                    events = events,
                    state = NormalizedGamepadState(deviceKey = raw.deviceSignature, deviceId = raw.deviceId, timestampMs = raw.eventTimeMs),
                )
            }
            is RawInputEvent.RawKeyEvent -> processKey(raw)
            is RawInputEvent.RawMotionEvent -> processMotion(raw)
        }
    }

    private fun processKey(raw: RawInputEvent.RawKeyEvent): NormalizationOutcome {
        val slot = slots[raw.deviceId] ?: return NormalizationOutcome(
            deviceId = raw.deviceId,
            deviceKey = raw.deviceSignature,
            disposition = InputDisposition.IGNORED_DEVICE_EXCLUDED,
            reason = "未注册设备 id=${raw.deviceId}",
            events = emptyList(),
            state = NormalizedGamepadState(deviceKey = raw.deviceSignature, deviceId = raw.deviceId, timestampMs = raw.eventTimeMs),
        )

        // Dynamic event clue: if a keyboard-reporting device emits standard gamepad keycodes, re-classify as suspected!
        if (!slot.observedGamepadKey && DeviceClassifier.isStandardGamepadKeyCode(raw.keyCode)) {
            slot.observedGamepadKey = true
            slot.classification = DeviceClassifier.classify(slot.capabilities, observedGamepadKeyEvent = true)
        }

        val currentActive = activeDeviceId
        if (currentActive != null && currentActive != raw.deviceId) {
            return NormalizationOutcome(
                deviceId = raw.deviceId,
                deviceKey = slot.capabilities.deviceSignature,
                disposition = InputDisposition.IGNORED_DEVICE_NOT_ACTIVE,
                reason = "当前活动设备为 id=$currentActive，已隔离 id=${raw.deviceId}",
                events = emptyList(),
                state = slot.snapshot(),
            )
        }

        if (raw.action != KeyEvent.ACTION_DOWN && raw.action != KeyEvent.ACTION_UP) {
            return NormalizationOutcome(
                deviceId = raw.deviceId,
                deviceKey = slot.capabilities.deviceSignature,
                disposition = InputDisposition.IGNORED_DUPLICATE_EVENT,
                reason = "非按下/释放动作 action=${raw.action}",
                events = emptyList(),
                state = slot.snapshot(),
            )
        }

        val lookup = ButtonNormalizer.lookup(
            rawKeyCode = raw.keyCode,
            rawScanCode = raw.scanCode,
            classification = slot.classification,
            controllerProfile = slot.controllerProfile,
            deviceProfile = slot.deviceProfile,
        )

        when (lookup) {
            is ButtonLookupResult.Ignored -> return NormalizationOutcome(
                deviceId = raw.deviceId,
                deviceKey = slot.capabilities.deviceSignature,
                disposition = lookup.disposition,
                reason = lookup.reason,
                events = emptyList(),
                state = slot.snapshot(),
            )
            is ButtonLookupResult.UnknownKey -> return NormalizationOutcome(
                deviceId = raw.deviceId,
                deviceKey = slot.capabilities.deviceSignature,
                disposition = InputDisposition.IGNORED_UNKNOWN_KEY,
                reason = lookup.reason,
                events = emptyList(),
                state = slot.snapshot(),
                unknownKeyCode = lookup.rawKeyCode,
                unknownScanCode = lookup.rawScanCode,
            )
            is ButtonLookupResult.Mapped -> {
                val button = lookup.button
                val isDown = raw.action == KeyEvent.ACTION_DOWN && !raw.isCanceled
                if (isDown && raw.repeatCount > 0) {
                    return NormalizationOutcome(
                        deviceId = raw.deviceId,
                        deviceKey = slot.capabilities.deviceSignature,
                        disposition = InputDisposition.IGNORED_REPEAT,
                        reason = "忽略重复长按 repeatCount=${raw.repeatCount}",
                        events = emptyList(),
                        state = slot.snapshot(),
                    )
                }

                slot.lastEventTimeMs = raw.eventTimeMs
                val emitted = mutableListOf<NormalizedInputEvent>()
                val deviceKey = slot.capabilities.deviceSignature

                when (button) {
                    StandardButton.DPAD_UP,
                    StandardButton.DPAD_DOWN,
                    StandardButton.DPAD_LEFT,
                    StandardButton.DPAD_RIGHT -> {
                        val transitions = slot.dpad.updateKey(button, isDown)
                        if (transitions.isEmpty()) {
                            return NormalizationOutcome(
                                deviceId = raw.deviceId,
                                deviceKey = deviceKey,
                                disposition = InputDisposition.IGNORED_DUPLICATE_EVENT,
                                reason = "方向键状态未变化（HAT/KeyEvent 去重仲裁）",
                                events = emptyList(),
                                state = slot.snapshot(),
                            )
                        }
                        for (t in transitions) {
                            emitted.add(
                                NormalizedInputEvent.ButtonEvent(
                                    deviceKey = deviceKey,
                                    deviceId = raw.deviceId,
                                    button = t.button,
                                    value = if (t.down) 1f else 0f,
                                    phase = if (t.down) ButtonPhase.DOWN else ButtonPhase.UP,
                                    eventTimeMs = raw.eventTimeMs,
                                    source = raw.source,
                                    rawKeyCode = raw.keyCode,
                                    rawScanCode = raw.scanCode,
                                    fromHat = false,
                                ),
                            )
                        }
                    }

                    StandardButton.L2, StandardButton.R2 -> {
                        val isLeft = button == StandardButton.L2
                        val proc = if (isLeft) slot.leftTrigger else slot.rightTrigger
                        val update = proc.updateDigital(isDown)
                        if (isDown) slot.heldButtons.add(button) else slot.heldButtons.remove(button)
                        if (update == null) {
                            return NormalizationOutcome(
                                deviceId = raw.deviceId,
                                deviceKey = deviceKey,
                                disposition = InputDisposition.IGNORED_DUPLICATE_EVENT,
                                reason = "扳机数字键与模拟轴去重，状态无变化",
                                events = emptyList(),
                                state = slot.snapshot(),
                            )
                        }
                        emitted.add(
                            NormalizedInputEvent.TriggerEvent(
                                deviceKey = deviceKey,
                                deviceId = raw.deviceId,
                                isLeft = isLeft,
                                value = update.value,
                                active = update.active,
                                activeChanged = update.activeChanged,
                                eventTimeMs = raw.eventTimeMs,
                                source = raw.source,
                                isDigital = true,
                            ),
                        )
                        if (update.activeChanged) {
                            if (isLeft) slot.emittedL2ButtonDown = update.active else slot.emittedR2ButtonDown = update.active
                            emitted.add(
                                NormalizedInputEvent.ButtonEvent(
                                    deviceKey = deviceKey,
                                    deviceId = raw.deviceId,
                                    button = button,
                                    value = if (update.active) 1f else 0f,
                                    phase = if (update.active) ButtonPhase.DOWN else ButtonPhase.UP,
                                    eventTimeMs = raw.eventTimeMs,
                                    source = raw.source,
                                    rawKeyCode = raw.keyCode,
                                    rawScanCode = raw.scanCode,
                                ),
                            )
                        }
                    }

                    else -> {
                        if (isDown) {
                            slot.activeRawKeysToButton[raw.keyCode] = button
                            if (!slot.heldButtons.add(button)) {
                                // Already held (duplicate source reporting on same device) -> deduplicate
                                return NormalizationOutcome(
                                    deviceId = raw.deviceId,
                                    deviceKey = deviceKey,
                                    disposition = InputDisposition.IGNORED_DUPLICATE_EVENT,
                                    reason = "按钮 ${button.name} 已处于按下状态（多来源去重）",
                                    events = emptyList(),
                                    state = slot.snapshot(),
                                )
                            }
                        } else {
                            slot.activeRawKeysToButton.remove(raw.keyCode)
                            if (!slot.heldButtons.remove(button)) {
                                return NormalizationOutcome(
                                    deviceId = raw.deviceId,
                                    deviceKey = deviceKey,
                                    disposition = InputDisposition.IGNORED_DUPLICATE_EVENT,
                                    reason = "按钮 ${button.name} 未处于按下状态，忽略多余释放",
                                    events = emptyList(),
                                    state = slot.snapshot(),
                                )
                            }
                        }
                        emitted.add(
                            NormalizedInputEvent.ButtonEvent(
                                deviceKey = deviceKey,
                                deviceId = raw.deviceId,
                                button = button,
                                value = if (isDown) 1f else 0f,
                                phase = if (isDown) ButtonPhase.DOWN else ButtonPhase.UP,
                                eventTimeMs = raw.eventTimeMs,
                                source = raw.source,
                                rawKeyCode = raw.keyCode,
                                rawScanCode = raw.scanCode,
                            ),
                        )
                    }
                }

                return NormalizationOutcome(
                    deviceId = raw.deviceId,
                    deviceKey = deviceKey,
                    disposition = InputDisposition.ACCEPTED,
                    reason = if (lookup.fromLearnedProfile) "已按学习配置标准化为 ${button.name}" else "已标准化为 ${button.name}",
                    events = emitted,
                    state = slot.snapshot(),
                )
            }
        }
    }

    private fun processMotion(raw: RawInputEvent.RawMotionEvent): NormalizationOutcome {
        val slot = slots[raw.deviceId] ?: return NormalizationOutcome(
            deviceId = raw.deviceId,
            deviceKey = raw.deviceSignature,
            disposition = InputDisposition.IGNORED_DEVICE_EXCLUDED,
            reason = "未注册设备 id=${raw.deviceId}",
            events = emptyList(),
            state = NormalizedGamepadState(deviceKey = raw.deviceSignature, deviceId = raw.deviceId, timestampMs = raw.eventTimeMs),
        )

        val currentActive = activeDeviceId
        if (currentActive != null && currentActive != raw.deviceId) {
            return NormalizationOutcome(
                deviceId = raw.deviceId,
                deviceKey = slot.capabilities.deviceSignature,
                disposition = InputDisposition.IGNORED_DEVICE_NOT_ACTIVE,
                reason = "当前活动设备为 id=$currentActive，已隔离 id=${raw.deviceId}",
                events = emptyList(),
                state = slot.snapshot(),
            )
        }

        if (!DeviceClassifier.isAuthorizedForMapping(slot.classification, slot.deviceProfile)) {
            return NormalizationOutcome(
                deviceId = raw.deviceId,
                deviceKey = slot.capabilities.deviceSignature,
                disposition = InputDisposition.IGNORED_DEVICE_UNCONFIRMED,
                reason = "设备未确认为手柄（${slot.classification.deviceClass.title}）",
                events = emptyList(),
                state = slot.snapshot(),
            )
        }

        val axes = slot.resolvedAxes
        if (!axes.hasAnyAxis() || raw.samples.isEmpty()) {
            return NormalizationOutcome(
                deviceId = raw.deviceId,
                deviceKey = slot.capabilities.deviceSignature,
                disposition = InputDisposition.IGNORED_NO_VALID_AXES,
                reason = "该设备无有效映射轴或样本为空",
                events = emptyList(),
                state = slot.snapshot(),
            )
        }

        val deviceKey = slot.capabilities.deviceSignature
        val emitted = mutableListOf<NormalizedInputEvent>()
        var processedSamples = 0

        for (sample in raw.samples) {
            // Avoid replaying an identical historical sample already consumed at the same timestamp
            if (sample.eventTimeMs > 0L && sample.eventTimeMs == slot.lastMotionTimeMs && sample == slot.lastSampleFrame) {
                continue
            }
            if (sample.eventTimeMs > 0L && sample.eventTimeMs < slot.lastMotionTimeMs) {
                // Out-of-order stale historical sample -> skip without polluting current state
                continue
            }
            if (sample.eventTimeMs > 0L) {
                slot.lastMotionTimeMs = sample.eventTimeMs
            }
            slot.lastSampleFrame = sample
            slot.lastEventTimeMs = sample.eventTimeMs.takeIf { it > 0L } ?: raw.eventTimeMs
            processedSamples++

            // 1. Left stick (record uncalibrated value for center calibrator, then apply center offset + inversion)
            val lxRawSample = axes.leftX?.let { ax -> sample.getOrNull(ax.axis)?.let { rawV ->
                slot.uncalibratedLeftX = AxisNormalizerEngine.normalizeBidirectional(rawV, ax.min, ax.max, 0f, invert = false, centerOffset = 0f)
                AxisNormalizerEngine.normalizeStick(rawV, ax)
            } }
            val lyRawSample = axes.leftY?.let { ax -> sample.getOrNull(ax.axis)?.let { rawV ->
                slot.uncalibratedLeftY = AxisNormalizerEngine.normalizeBidirectional(rawV, ax.min, ax.max, 0f, invert = false, centerOffset = 0f)
                AxisNormalizerEngine.normalizeStick(rawV, ax)
            } }
            if (lxRawSample != null || lyRawSample != null) {
                if (lxRawSample != null) slot.rawLeftX = lxRawSample
                if (lyRawSample != null) slot.rawLeftY = lyRawSample
                val quiet = slot.rawLeftX * slot.rawLeftX + slot.rawLeftY * slot.rawLeftY <= axes.leftFlat * axes.leftFlat
                val x = if (quiet) 0f else slot.rawLeftX
                val y = if (quiet) 0f else slot.rawLeftY
                val processed = slot.leftDeadzone.process(x, y)
                slot.leftX = processed.x
                slot.leftY = processed.y
                emitted.add(
                    NormalizedInputEvent.StickEvent(
                        deviceKey = deviceKey,
                        deviceId = raw.deviceId,
                        isLeft = true,
                        x = slot.leftX,
                        y = slot.leftY,
                        rawX = x,
                        rawY = y,
                        eventTimeMs = slot.lastEventTimeMs,
                        source = raw.source,
                    ),
                )
            }

            // 2. Right stick
            val rxRawSample = axes.rightX?.let { ax -> sample.getOrNull(ax.axis)?.let { rawV ->
                slot.uncalibratedRightX = AxisNormalizerEngine.normalizeBidirectional(rawV, ax.min, ax.max, 0f, invert = false, centerOffset = 0f)
                AxisNormalizerEngine.normalizeStick(rawV, ax)
            } }
            val ryRawSample = axes.rightY?.let { ax -> sample.getOrNull(ax.axis)?.let { rawV ->
                slot.uncalibratedRightY = AxisNormalizerEngine.normalizeBidirectional(rawV, ax.min, ax.max, 0f, invert = false, centerOffset = 0f)
                AxisNormalizerEngine.normalizeStick(rawV, ax)
            } }
            if (rxRawSample != null || ryRawSample != null) {
                if (rxRawSample != null) slot.rawRightX = rxRawSample
                if (ryRawSample != null) slot.rawRightY = ryRawSample
                val quiet = slot.rawRightX * slot.rawRightX + slot.rawRightY * slot.rawRightY <= axes.rightFlat * axes.rightFlat
                val x = if (quiet) 0f else slot.rawRightX
                val y = if (quiet) 0f else slot.rawRightY
                val processed = slot.rightDeadzone.process(x, y)
                slot.rightX = processed.x
                slot.rightY = processed.y
                emitted.add(
                    NormalizedInputEvent.StickEvent(
                        deviceKey = deviceKey,
                        deviceId = raw.deviceId,
                        isLeft = false,
                        x = slot.rightX,
                        y = slot.rightY,
                        rawX = x,
                        rawY = y,
                        eventTimeMs = slot.lastEventTimeMs,
                        source = raw.source,
                    ),
                )
            }

            // 3. Left & Right triggers (candidate deduplication + hysteresis + paired digital button release)
            if (axes.leftTriggerCandidates.isNotEmpty()) {
                val values = axes.leftTriggerCandidates.mapNotNull { ax ->
                    sample.getOrNull(ax.axis)?.let { ax.axis to AxisNormalizerEngine.normalizeUnidirectional(it, ax) }
                }
                val res = slot.leftTrigger.updateAnalog(values)
                if (res != null) {
                    emitted.add(
                        NormalizedInputEvent.TriggerEvent(
                            deviceKey = deviceKey,
                            deviceId = raw.deviceId,
                            isLeft = true,
                            value = res.value,
                            active = res.active,
                            activeChanged = res.activeChanged,
                            eventTimeMs = slot.lastEventTimeMs,
                            source = raw.source,
                            isDigital = false,
                        ),
                    )
                    if (res.activeChanged && !res.active && slot.emittedL2ButtonDown) {
                        slot.emittedL2ButtonDown = false
                        emitted.add(
                            NormalizedInputEvent.ButtonEvent(
                                deviceKey = deviceKey,
                                deviceId = raw.deviceId,
                                button = StandardButton.L2,
                                value = 0f,
                                phase = ButtonPhase.UP,
                                eventTimeMs = slot.lastEventTimeMs,
                                source = raw.source,
                            ),
                        )
                    }
                }
            }

            if (axes.rightTriggerCandidates.isNotEmpty()) {
                val values = axes.rightTriggerCandidates.mapNotNull { ax ->
                    sample.getOrNull(ax.axis)?.let { ax.axis to AxisNormalizerEngine.normalizeUnidirectional(it, ax) }
                }
                val res = slot.rightTrigger.updateAnalog(values)
                if (res != null) {
                    emitted.add(
                        NormalizedInputEvent.TriggerEvent(
                            deviceKey = deviceKey,
                            deviceId = raw.deviceId,
                            isLeft = false,
                            value = res.value,
                            active = res.active,
                            activeChanged = res.activeChanged,
                            eventTimeMs = slot.lastEventTimeMs,
                            source = raw.source,
                            isDigital = false,
                        ),
                    )
                    if (res.activeChanged && !res.active && slot.emittedR2ButtonDown) {
                        slot.emittedR2ButtonDown = false
                        emitted.add(
                            NormalizedInputEvent.ButtonEvent(
                                deviceKey = deviceKey,
                                deviceId = raw.deviceId,
                                button = StandardButton.R2,
                                value = 0f,
                                phase = ButtonPhase.UP,
                                eventTimeMs = slot.lastEventTimeMs,
                                source = raw.source,
                            ),
                        )
                    }
                }
            }

            // 4. HAT D-pad (arbitrated with DPAD KeyEvents!)
            val hxRaw = axes.hatX?.let { ax -> sample.getOrNull(ax.axis)?.let { AxisNormalizerEngine.normalizeBidirectional(it, ax) } }
            val hyRaw = axes.hatY?.let { ax -> sample.getOrNull(ax.axis)?.let { AxisNormalizerEngine.normalizeBidirectional(it, ax) } }
            if (hxRaw != null || hyRaw != null) {
                val nextHatX = if (hxRaw != null) HatNormalizer.quantize(hxRaw) else slot.dpad.hatX
                val nextHatY = if (hyRaw != null) HatNormalizer.quantize(hyRaw) else slot.dpad.hatY
                val hatChanged = nextHatX != slot.dpad.hatX || nextHatY != slot.dpad.hatY
                val transitions = slot.dpad.updateHat(nextHatX, nextHatY)
                if (hatChanged) {
                    emitted.add(
                        NormalizedInputEvent.HatEvent(
                            deviceKey = deviceKey,
                            deviceId = raw.deviceId,
                            x = nextHatX,
                            y = nextHatY,
                            eventTimeMs = slot.lastEventTimeMs,
                            source = raw.source,
                        ),
                    )
                }
                for (t in transitions) {
                    emitted.add(
                        NormalizedInputEvent.ButtonEvent(
                            deviceKey = deviceKey,
                            deviceId = raw.deviceId,
                            button = t.button,
                            value = if (t.down) 1f else 0f,
                            phase = if (t.down) ButtonPhase.DOWN else ButtonPhase.UP,
                            eventTimeMs = slot.lastEventTimeMs,
                            source = raw.source,
                            fromHat = true,
                        ),
                    )
                }
            }
        }

        return NormalizationOutcome(
            deviceId = raw.deviceId,
            deviceKey = deviceKey,
            processedSamples = processedSamples,
            disposition = if (processedSamples > 0) InputDisposition.ACCEPTED else InputDisposition.IGNORED_DUPLICATE_EVENT,
            reason = if (processedSamples > 0) "已标准化 $processedSamples 帧轴样本（历史=${raw.historySize}）" else "重复历史样本已跳过",
            events = emitted,
            state = slot.snapshot(),
        )
    }

    private fun resetDeviceLocked(deviceId: Int, reason: String, nowMs: Long): List<NormalizedInputEvent> {
        val slot = slots[deviceId] ?: return emptyList()
        val deviceKey = slot.capabilities.deviceSignature
        val events = mutableListOf<NormalizedInputEvent>()

        // 1. Release all held standard buttons
        for (btn in slot.heldButtons.toList()) {
            if (btn == StandardButton.L2 || btn == StandardButton.R2) continue
            events.add(
                NormalizedInputEvent.ButtonEvent(
                    deviceKey = deviceKey,
                    deviceId = deviceId,
                    button = btn,
                    value = 0f,
                    phase = ButtonPhase.UP,
                    eventTimeMs = nowMs,
                    source = 0,
                ),
            )
        }
        slot.heldButtons.clear()
        slot.activeRawKeysToButton.clear()

        // 2. Release all D-pad / HAT directions
        val hadHat = slot.dpad.hatX != 0 || slot.dpad.hatY != 0
        for (t in slot.dpad.reset()) {
            events.add(
                NormalizedInputEvent.ButtonEvent(
                    deviceKey = deviceKey,
                    deviceId = deviceId,
                    button = t.button,
                    value = 0f,
                    phase = ButtonPhase.UP,
                    eventTimeMs = nowMs,
                    source = 0,
                    fromHat = false,
                ),
            )
        }
        if (hadHat) {
            events.add(NormalizedInputEvent.HatEvent(deviceKey, deviceId, 0, 0, nowMs, 0))
        }

        // 3. Release triggers
        val leftReset = slot.leftTrigger.reset()
        if (leftReset != null || slot.emittedL2ButtonDown) {
            slot.emittedL2ButtonDown = false
            events.add(NormalizedInputEvent.TriggerEvent(deviceKey, deviceId, true, 0f, false, true, nowMs, 0))
            events.add(NormalizedInputEvent.ButtonEvent(deviceKey, deviceId, StandardButton.L2, 0f, ButtonPhase.UP, nowMs, 0))
        }
        val rightReset = slot.rightTrigger.reset()
        if (rightReset != null || slot.emittedR2ButtonDown) {
            slot.emittedR2ButtonDown = false
            events.add(NormalizedInputEvent.TriggerEvent(deviceKey, deviceId, false, 0f, false, true, nowMs, 0))
            events.add(NormalizedInputEvent.ButtonEvent(deviceKey, deviceId, StandardButton.R2, 0f, ButtonPhase.UP, nowMs, 0))
        }

        // 4. Center sticks
        if (slot.leftX != 0f || slot.leftY != 0f || slot.rawLeftX != 0f || slot.rawLeftY != 0f) {
            slot.rawLeftX = 0f
            slot.rawLeftY = 0f
            slot.leftX = 0f
            slot.leftY = 0f
            events.add(NormalizedInputEvent.StickEvent(deviceKey, deviceId, true, 0f, 0f, 0f, 0f, nowMs, 0))
        }
        if (slot.rightX != 0f || slot.rightY != 0f || slot.rawRightX != 0f || slot.rawRightY != 0f) {
            slot.rawRightX = 0f
            slot.rawRightY = 0f
            slot.rightX = 0f
            slot.rightY = 0f
            events.add(NormalizedInputEvent.StickEvent(deviceKey, deviceId, false, 0f, 0f, 0f, 0f, nowMs, 0))
        }
        slot.leftDeadzone.reset()
        slot.rightDeadzone.reset()
        slot.lastMotionTimeMs = Long.MIN_VALUE
        slot.lastSampleFrame = null

        events.add(NormalizedInputEvent.StateResetEvent(deviceKey, deviceId, reason, nowMs))
        return events
    }
}
