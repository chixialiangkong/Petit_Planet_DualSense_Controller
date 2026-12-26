package io.petitpad.poc.input.normalize

import android.view.InputDevice
import android.view.MotionEvent
import io.petitpad.poc.controller.ControllerDeviceRegistry
import io.petitpad.poc.controller.ControllerProfile
import io.petitpad.poc.input.model.AxisRangeInfo
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.InputCodeNames
import io.petitpad.poc.input.profile.AxisBinding
import io.petitpad.poc.input.profile.AxisMappingConfig
import io.petitpad.poc.input.profile.DeviceProfile
import kotlin.math.abs

data class ResolvedAxis(
    val axis: Int,
    val min: Float,
    val max: Float,
    val flat: Float = 0f,
    val invert: Boolean = false,
    val centerOffset: Float = 0f,
) {
    internal val flatFraction = AxisNormalizerEngine.flatFraction(min, max, flat)
    val isValid: Boolean get() = min.isFinite() && max.isFinite() && max > min
}

data class ResolvedAxisMap(
    val leftX: ResolvedAxis? = null,
    val leftY: ResolvedAxis? = null,
    val rightX: ResolvedAxis? = null,
    val rightY: ResolvedAxis? = null,
    val leftTriggerCandidates: List<ResolvedAxis> = emptyList(),
    val rightTriggerCandidates: List<ResolvedAxis> = emptyList(),
    val hatX: ResolvedAxis? = null,
    val hatY: ResolvedAxis? = null,
    val conflicts: List<String> = emptyList(),
) {
    internal val leftFlat = maxOf(leftX?.flatFraction ?: 0f, leftY?.flatFraction ?: 0f)
    internal val rightFlat = maxOf(rightX?.flatFraction ?: 0f, rightY?.flatFraction ?: 0f)

    fun trackedAxes(): IntArray = buildSet {
        leftX?.let { add(it.axis) }
        leftY?.let { add(it.axis) }
        rightX?.let { add(it.axis) }
        rightY?.let { add(it.axis) }
        leftTriggerCandidates.forEach { add(it.axis) }
        rightTriggerCandidates.forEach { add(it.axis) }
        hatX?.let { add(it.axis) }
        hatY?.let { add(it.axis) }
    }.toIntArray()

    fun hasAnyAxis(): Boolean =
        leftX != null || leftY != null || rightX != null || rightY != null ||
            leftTriggerCandidates.isNotEmpty() || rightTriggerCandidates.isNotEmpty() ||
            hatX != null || hatY != null
}

/**
 * Device-level axis discovery, conflict detection, and range-aware normalization:
 * - Never hardcodes a single axis layout for all controllers.
 * - Handles asymmetric min/max ranges separately for negative and positive spans.
 * - Handles bidirectional [-1, 1] and unidirectional [0, 1] (including [-1, 1] triggers).
 * - Safely clamps non-finite and out-of-bounds values.
 * - Only participates when an axis actually exists and has valid range data.
 */
object AxisNormalizerEngine {
    // Read both members of each pair. With unsigned-only HID, match the full left-stick
    // range only when the other pair has significantly lower resolution.
    internal fun preferRxRy(
        x: Pair<Float, Float>?, y: Pair<Float, Float>?,
        rx: Pair<Float, Float>?, ry: Pair<Float, Float>?,
        z: Pair<Float, Float>?, rz: Pair<Float, Float>?,
    ): Boolean? {
        if (rx == null || ry == null || z == null || rz == null) return null
        fun signed(r: Pair<Float, Float>) = r.first < 0f && r.second > 0f
        if (signed(rx) != signed(ry) || signed(z) != signed(rz)) return null
        if (signed(rx) != signed(z)) return signed(rx)
        if (signed(rx) || rx != ry || z != rz || x != y) return null
        val rxSpan = rx.second - rx.first
        val zSpan = z.second - z.first
        return when {
            x == rx && rxSpan >= 4f * zSpan -> true
            x == z && zSpan >= 4f * rxSpan -> false
            else -> null
        }
    }

    // Hardware flat is a radial noise floor, not another response curve. Ignore invalid metadata.
    internal fun flatFraction(min: Float, max: Float, flat: Float): Float {
        val span = if (min < 0f && max > 0f) minOf(-min, max) else (max - min) * 0.5f
        return if (flat > 0f && flat < span) (flat / span).coerceAtMost(0.35f) else 0f
    }

