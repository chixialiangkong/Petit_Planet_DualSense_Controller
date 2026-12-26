package io.petitpad.poc.input.profile

import kotlin.math.abs
import kotlin.math.hypot

enum class SensitivityPreset(
    val title: String,
    val leftSensitivity: Float,
    val rightSensitivity: Float,
    val leftCurve: Float,
    val rightCurve: Float,
) {
    PRECISE("精细瞄准", 0.85f, 0.75f, 1.35f, 1.55f),
    BALANCED("标准均衡", 1.0f, 1.0f, 1.0f, 1.0f),
    FAST("快速响应", 1.15f, 1.45f, 0.85f, 0.90f),
}

sealed interface StickCenterCalibrationResult {
    data class Success(
        val leftCenterX: Float,
        val leftCenterY: Float,
        val rightCenterX: Float,
        val rightCenterY: Float,
        val leftRestingJitter: Float,
        val rightRestingJitter: Float,
        val recommendedLeftDeadzone: Float,
        val recommendedRightDeadzone: Float,
        val sampleCount: Int,
    ) : StickCenterCalibrationResult

    data class Rejected(val reason: String) : StickCenterCalibrationResult
}

/**
 * Pure-Kotlin interactive stick center & resting jitter calibrator.
 * Records resting stick samples while untouched, rejects off-center user holds (> 0.35),
 * computes exact center offsets, and derives recommended safe deadzones automatically.
 */
class StickCenterCalibrator(
    private val maxAllowedCenterOffset: Float = 0.35f,
) {
    private val lxSamples = mutableListOf<Float>()
    private val lySamples = mutableListOf<Float>()
    private val rxSamples = mutableListOf<Float>()
    private val rySamples = mutableListOf<Float>()

    val sampleCount: Int get() = lxSamples.size

    fun reset() {
        lxSamples.clear()
        lySamples.clear()
        rxSamples.clear()
        rySamples.clear()
    }

    fun recordSample(rawLeftX: Float, rawLeftY: Float, rawRightX: Float, rawRightY: Float) {
        lxSamples.add(sanitize(rawLeftX))
        lySamples.add(sanitize(rawLeftY))
        rxSamples.add(sanitize(rawRightX))
        rySamples.add(sanitize(rawRightY))
    }

    fun finish(): StickCenterCalibrationResult {
        if (lxSamples.isEmpty()) {
            return StickCenterCalibrationResult.Rejected("未采集到摇杆样本，请先确认手柄已连接")
        }
        val n = lxSamples.size.toFloat()
        val meanLx = lxSamples.sum() / n
        val meanLy = lySamples.sum() / n
        val meanRx = rxSamples.sum() / n
        val meanRy = rySamples.sum() / n

        if (abs(meanLx) > maxAllowedCenterOffset || abs(meanLy) > maxAllowedCenterOffset) {
            return StickCenterCalibrationResult.Rejected("检测到左摇杆未回中（偏移过大），请松开双手后重试")
        }
        if (abs(meanRx) > maxAllowedCenterOffset || abs(meanRy) > maxAllowedCenterOffset) {
            return StickCenterCalibrationResult.Rejected("检测到右摇杆未回中（偏移过大），请松开双手后重试")
        }

        var maxLeftJitter = 0f
        var maxRightJitter = 0f
        for (i in lxSamples.indices) {
            val lj = hypot(lxSamples[i] - meanLx, lySamples[i] - meanLy)
            val rj = hypot(rxSamples[i] - meanRx, rySamples[i] - meanRy)
            if (lj > maxLeftJitter) maxLeftJitter = lj
            if (rj > maxRightJitter) maxRightJitter = rj
        }

        val recLeftDz = (maxLeftJitter + 0.05f).coerceIn(0.06f, 0.30f)
        val recRightDz = (maxRightJitter + 0.06f).coerceIn(0.08f, 0.32f)

        return StickCenterCalibrationResult.Success(
            leftCenterX = meanLx.coerceIn(-maxAllowedCenterOffset, maxAllowedCenterOffset),
            leftCenterY = meanLy.coerceIn(-maxAllowedCenterOffset, maxAllowedCenterOffset),
            rightCenterX = meanRx.coerceIn(-maxAllowedCenterOffset, maxAllowedCenterOffset),
            rightCenterY = meanRy.coerceIn(-maxAllowedCenterOffset, maxAllowedCenterOffset),
            leftRestingJitter = maxLeftJitter,
            rightRestingJitter = maxRightJitter,
            recommendedLeftDeadzone = recLeftDz,
            recommendedRightDeadzone = recRightDz,
            sampleCount = lxSamples.size,
        )
    }

    companion object {
        fun applyToProfile(
            profile: DeviceProfile,
            result: StickCenterCalibrationResult.Success,
            applyRecommendedDeadzone: Boolean = true,
            nowMs: Long = System.currentTimeMillis(),
        ): DeviceProfile {
            val dz = profile.deadzone
            return profile.copy(
                deadzone = dz.copy(
                    leftCenterX = result.leftCenterX,
                    leftCenterY = result.leftCenterY,
                    rightCenterX = result.rightCenterX,
                    rightCenterY = result.rightCenterY,
                    leftDeadzone = if (applyRecommendedDeadzone) result.recommendedLeftDeadzone else dz.leftDeadzone,
                    rightDeadzone = if (applyRecommendedDeadzone) result.recommendedRightDeadzone else dz.rightDeadzone,
                ),
                source = DeviceProfileSource.USER_CALIBRATED,
                updatedAtMs = nowMs,
            )
        }
    }

    private fun sanitize(v: Float): Float = if (v.isFinite()) v.coerceIn(-1f, 1f) else 0f
}

