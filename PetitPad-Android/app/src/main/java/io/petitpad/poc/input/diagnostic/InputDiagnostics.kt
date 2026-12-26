package io.petitpad.poc.input.diagnostic

import android.view.KeyEvent
import io.petitpad.poc.input.capture.DeviceClassifier
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.model.DeviceClassificationResult
import io.petitpad.poc.input.model.InputCodeNames
import io.petitpad.poc.input.model.InputDeviceClass
import io.petitpad.poc.input.model.InputDisposition
import io.petitpad.poc.input.model.NormalizedGamepadState
import io.petitpad.poc.input.model.PipelineStageStatus
import io.petitpad.poc.input.model.RawInputEvent
import io.petitpad.poc.input.model.StandardButton
import io.petitpad.poc.input.normalize.NormalizationOutcome
import io.petitpad.poc.input.normalize.ResolvedAxisMap
import io.petitpad.poc.input.profile.AutoMatchResult
import io.petitpad.poc.input.profile.DeviceProfile
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Optional read-only hook injected by the Game Profile layer to preview mapped game actions
 * in diagnostics without coupling Input Engine to any specific game catalog.
 */
fun interface ActionPreviewProvider {
    fun preview(state: NormalizedGamepadState): List<String>
}

data class RawKeyDiagnostic(
    val deviceId: Int,
    val keyCode: Int,
    val keyCodeName: String,
    val scanCode: Int,
    val action: Int,
    val repeatCount: Int,
    val source: Int,
    val eventTimeMs: Long,
    val disposition: InputDisposition,
    val reason: String,
) {
    val actionLabel: String
        get() = when (action) {
            KeyEvent.ACTION_DOWN -> "DOWN"
            KeyEvent.ACTION_UP -> "UP"
            else -> "ACTION_$action"
        }
}

data class RawMotionDiagnostic(
    val deviceId: Int,
    val source: Int,
    val action: Int,
    val axesSummary: String,
    val historySize: Int,
    val eventTimeMs: Long,
    val disposition: InputDisposition,
    val reason: String,
)

data class DeviceCompatibilityReport(
    val capabilities: DeviceCapabilities,
    val classification: DeviceClassificationResult,
    val profile: DeviceProfile?,
    val autoMatch: AutoMatchResult? = null,
    val resolvedAxes: ResolvedAxisMap = ResolvedAxisMap(),
    val authorizedForMapping: Boolean = false,
    val keyEventCount: Long = 0L,
    val motionEventCount: Long = 0L,
    val lastRawKey: RawKeyDiagnostic? = null,
    val lastRawMotion: RawMotionDiagnostic? = null,
    val unknownKeys: List<RawKeyDiagnostic> = emptyList(),
    val normalizedState: NormalizedGamepadState = NormalizedGamepadState(),
    val previewMappedActions: List<String> = emptyList(),
    val stageStatus: PipelineStageStatus = PipelineStageStatus.EVENT_NOT_RECEIVED,
    val stageDetail: String = "",
    val connectionNotice: String = "",
) {
    val isSuspectedKeyboardGamepad: Boolean
        get() = classification.deviceClass == InputDeviceClass.SUSPECTED_KEYBOARD_GAMEPAD
}

/**
 * Thread-safe, throttled diagnostic aggregator for the input capture & normalization pipeline.
 * Strictly read-only observation: never dispatches game touch or key injections.
 * Clearly separates the 5 diagnostic failure stages:
 *   1. Device not recognized / unconfirmed
 *   2. No events received
 *   3. Normalization failed / unknown keycode / missing axis
 *   4. Action not triggered (unmapped / paused / not foreground)
 *   5. Touch not executed (diagnostic read-only / backend unavailable)
 */