    internal fun normalizeStick(raw: Float, axis: ResolvedAxis): Float =
        normalizeBidirectional(raw, axis.min, axis.max, 0f, axis.invert, axis.centerOffset)


    fun resolveAxes(
        capabilities: DeviceCapabilities,
        controllerProfile: ControllerProfile,
        deviceProfile: DeviceProfile? = null,
    ): ResolvedAxisMap {
        val overrides = deviceProfile?.axes ?: AxisMappingConfig()
        val conflicts = mutableListOf<String>()
        val available = capabilities.availableAxes()

        fun resolveOverride(binding: AxisBinding?, fallbackCenterOffset: Float = 0f): ResolvedAxis? {
            if (binding == null) return null
            val range = capabilities.rangeFor(binding.axis, InputDevice.SOURCE_JOYSTICK)
            val min = binding.minOverride ?: range?.min
            val max = binding.maxOverride ?: range?.max
            val flat = binding.flatOverride ?: range?.flat ?: 0f
            if (min == null || max == null || !min.isFinite() || !max.isFinite() || max <= min) {
                return null
            }
            val effectiveCenter = if (binding.centerOffset != 0f) binding.centerOffset else fallbackCenterOffset
            return ResolvedAxis(
                axis = binding.axis,
                min = min,
                max = max,
                flat = flat.coerceAtLeast(0f),
                invert = binding.invert,
                centerOffset = effectiveCenter.coerceIn(-0.35f, 0.35f),
            )
        }

        fun resolveFromCandidates(
            candidates: List<Int>,
            invert: Boolean,
            excluded: Set<Int> = emptySet(),
            centerOffset: Float = 0f,
        ): ResolvedAxis? {
            for (axis in candidates) {
                if (axis in excluded) continue
                val range = capabilities.rangeFor(axis, InputDevice.SOURCE_JOYSTICK) ?: continue
                if (range.isValid) {
                    return ResolvedAxis(
                        axis = axis,
                        min = range.min,
                        max = range.max,
                        flat = range.flat.coerceAtLeast(0f),
                        invert = invert,
                        centerOffset = centerOffset.coerceIn(-0.35f, 0.35f),
                    )
                }
            }
            return null
        }

        fun resolveAllValidCandidates(candidates: List<Int>, excluded: Set<Int>): List<ResolvedAxis> {
            val out = mutableListOf<ResolvedAxis>()
            val seen = mutableSetOf<Int>()
            for (axis in candidates) {
                if (axis in excluded || !seen.add(axis)) continue
                val range = capabilities.rangeFor(axis, InputDevice.SOURCE_JOYSTICK) ?: continue
                if (range.isValid) {
                    out.add(ResolvedAxis(axis, range.min, range.max, range.flat.coerceAtLeast(0f), invert = false))
                }
            }
            return out
        }

        val dz = deviceProfile?.deadzone
        val leftX = resolveOverride(overrides.leftX, dz?.leftCenterX ?: 0f)
            ?: resolveFromCandidates(listOf(MotionEvent.AXIS_X), invert = false, centerOffset = dz?.leftCenterX ?: 0f)
        val leftY = resolveOverride(overrides.leftY, dz?.leftCenterY ?: 0f)
            ?: resolveFromCandidates(listOf(MotionEvent.AXIS_Y), invert = controllerProfile.invertLeftY, centerOffset = dz?.leftCenterY ?: 0f)

        val claimedByLeft = setOfNotNull(leftX?.axis, leftY?.axis)

        // Check ambiguous Z/RZ vs RX/RY without dedicated LTRIGGER/RTRIGGER or BRAKE/GAS on unknown HID devices
        val hasDedicatedTrigger = MotionEvent.AXIS_LTRIGGER in available ||
            MotionEvent.AXIS_RTRIGGER in available ||
            MotionEvent.AXIS_BRAKE in available ||
            MotionEvent.AXIS_GAS in available
        val hasZRz = MotionEvent.AXIS_Z in available && MotionEvent.AXIS_RZ in available
        val hasRxRy = MotionEvent.AXIS_RX in available && MotionEvent.AXIS_RY in available
        fun limits(id: Int) = capabilities.rangeFor(id, InputDevice.SOURCE_JOYSTICK)?.let { it.min to it.max }
        val preferRx = if (overrides.rightX == null && overrides.rightY == null &&
            overrides.leftTrigger == null && overrides.rightTrigger == null
        ) preferRxRy(
            limits(MotionEvent.AXIS_X), limits(MotionEvent.AXIS_Y),
            limits(MotionEvent.AXIS_RX), limits(MotionEvent.AXIS_RY),
            limits(MotionEvent.AXIS_Z), limits(MotionEvent.AXIS_RZ),
        ) else null
        val reserved = setOfNotNull(overrides.leftTrigger?.axis, overrides.rightTrigger?.axis)
        val isKnownVendor = ControllerDeviceRegistry.isKnownGamepadVendor(capabilities.vendorId)
        if (preferRx == null && !isKnownVendor && !hasDedicatedTrigger && hasZRz && hasRxRy &&
            overrides.rightX == null && overrides.rightY == null &&
            overrides.leftTrigger == null && overrides.rightTrigger == null
        ) {
            conflicts.add(
                "同时检测到 Z/RZ 与 RX/RY 且缺少独立 LTRIGGER/BRAKE 扳机轴，默认将 Z/RZ 作为右摇杆、RX/RY 作为模拟扳机；如实际映射相反请在测试页校准。",
            )
        }

        val rightX = resolveOverride(overrides.rightX, dz?.rightCenterX ?: 0f)
            ?: resolveFromCandidates(
                preferRx?.let { listOf(if (it) MotionEvent.AXIS_RX else MotionEvent.AXIS_Z) } ?: controllerProfile.rightStickXAxes,
                invert = false,
                excluded = claimedByLeft + reserved,
                centerOffset = dz?.rightCenterX ?: 0f,
            )
        val rightY = resolveOverride(overrides.rightY, dz?.rightCenterY ?: 0f)
            ?: resolveFromCandidates(
                preferRx?.let { listOf(if (it) MotionEvent.AXIS_RY else MotionEvent.AXIS_RZ) } ?: controllerProfile.rightStickYAxes,
                invert = controllerProfile.invertRightY,
                excluded = claimedByLeft + reserved + setOfNotNull(rightX?.axis),
                centerOffset = dz?.rightCenterY ?: 0f,
            )

        val claimedBySticks = claimedByLeft + setOfNotNull(rightX?.axis, rightY?.axis)

        val inferTriggers = !hasDedicatedTrigger && hasZRz && hasRxRy && !controllerProfile.layout.swapFaceNintendo
        val leftTriggerList = resolveOverride(overrides.leftTrigger)?.let { listOf(it) }
            ?: if (inferTriggers && preferRx != null) {
                resolveAllValidCandidates(listOf(if (preferRx) MotionEvent.AXIS_Z else MotionEvent.AXIS_RX), claimedBySticks)
            } else if (controllerProfile.digitalTriggersOnly && overrides.leftTrigger == null) {
                // Still check dedicated LTRIGGER/BRAKE if hardware actually reports them
                resolveAllValidCandidates(
                    listOf(MotionEvent.AXIS_LTRIGGER, MotionEvent.AXIS_BRAKE),
                    excluded = claimedBySticks,
                )
            } else {
                resolveAllValidCandidates(
                    (controllerProfile.leftTriggerAxes + listOf(
                        MotionEvent.AXIS_LTRIGGER,
                        MotionEvent.AXIS_BRAKE,
                        MotionEvent.AXIS_THROTTLE,
                    )).distinct(),
                    excluded = claimedBySticks,
                )
            }

        val rightTriggerExcluded = claimedBySticks + leftTriggerList.map { it.axis }.toSet()
        val rightTriggerList = resolveOverride(overrides.rightTrigger)?.let { listOf(it) }
            ?: if (inferTriggers && preferRx != null) {
                resolveAllValidCandidates(listOf(if (preferRx) MotionEvent.AXIS_RZ else MotionEvent.AXIS_RY), rightTriggerExcluded)
            } else if (controllerProfile.digitalTriggersOnly && overrides.rightTrigger == null) {
                resolveAllValidCandidates(
                    listOf(MotionEvent.AXIS_RTRIGGER, MotionEvent.AXIS_GAS),
                    excluded = rightTriggerExcluded,
                )
            } else {
                resolveAllValidCandidates(
                    (controllerProfile.rightTriggerAxes + listOf(
                        MotionEvent.AXIS_RTRIGGER,
                        MotionEvent.AXIS_GAS,
                        MotionEvent.AXIS_RUDDER,
                    )).distinct(),
                    excluded = rightTriggerExcluded,
                )
            }

        if (leftTriggerList.size > 1) {
            conflicts.add(
                "左扳机存在多个候选轴（${leftTriggerList.joinToString("/") { InputCodeNames.axisName(it.axis) }}），已启用单轴优先去重。",
            )
        }
        if (rightTriggerList.size > 1) {
            conflicts.add(
                "右扳机存在多个候选轴（${rightTriggerList.joinToString("/") { InputCodeNames.axisName(it.axis) }}），已启用单轴优先去重。",
            )
        }

        val hatX = resolveOverride(overrides.hatX)
            ?: resolveFromCandidates(listOf(MotionEvent.AXIS_HAT_X), invert = false)
        val hatY = resolveOverride(overrides.hatY)
            ?: resolveFromCandidates(listOf(MotionEvent.AXIS_HAT_Y), invert = false)

        return ResolvedAxisMap(
            leftX = leftX,
            leftY = leftY,
            rightX = rightX,
            rightY = rightY,
            leftTriggerCandidates = leftTriggerList,
            rightTriggerCandidates = rightTriggerList,
            hatX = hatX,
            hatY = hatY,
            conflicts = conflicts,
        )
    }

