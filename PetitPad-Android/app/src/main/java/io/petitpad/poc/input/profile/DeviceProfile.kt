package io.petitpad.poc.input.profile

import io.petitpad.poc.input.model.StandardButton
import org.json.JSONObject

enum class DeviceProfileSource(val label: String) {
    AUTO_MATCHED("自动匹配推荐"),
    USER_CALIBRATED("用户专属校准"),
}

data class ButtonBinding(
    val keyCode: Int? = null,
    val scanCode: Int? = null,
) {
    val isConfigured: Boolean get() = (keyCode != null && keyCode > 0) || (scanCode != null && scanCode > 0)

    fun matches(rawKeyCode: Int, rawScanCode: Int): Boolean {
        if (!isConfigured) return false
        val keyOk = keyCode == null || keyCode <= 0 || keyCode == rawKeyCode
        val scanOk = scanCode == null || scanCode <= 0 || scanCode == rawScanCode
        return keyOk && scanOk
    }
}

data class AxisBinding(
    val axis: Int,
    val invert: Boolean = false,
    val minOverride: Float? = null,
    val maxOverride: Float? = null,
    val flatOverride: Float? = null,
    /**
     * Calibrated resting center offset in normalized [-1, 1] space (clamped to [-0.35, 0.35]).
     * Remaps resting offset to exact 0.0 while preserving full [-1.0, +1.0] reach on both sides.
     */
    val centerOffset: Float = 0f,
) {
    init {
        require(centerOffset.isFinite() && centerOffset in -0.35f..0.35f) {
            "centerOffset must be finite and within -0.35..0.35"
        }
    }
}

data class AxisMappingConfig(
    val leftX: AxisBinding? = null,
    val leftY: AxisBinding? = null,
    val rightX: AxisBinding? = null,
    val rightY: AxisBinding? = null,
    val leftTrigger: AxisBinding? = null,
    val rightTrigger: AxisBinding? = null,
    val hatX: AxisBinding? = null,
    val hatY: AxisBinding? = null,
)

data class StickCalibrationConfig(
    val leftDeadzone: Float = 0.12f,
    val rightDeadzone: Float = 0.15f,
    val leftCurve: Float = 1.0f,
    val rightCurve: Float = 1.0f,
    val leftSensitivity: Float = 1.0f,
    val rightSensitivity: Float = 1.0f,
    val enableDriftGuard: Boolean = false,
    val driftGuardThreshold: Float = 0.03f,
    val leftCenterX: Float = 0f,
    val leftCenterY: Float = 0f,
    val rightCenterX: Float = 0f,
    val rightCenterY: Float = 0f,
) {
    init {
        require(leftDeadzone in 0f..0.85f) { "leftDeadzone out of bounds" }
        require(rightDeadzone in 0f..0.85f) { "rightDeadzone out of bounds" }
        require(leftCurve in 0.5f..3.0f) { "leftCurve out of bounds" }
        require(rightCurve in 0.5f..3.0f) { "rightCurve out of bounds" }
        require(leftSensitivity in 0.1f..3.0f) { "leftSensitivity out of bounds" }
        require(rightSensitivity in 0.1f..3.0f) { "rightSensitivity out of bounds" }
        require(driftGuardThreshold in 0f..0.12f) { "driftGuardThreshold out of bounds" }
        require(leftCenterX in -0.35f..0.35f && leftCenterY in -0.35f..0.35f) { "leftCenter out of bounds" }
        require(rightCenterX in -0.35f..0.35f && rightCenterY in -0.35f..0.35f) { "rightCenter out of bounds" }
    }
}

data class TriggerCalibrationConfig(
    val leftActivation: Float = 0.35f,
    val leftRelease: Float = 0.18f,
    val rightActivation: Float = 0.35f,
    val rightRelease: Float = 0.18f,
    /**
     * Calibrated resting and full-pull travel range in normalized [0, 1] space.
     * Supports worn triggers and hair-trigger hardware locks (e.g., 0.05..0.55 remaps cleanly to 0..1).
     */
    val leftMinTravel: Float = 0f,
    val leftMaxTravel: Float = 1f,
    val rightMinTravel: Float = 0f,
    val rightMaxTravel: Float = 1f,
) {
    init {
        require(leftRelease >= 0f && leftActivation <= 1f && leftRelease < leftActivation) {
            "Invalid left trigger hysteresis"
        }
        require(rightRelease >= 0f && rightActivation <= 1f && rightRelease < rightActivation) {
            "Invalid right trigger hysteresis"
        }
        require(leftMinTravel in 0f..0.6f && leftMaxTravel in 0.2f..1f && leftMaxTravel - leftMinTravel >= 0.15f) {
            "Invalid left trigger travel range"
        }
        require(rightMinTravel in 0f..0.6f && rightMaxTravel in 0.2f..1f && rightMaxTravel - rightMinTravel >= 0.15f) {
            "Invalid right trigger travel range"
        }
    }
}