class InputDiagnostics(
    private val publishThrottleMs: Long = 33L,
    private val clockMs: () -> Long = System::currentTimeMillis,
    initialPreviewProvider: ActionPreviewProvider = ActionPreviewProvider { emptyList() },
) {
    @Volatile
    var actionPreviewProvider: ActionPreviewProvider = initialPreviewProvider
    private val reports = linkedMapOf<Int, DeviceCompatibilityReport>()
    private val _snapshot = MutableStateFlow<List<DeviceCompatibilityReport>>(emptyList())
    val snapshot: StateFlow<List<DeviceCompatibilityReport>> = _snapshot.asStateFlow()

    private val _lastDisconnectOrReconnectNotice = MutableStateFlow("")
    val lastDisconnectOrReconnectNotice: StateFlow<String> = _lastDisconnectOrReconnectNotice.asStateFlow()

    private var lastPublishMs = 0L

    @Synchronized
    fun syncDevices(
        devices: List<Triple<DeviceCapabilities, DeviceClassificationResult, DeviceProfile?>>,
        resolvedAxesProvider: (Int) -> ResolvedAxisMap?,
        autoMatchProvider: (Int) -> AutoMatchResult? = { null },
    ) {
        val seenIds = mutableSetOf<Int>()
        for ((caps, cls, prof) in devices) {
            seenIds.add(caps.deviceId)
            val prev = reports[caps.deviceId]
            val authorized = DeviceClassifier.isAuthorizedForMapping(cls, prof)
            val axes = resolvedAxesProvider(caps.deviceId) ?: ResolvedAxisMap()
            val autoMatch = autoMatchProvider(caps.deviceId)
            val reconnectedNotice = if (prev == null) "已连接：${caps.name} (id=${caps.deviceId})" else prev.connectionNotice
            val report = (prev ?: DeviceCompatibilityReport(caps, cls, prof, autoMatch)).copy(
                capabilities = caps,
                classification = cls,
                profile = prof,
                autoMatch = autoMatch,
                resolvedAxes = axes,
                authorizedForMapping = authorized,
                connectionNotice = reconnectedNotice,
            )
            reports[caps.deviceId] = evaluateStage(report, touchBackendReady = false, inDiagnosticReadOnly = true)
        }
        val removed = reports.keys.filter { it !in seenIds }
        for (id in removed) {
            val old = reports.remove(id)
            if (old != null) {
                _lastDisconnectOrReconnectNotice.value = "设备已断开：${old.capabilities.name} (id=$id)，状态已清空"
            }
        }
        publishLocked(force = true)
    }

    @Synchronized
    fun recordKey(
        raw: RawInputEvent.RawKeyEvent,
        outcome: NormalizationOutcome,
        touchBackendReady: Boolean = false,
        inDiagnosticReadOnly: Boolean = true,
        mappingActive: Boolean = false,
    ) {
        val current = reports[raw.deviceId] ?: return
        val diag = RawKeyDiagnostic(
            deviceId = raw.deviceId,
            keyCode = raw.keyCode,
            keyCodeName = InputCodeNames.keyCodeName(raw.keyCode),
            scanCode = raw.scanCode,
            action = raw.action,
            repeatCount = raw.repeatCount,
            source = raw.source,
            eventTimeMs = raw.eventTimeMs,
            disposition = outcome.disposition,
            reason = outcome.reason,
        )
        val unknownList = if (outcome.disposition == InputDisposition.IGNORED_UNKNOWN_KEY) {
            (current.unknownKeys.filterNot { it.keyCode == raw.keyCode && it.scanCode == raw.scanCode } + diag)
                .takeLast(8)
        } else current.unknownKeys

        val preview = actionPreviewProvider.preview(outcome.state)
        val updated = current.copy(
            capabilities = current.capabilities.copy(lastEventTimeMs = raw.eventTimeMs),
            keyEventCount = current.keyEventCount + 1,
            lastRawKey = diag,
            unknownKeys = unknownList,
            normalizedState = outcome.state,
            previewMappedActions = preview,
        )
        reports[raw.deviceId] = evaluateStage(updated, touchBackendReady, inDiagnosticReadOnly, mappingActive)
        // Always publish button edges promptly for responsive UI feedback
        publishLocked(force = true)
    }

    @Synchronized
    fun recordMotion(
        raw: RawInputEvent.RawMotionEvent,
        outcome: NormalizationOutcome,
        touchBackendReady: Boolean = false,
        inDiagnosticReadOnly: Boolean = true,
        mappingActive: Boolean = false,
    ) {
        val current = reports[raw.deviceId] ?: return
        val latestSample = raw.samples.lastOrNull()
        val diag = RawMotionDiagnostic(
            deviceId = raw.deviceId,
            source = raw.source,
            action = raw.actionMasked,
            axesSummary = latestSample?.toDisplayString() ?: "(无轴数据)",
            historySize = raw.historySize,
            eventTimeMs = raw.eventTimeMs,
            disposition = outcome.disposition,
            reason = outcome.reason,
        )
        val preview = actionPreviewProvider.preview(outcome.state)
        val updated = current.copy(
            capabilities = current.capabilities.copy(lastEventTimeMs = raw.eventTimeMs),
            motionEventCount = current.motionEventCount + 1,
            lastRawMotion = diag,
            normalizedState = outcome.state,
            previewMappedActions = preview,
        )
        reports[raw.deviceId] = evaluateStage(updated, touchBackendReady, inDiagnosticReadOnly, mappingActive)
        publishLocked(force = false)
    }

    @Synchronized
    fun recordReset(deviceId: Int, reason: String) {
        val current = reports[deviceId] ?: return
        val cleared = current.copy(
            normalizedState = NormalizedGamepadState(
                deviceKey = current.capabilities.deviceSignature,
                deviceId = deviceId,
            ),
            previewMappedActions = emptyList(),
            connectionNotice = reason,
        )
        reports[deviceId] = evaluateStage(cleared, touchBackendReady = false, inDiagnosticReadOnly = true)
        _lastDisconnectOrReconnectNotice.value = "${current.capabilities.name}：$reason"
        publishLocked(force = true)
    }

    @Synchronized
    fun reportFor(deviceId: Int): DeviceCompatibilityReport? = reports[deviceId]

    @Synchronized
    fun clearNotice() {
        _lastDisconnectOrReconnectNotice.value = ""
    }

    private fun evaluateStage(
        report: DeviceCompatibilityReport,
        touchBackendReady: Boolean,
        inDiagnosticReadOnly: Boolean,
        mappingActive: Boolean = false,
    ): DeviceCompatibilityReport {
        val (status, detail) = when {
            !report.authorizedForMapping -> PipelineStageStatus.DEVICE_NOT_RECOGNIZED to when (report.classification.deviceClass) {
                InputDeviceClass.SUSPECTED_KEYBOARD_GAMEPAD ->
                    "识别为疑似键盘型手柄：请点击「确认作为手柄」并完成按键学习后才可参与映射"
                InputDeviceClass.UNKNOWN_DEVICE ->
                    "未知设备：需在下方测试按键并显式确认为手柄"
                InputDeviceClass.PLAIN_KEYBOARD ->
                    "普通键盘：默认不作为手柄（防止误映射 WASD/空格/回车）"
                InputDeviceClass.POINTER_DEVICE ->
                    "鼠标/触控板/触控屏设备：已过滤"
                InputDeviceClass.VIRTUAL_DEVICE ->
                    "虚拟设备：已默认排除"
                InputDeviceClass.CONFIRMED_GAMEPAD ->
                    "已识别为游戏手柄"
            }

            report.keyEventCount == 0L && report.motionEventCount == 0L ->
                PipelineStageStatus.EVENT_NOT_RECEIVED to "设备已识别，尚未收到按键或摇杆事件；请操作手柄任意按键或摇杆"

            report.lastRawKey?.disposition == InputDisposition.IGNORED_UNKNOWN_KEY ->
                PipelineStageStatus.NORMALIZATION_FAILED to "收到未映射键码（${report.lastRawKey.keyCodeName} / scan ${report.lastRawKey.scanCode}），可通过学习模式绑定"

            report.lastRawMotion?.disposition == InputDisposition.IGNORED_NO_VALID_AXES ->
                PipelineStageStatus.NORMALIZATION_FAILED to "收到摇杆事件但缺少有效轴范围，请检查轴校准"

            report.previewMappedActions.isEmpty() &&
                report.normalizedState.pressedButtons().isNotEmpty() ->
                PipelineStageStatus.ACTION_NOT_TRIGGERED to "已标准化按键，但当前《星布谷地》配置无对应绑定动作"

            inDiagnosticReadOnly ->
                PipelineStageStatus.TOUCH_NOT_EXECUTED to "当前处于只读输入诊断模式（不执行游戏触控）；输入标准化正常"

            !mappingActive ->
                PipelineStageStatus.ACTION_NOT_TRIGGERED to "映射服务未启动或游戏未在前台，动作暂未下发"

            !touchBackendReady ->
                PipelineStageStatus.TOUCH_NOT_EXECUTED to "映射动作已触发，但触控执行后端未就绪（请检查无障碍或无线调试服务）"

            else ->
                PipelineStageStatus.READY_AND_ACTIVE to "采集 → 标准化 → 动作解析 → 触控后端全链路就绪"
        }
        return report.copy(stageStatus = status, stageDetail = detail)
    }

    private fun publishLocked(force: Boolean) {
        val now = clockMs()
        if (!force && now - lastPublishMs < publishThrottleMs) return
        lastPublishMs = now
        _snapshot.value = reports.values.toList()
    }
}

/**
 * Process-wide diagnostic tracker shared between foreground testing and Accessibility capture.
 */
object InputDiagnosticsRuntime {
    val shared = InputDiagnostics()
}