    /**
     * Normalizes a bidirectional axis value into [-1f, 1f], handling asymmetric min/max spans,
     * optional hardware flat region, axis inversion, non-finite inputs, and out-of-bounds clamping.
     */
    fun normalizeBidirectional(
        raw: Float,
        min: Float,
        max: Float,
        flat: Float = 0f,
        invert: Boolean = false,
        centerOffset: Float = 0f,
    ): Float {
        if (!raw.isFinite() || !centerOffset.isFinite() || !min.isFinite() || !max.isFinite() || max <= min) return 0f
        val safeFlat = if (flat.isFinite() && flat > 0f) flat else 0f
        val center = if (min < 0f && max > 0f) 0f else (min + max) * 0.5f
        val offset = raw - center
        if (abs(offset) <= safeFlat && abs(centerOffset) < 1e-5f) return 0f
        val span = if (offset < 0f) center - min else max - center
        if (span <= 1e-6f) return 0f
        val baseSigned = if (abs(centerOffset) < 1e-5f) {
            val effectiveSpan = (span - safeFlat).coerceAtLeast(1e-6f)
            val magnitude = ((abs(offset) - safeFlat) / effectiveSpan).coerceIn(0f, 1f)
            if (offset < 0f) -magnitude else magnitude
        } else {
            val linear = (offset / span).coerceIn(-1f, 1f)
            val c = centerOffset.coerceIn(-0.35f, 0.35f)
            if (linear >= c) {
                ((linear - c) / (1f - c).coerceAtLeast(1e-4f)).coerceIn(0f, 1f)
            } else {
                ((linear - c) / (1f + c).coerceAtLeast(1e-4f)).coerceIn(-1f, 0f)
            }
        }
        val result = if (invert) -baseSigned else baseSigned
        return if (abs(result) < 1e-6f) 0f else result.coerceIn(-1f, 1f)
    }

    fun normalizeBidirectional(raw: Float, axis: ResolvedAxis): Float =
        normalizeBidirectional(raw, axis.min, axis.max, axis.flat, axis.invert, axis.centerOffset)

    /**
     * Normalizes a unidirectional axis (e.g., trigger) into [0f, 1f].
     * Works seamlessly across [0, 1], [-1, 1], [0, 255], [0, 1023], and asymmetric spans.
     */
    fun normalizeUnidirectional(
        raw: Float,
        min: Float,
        max: Float,
        invert: Boolean = false,
    ): Float {
        if (!raw.isFinite() || !min.isFinite() || !max.isFinite() || max <= min) return 0f
        val norm = ((raw - min) / (max - min)).coerceIn(0f, 1f)
        val result = if (invert) 1f - norm else norm
        return if (abs(result) < 1e-6f) 0f else result.coerceIn(0f, 1f)
    }

    fun normalizeUnidirectional(raw: Float, axis: ResolvedAxis): Float =
        normalizeUnidirectional(raw, axis.min, axis.max, axis.invert)
}