/**
 * Versioned per-device compatibility, auto-matching & calibration profile.
 * Keyed by stable [deviceSignature] (never by volatile Android deviceId).
 * Unknown JSON fields are safely ignored on decode; corrupted payloads fall back cleanly.
 */
data class DeviceProfile(
    val profileVersion: Int = CURRENT_VERSION,
    val deviceSignature: String,
    val displayName: String = "Controller",
    val confirmedAsGamepad: Boolean = false,
    val enableLearnedButtons: Boolean = false,
    val swapNintendoFace: Boolean? = null,
    val buttons: Map<StandardButton, ButtonBinding> = emptyMap(),
    val axes: AxisMappingConfig = AxisMappingConfig(),
    val deadzone: StickCalibrationConfig = StickCalibrationConfig(),
    val trigger: TriggerCalibrationConfig = TriggerCalibrationConfig(),
    val source: DeviceProfileSource = DeviceProfileSource.USER_CALIBRATED,
    val matchedModel: String = "",
    val matchSummary: String = "",
    val updatedAtMs: Long = 0L,
) {
    companion object {
        const val CURRENT_VERSION = 2
    }
}

object DeviceProfileCodec {
    private const val MAX_PROFILE_BYTES = 128_000

    fun encode(profile: DeviceProfile): String = JSONObject().apply {
        put("profileVersion", profile.profileVersion)
        put("deviceSignature", profile.deviceSignature)
        put("displayName", profile.displayName)
        put("confirmedAsGamepad", profile.confirmedAsGamepad)
        put("enableLearnedButtons", profile.enableLearnedButtons)
        profile.swapNintendoFace?.let { put("swapNintendoFace", it) }
        put("source", profile.source.name)
        if (profile.matchedModel.isNotEmpty()) put("matchedModel", profile.matchedModel)
        if (profile.matchSummary.isNotEmpty()) put("matchSummary", profile.matchSummary)
        if (profile.updatedAtMs > 0L) put("updatedAtMs", profile.updatedAtMs)

        put(
            "buttons",
            JSONObject().apply {
                for ((btn, binding) in profile.buttons) {
                    if (btn == StandardButton.UNKNOWN || !binding.isConfigured) continue
                    put(
                        btn.name,
                        JSONObject().apply {
                            binding.keyCode?.let { put("keyCode", it) }
                            binding.scanCode?.let { put("scanCode", it) }
                        },
                    )
                }
            },
        )

        put(
            "axes",
            JSONObject().apply {
                profile.axes.leftX?.let { put("leftX", encodeAxis(it)) }
                profile.axes.leftY?.let { put("leftY", encodeAxis(it)) }
                profile.axes.rightX?.let { put("rightX", encodeAxis(it)) }
                profile.axes.rightY?.let { put("rightY", encodeAxis(it)) }
                profile.axes.leftTrigger?.let { put("leftTrigger", encodeAxis(it)) }
                profile.axes.rightTrigger?.let { put("rightTrigger", encodeAxis(it)) }
                profile.axes.hatX?.let { put("hatX", encodeAxis(it)) }
                profile.axes.hatY?.let { put("hatY", encodeAxis(it)) }
            },
        )

        put(
            "deadzone",
            JSONObject().apply {
                put("left", profile.deadzone.leftDeadzone.toDouble())
                put("right", profile.deadzone.rightDeadzone.toDouble())
                put("leftCurve", profile.deadzone.leftCurve.toDouble())
                put("rightCurve", profile.deadzone.rightCurve.toDouble())
                put("leftSensitivity", profile.deadzone.leftSensitivity.toDouble())
                put("rightSensitivity", profile.deadzone.rightSensitivity.toDouble())
                put("enableDriftGuard", profile.deadzone.enableDriftGuard)
                put("driftGuardThreshold", profile.deadzone.driftGuardThreshold.toDouble())
                put("leftCenterX", profile.deadzone.leftCenterX.toDouble())
                put("leftCenterY", profile.deadzone.leftCenterY.toDouble())
                put("rightCenterX", profile.deadzone.rightCenterX.toDouble())
                put("rightCenterY", profile.deadzone.rightCenterY.toDouble())
            },
        )

        put(
            "trigger",
            JSONObject().apply {
                put("leftActivation", profile.trigger.leftActivation.toDouble())
                put("leftRelease", profile.trigger.leftRelease.toDouble())
                put("rightActivation", profile.trigger.rightActivation.toDouble())
                put("rightRelease", profile.trigger.rightRelease.toDouble())
                put("leftMinTravel", profile.trigger.leftMinTravel.toDouble())
                put("leftMaxTravel", profile.trigger.leftMaxTravel.toDouble())
                put("rightMinTravel", profile.trigger.rightMinTravel.toDouble())
                put("rightMaxTravel", profile.trigger.rightMaxTravel.toDouble())
            },
        )
    }.toString(2)