sealed interface TriggerTravelCalibrationResult {
    data class Success(
        val leftMinTravel: Float,
        val leftMaxTravel: Float,
        val rightMinTravel: Float,
        val rightMaxTravel: Float,
        val leftCalibrated: Boolean,
        val rightCalibrated: Boolean,
        val digitalOnlyNotice: String = "",
    ) : TriggerTravelCalibrationResult

    data class Rejected(val reason: String) : TriggerTravelCalibrationResult
}

/**
 * Pure-Kotlin interactive trigger travel calibrator supporting:
 * - Resting zero-noise offset trimming (prevents phantom trigger activation).
 * - Hardware hair-trigger stops / worn triggers (e.g. physical max 0.50 remaps cleanly to 1.00).
 * - Honest detection of digital-only triggers (e.g. Switch Pro L2/R2) without false errors.
 */
class TriggerTravelCalibrator(
    private val minValidTravelSpan: Float = 0.20f,
) {
    private var leftRest = 0f
    private var rightRest = 0f
    private var leftRestRecorded = false
    private var rightRestRecorded = false

    private var leftPeak = 0f
    private var rightPeak = 0f
    private var leftDigitalSeen = false
    private var rightDigitalSeen = false

    fun reset() {
        leftRest = 0f
        rightRest = 0f
        leftRestRecorded = false
        rightRestRecorded = false
        leftPeak = 0f
        rightPeak = 0f
        leftDigitalSeen = false
        rightDigitalSeen = false
    }

    fun recordRest(rawLeft: Float, rawRight: Float) {
        leftRest = sanitize01(rawLeft)
        rightRest = sanitize01(rawRight)
        leftRestRecorded = true
        rightRestRecorded = true
        if (leftPeak < leftRest) leftPeak = leftRest
        if (rightPeak < rightRest) rightPeak = rightRest
    }

    fun recordPullSample(rawLeft: Float, rawRight: Float, leftDigital: Boolean = false, rightDigital: Boolean = false) {
        val l = sanitize01(rawLeft)
        val r = sanitize01(rawRight)
        if (!leftRestRecorded) {
            leftRest = l
            leftRestRecorded = true
        }
        if (!rightRestRecorded) {
            rightRest = r
            rightRestRecorded = true
        }
        if (l > leftPeak) leftPeak = l
        if (r > rightPeak) rightPeak = r
        if (leftDigital) leftDigitalSeen = true
        if (rightDigital) rightDigitalSeen = true
    }

    fun currentPeaks(): Pair<Float, Float> = leftPeak to rightPeak

    fun finish(): TriggerTravelCalibrationResult {
        val leftSpan = leftPeak - leftRest
        val rightSpan = rightPeak - rightRest
        val leftOk = leftSpan >= minValidTravelSpan
        val rightOk = rightSpan >= minValidTravelSpan

        if (!leftOk && !rightOk) {
            if (leftDigitalSeen || rightDigitalSeen) {
                return TriggerTravelCalibrationResult.Success(
                    leftMinTravel = 0f,
                    leftMaxTravel = 1f,
                    rightMinTravel = 0f,
                    rightMaxTravel = 1f,
                    leftCalibrated = false,
                    rightCalibrated = false,
                    digitalOnlyNotice = "检测到数字式扳机（L2/R2），已保持 0/1 即时触发模式，无需模拟行程校准",
                )
            }
            return TriggerTravelCalibrationResult.Rejected("未检测到足够的扳机按压行程，请将 LT / RT 按到底后再点完成")
        }

        val lMin = if (leftOk) (leftRest + 0.02f).coerceIn(0f, 0.55f) else 0f
        val lMax = if (leftOk) (leftPeak - 0.02f).coerceIn((lMin + 0.15f).coerceAtMost(1f), 1f) else 1f
        val rMin = if (rightOk) (rightRest + 0.02f).coerceIn(0f, 0.55f) else 0f
        val rMax = if (rightOk) (rightPeak - 0.02f).coerceIn((rMin + 0.15f).coerceAtMost(1f), 1f) else 1f

        return TriggerTravelCalibrationResult.Success(
            leftMinTravel = lMin,
            leftMaxTravel = lMax,
            rightMinTravel = rMin,
            rightMaxTravel = rMax,
            leftCalibrated = leftOk,
            rightCalibrated = rightOk,
        )
    }

    companion object {
        fun applyToProfile(
            profile: DeviceProfile,
            result: TriggerTravelCalibrationResult.Success,
            nowMs: Long = System.currentTimeMillis(),
        ): DeviceProfile {
            val tr = profile.trigger
            return profile.copy(
                trigger = tr.copy(
                    leftMinTravel = if (result.leftCalibrated) result.leftMinTravel else tr.leftMinTravel,
                    leftMaxTravel = if (result.leftCalibrated) result.leftMaxTravel else tr.leftMaxTravel,
                    rightMinTravel = if (result.rightCalibrated) result.rightMinTravel else tr.rightMinTravel,
                    rightMaxTravel = if (result.rightCalibrated) result.rightMaxTravel else tr.rightMaxTravel,
                ),
                source = DeviceProfileSource.USER_CALIBRATED,
                updatedAtMs = nowMs,
            )
        }
    }

    private fun sanitize01(v: Float): Float = if (v.isFinite()) v.coerceIn(0f, 1f) else 0f
}