    /**
     * Decodes a [DeviceProfile] JSON string (compatible with v1 and v2 schemas).
     * - Tolerates unknown top-level and nested keys safely.
     * - Clamps out-of-range numeric tuning parameters safely.
     * - Returns `null` if JSON is malformed or missing required `deviceSignature`.
     */
    fun decodeOrNull(raw: String): DeviceProfile? = runCatching {
        if (raw.toByteArray(Charsets.UTF_8).size > MAX_PROFILE_BYTES) return null
        val obj = JSONObject(raw)
        val version = obj.optInt("profileVersion", 1)
        if (version < 1 || version > 10) return null
        val sig = obj.optString("deviceSignature", "").trim()
        if (sig.isEmpty()) return null
        val displayName = obj.optString("displayName", "Controller").trim().ifEmpty { "Controller" }.take(80)
        val confirmed = obj.optBoolean("confirmedAsGamepad", false)
        val enableLearned = obj.optBoolean("enableLearnedButtons", false)
        val swapNintendo = if (obj.has("swapNintendoFace") && !obj.isNull("swapNintendoFace")) {
            obj.optBoolean("swapNintendoFace")
        } else null
        val source = obj.optString("source", "").takeIf { it.isNotBlank() }?.let {
            runCatching { DeviceProfileSource.valueOf(it) }.getOrNull()
        } ?: DeviceProfileSource.USER_CALIBRATED
        val matchedModel = obj.optString("matchedModel", "").trim().take(80)
        val matchSummary = obj.optString("matchSummary", "").trim().take(180)
        val updatedAtMs = obj.optLong("updatedAtMs", 0L).coerceAtLeast(0L)

        val buttons = linkedMapOf<StandardButton, ButtonBinding>()
        obj.optJSONObject("buttons")?.let { bObj ->
            val keys = bObj.keys()
            while (keys.hasNext()) {
                val keyName = keys.next()
                val btn = parseStandardButton(keyName) ?: continue
                if (btn == StandardButton.UNKNOWN) continue
                val entry = bObj.optJSONObject(keyName) ?: continue
                val kc = if (entry.has("keyCode") && !entry.isNull("keyCode")) entry.optInt("keyCode", -1).takeIf { it > 0 } else null
                val sc = if (entry.has("scanCode") && !entry.isNull("scanCode")) entry.optInt("scanCode", -1).takeIf { it > 0 } else null
                val binding = ButtonBinding(kc, sc)
                if (binding.isConfigured) buttons[btn] = binding
            }
        }

        val axesObj = obj.optJSONObject("axes")
        val axes = AxisMappingConfig(
            leftX = decodeAxis(axesObj?.optJSONObject("leftX")),
            leftY = decodeAxis(axesObj?.optJSONObject("leftY")),
            rightX = decodeAxis(axesObj?.optJSONObject("rightX")),
            rightY = decodeAxis(axesObj?.optJSONObject("rightY")),
            leftTrigger = decodeAxis(axesObj?.optJSONObject("leftTrigger")),
            rightTrigger = decodeAxis(axesObj?.optJSONObject("rightTrigger")),
            hatX = decodeAxis(axesObj?.optJSONObject("hatX")),
            hatY = decodeAxis(axesObj?.optJSONObject("hatY")),
        )

        val dzObj = obj.optJSONObject("deadzone")
        val deadzone = StickCalibrationConfig(
            leftDeadzone = safeFloat(dzObj, "left", 0.12f, 0f, 0.85f),
            rightDeadzone = safeFloat(dzObj, "right", 0.15f, 0f, 0.85f),
            leftCurve = safeFloat(dzObj, "leftCurve", 1.0f, 0.5f, 3.0f),
            rightCurve = safeFloat(dzObj, "rightCurve", 1.0f, 0.5f, 3.0f),
            leftSensitivity = safeFloat(dzObj, "leftSensitivity", 1.0f, 0.1f, 3.0f),
            rightSensitivity = safeFloat(dzObj, "rightSensitivity", 1.0f, 0.1f, 3.0f),
            enableDriftGuard = dzObj?.optBoolean("enableDriftGuard", false) == true,
            driftGuardThreshold = safeFloat(dzObj, "driftGuardThreshold", 0.03f, 0f, 0.12f),
            leftCenterX = safeFloat(dzObj, "leftCenterX", 0f, -0.35f, 0.35f),
            leftCenterY = safeFloat(dzObj, "leftCenterY", 0f, -0.35f, 0.35f),
            rightCenterX = safeFloat(dzObj, "rightCenterX", 0f, -0.35f, 0.35f),
            rightCenterY = safeFloat(dzObj, "rightCenterY", 0f, -0.35f, 0.35f),
        )

        val trObj = obj.optJSONObject("trigger")
        val lAct = safeFloat(trObj, "leftActivation", 0.35f, 0.05f, 1.0f)
        val lRel = safeFloat(trObj, "leftRelease", 0.18f, 0.0f, (lAct - 0.02f).coerceAtLeast(0f))
        val rAct = safeFloat(trObj, "rightActivation", 0.35f, 0.05f, 1.0f)
        val rRel = safeFloat(trObj, "rightRelease", 0.18f, 0.0f, (rAct - 0.02f).coerceAtLeast(0f))
        val lMinT = safeFloat(trObj, "leftMinTravel", 0f, 0f, 0.6f)
        val lMaxT = safeFloat(trObj, "leftMaxTravel", 1f, (lMinT + 0.15f).coerceAtMost(1f), 1f)
        val rMinT = safeFloat(trObj, "rightMinTravel", 0f, 0f, 0.6f)
        val rMaxT = safeFloat(trObj, "rightMaxTravel", 1f, (rMinT + 0.15f).coerceAtMost(1f), 1f)
        val trigger = TriggerCalibrationConfig(
            leftActivation = lAct,
            leftRelease = lRel,
            rightActivation = rAct,
            rightRelease = rRel,
            leftMinTravel = lMinT,
            leftMaxTravel = lMaxT,
            rightMinTravel = rMinT,
            rightMaxTravel = rMaxT,
        )

        DeviceProfile(
            profileVersion = version,
            deviceSignature = sig,
            displayName = displayName,
            confirmedAsGamepad = confirmed,
            enableLearnedButtons = enableLearned,
            swapNintendoFace = swapNintendo,
            buttons = buttons,
            axes = axes,
            deadzone = deadzone,
            trigger = trigger,
            source = source,
            matchedModel = matchedModel,
            matchSummary = matchSummary,
            updatedAtMs = updatedAtMs,
        )
    }.getOrNull()

    private fun parseStandardButton(name: String): StandardButton? {
        val upper = name.trim().uppercase()
        return runCatching { StandardButton.valueOf(upper) }.getOrNull()
    }

    private fun encodeAxis(binding: AxisBinding): JSONObject = JSONObject().apply {
        put("axis", binding.axis)
        put("invert", binding.invert)
        binding.minOverride?.let { put("minOverride", it.toDouble()) }
        binding.maxOverride?.let { put("maxOverride", it.toDouble()) }
        binding.flatOverride?.let { put("flatOverride", it.toDouble()) }
        if (binding.centerOffset != 0f) put("centerOffset", binding.centerOffset.toDouble())
    }

    private fun decodeAxis(obj: JSONObject?): AxisBinding? {
        if (obj == null || !obj.has("axis")) return null
        val axis = obj.optInt("axis", -1)
        if (axis < 0) return null
        val invert = obj.optBoolean("invert", false)
        val minO = optFiniteFloat(obj, "minOverride")
        val maxO = optFiniteFloat(obj, "maxOverride")
        val flatO = optFiniteFloat(obj, "flatOverride")?.coerceAtLeast(0f)
        val centerO = safeFloat(obj, "centerOffset", 0f, -0.35f, 0.35f)
        return AxisBinding(
            axis = axis,
            invert = invert,
            minOverride = minO,
            maxOverride = maxO,
            flatOverride = flatO,
            centerOffset = centerO,
        )
    }

    private fun optFiniteFloat(obj: JSONObject, key: String): Float? {
        if (!obj.has(key) || obj.isNull(key)) return null
        val v = obj.optDouble(key, Double.NaN).toFloat()
        return if (v.isFinite()) v else null
    }

    private fun safeFloat(obj: JSONObject?, key: String, default: Float, min: Float, max: Float): Float {
        if (obj == null || !obj.has(key) || obj.isNull(key)) return default
        val v = obj.optDouble(key, default.toDouble()).toFloat()
        return if (v.isFinite()) v.coerceIn(min, max) else default
    }
}
