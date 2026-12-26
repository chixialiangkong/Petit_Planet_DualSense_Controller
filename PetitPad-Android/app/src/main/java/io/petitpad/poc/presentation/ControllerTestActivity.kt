package io.petitpad.poc.presentation

import android.os.Bundle
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.Window
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import io.petitpad.poc.activation.ActivationRuntime
import io.petitpad.poc.activation.ActivationState
import io.petitpad.poc.backend.BackgroundProbe
import io.petitpad.poc.controller.ControllerMonitor
import io.petitpad.poc.input.capture.DeviceClassifier
import io.petitpad.poc.input.diagnostic.DeviceCompatibilityReport
import io.petitpad.poc.input.diagnostic.InputDiagnosticsRuntime
import io.petitpad.poc.input.model.InputCodeNames
import io.petitpad.poc.input.model.InputDeviceClass
import io.petitpad.poc.input.model.RawInputEvent
import io.petitpad.poc.input.model.StandardButton
import io.petitpad.poc.input.normalize.UncalibratedTelemetry
import io.petitpad.poc.input.profile.AxisBinding
import io.petitpad.poc.input.profile.ButtonBinding
import io.petitpad.poc.input.profile.DeviceAutoProfileMatcher
import io.petitpad.poc.input.profile.DeviceProfile
import io.petitpad.poc.input.profile.DeviceProfileRepository
import io.petitpad.poc.input.profile.DeviceProfileSource
import io.petitpad.poc.input.profile.SensitivityPreset
import io.petitpad.poc.input.profile.StickCenterCalibrationResult
import io.petitpad.poc.input.profile.StickCenterCalibrator
import io.petitpad.poc.input.profile.TriggerTravelCalibrationResult
import io.petitpad.poc.input.profile.TriggerTravelCalibrator
import io.petitpad.poc.profile.PetitPlanetGameRuleSet
import io.petitpad.poc.touch.DispatcherTouchBackend
import io.petitpad.poc.touch.TouchEventDispatcher
import java.util.Locale

class ControllerTestActivity : ComponentActivity() {
    private lateinit var monitor: ControllerMonitor
    private val profileStore by lazy { DeviceProfileRepository.get(this) }

    // Button learning / remapping state (strictly read-only; never emits game touches)
    private var learningDeviceId by mutableIntStateOf(-1)
    private var learningTargetButton by mutableStateOf<StandardButton?>(null)
    private var sequentialLearnQueue by mutableStateOf<List<StandardButton>>(emptyList())
    private var capturedLearnEvent by mutableStateOf<RawInputEvent.RawKeyEvent?>(null)
    private var learningFeedback by mutableStateOf("")

    // Interactive stick center & trigger travel calibration state
    private val centerCalibrator = StickCenterCalibrator()
    private var centerCalibActiveDeviceId by mutableIntStateOf(-1)
    private var centerCalibSampleCount by mutableIntStateOf(0)
    private var centerCalibFeedback by mutableStateOf("")

    private val triggerCalibrator = TriggerTravelCalibrator()
    private var triggerCalibActiveDeviceId by mutableIntStateOf(-1)
    private var triggerCalibLeftPeak by mutableFloatStateOf(0f)
    private var triggerCalibRightPeak by mutableFloatStateOf(0f)
    private var triggerCalibFeedback by mutableStateOf("")

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        InputDiagnosticsRuntime.shared.actionPreviewProvider = PetitPlanetGameRuleSet.actionPreviewProvider
        monitor = ControllerMonitor(this).also {
            it.onRawKeyObserved = ::handleLearningKeyObservation
            it.onUncalibratedTelemetry = ::handleCalibrationTelemetry
            it.start()
        }
        val original = window.callback
        window.callback = object : Window.Callback by original {
            override fun dispatchKeyEvent(event: KeyEvent): Boolean {
                if (hasWindowFocus()) {
                    monitor.key(event)
                    val learningActive = learningTargetButton != null &&
                        learningDeviceId == event.deviceId &&
                        !DeviceClassifier.isSystemProtectedKey(event.keyCode)
                    if (learningActive) return true
                }
                return original.dispatchKeyEvent(event)
            }
        }
        setContent {
            PetitPadTheme {
                Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                    TestScreen()
                }
            }
        }
    }

    private fun handleLearningKeyObservation(raw: RawInputEvent.RawKeyEvent) {
        // Also observe digital L2/R2 during trigger travel calibration (for Switch Pro etc.)
        if (triggerCalibActiveDeviceId == raw.deviceId && raw.action == KeyEvent.ACTION_DOWN) {
            if (raw.keyCode == KeyEvent.KEYCODE_BUTTON_L2) {
                triggerCalibrator.recordPullSample(0f, 0f, leftDigital = true, rightDigital = false)
            } else if (raw.keyCode == KeyEvent.KEYCODE_BUTTON_R2) {
                triggerCalibrator.recordPullSample(0f, 0f, leftDigital = false, rightDigital = true)
            }
        }

        val target = learningTargetButton ?: return
        if (raw.deviceId != learningDeviceId) return
        if (raw.action != KeyEvent.ACTION_DOWN || raw.repeatCount > 0 || raw.isCanceled) return
        if (DeviceClassifier.isSystemProtectedKey(raw.keyCode)) {
            learningFeedback = "系统保护键（${InputCodeNames.keyCodeName(raw.keyCode)}）不可绑定"
            return
        }
        capturedLearnEvent = raw
        learningFeedback = "已捕获 ${InputCodeNames.keyCodeName(raw.keyCode)} (key=${raw.keyCode}, scan=${raw.scanCode}) -> 目标 ${target.label}，点「确认绑定」"
    }

    private fun handleCalibrationTelemetry(deviceId: Int, telemetry: UncalibratedTelemetry) {
        if (centerCalibActiveDeviceId == deviceId) {
            centerCalibrator.recordSample(telemetry.leftX, telemetry.leftY, telemetry.rightX, telemetry.rightY)
            centerCalibSampleCount = centerCalibrator.sampleCount
        }
        if (triggerCalibActiveDeviceId == deviceId) {
            triggerCalibrator.recordPullSample(telemetry.leftTrigger, telemetry.rightTrigger)
            val (lp, rp) = triggerCalibrator.currentPeaks()
            triggerCalibLeftPeak = lp
            triggerCalibRightPeak = rp
        }
    }

    override fun onResume() {
        super.onResume()
        monitor.refresh()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (!hasFocus && ::monitor.isInitialized) monitor.clearHeldState("测试页失焦，已清空状态")
    }

    override fun onDestroy() {
        monitor.onRawKeyObserved = null
        monitor.onUncalibratedTelemetry = null
        monitor.stop()
        super.onDestroy()
    }

    override fun dispatchGenericMotionEvent(event: MotionEvent): Boolean {
        if (hasWindowFocus()) monitor.motion(event)
        return super.dispatchGenericMotionEvent(event)
    }

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun TestScreen() {
        val reports by monitor.diagnosticReports.collectAsState()
        val connNotice by monitor.connectionNotice.collectAsState()
        val activation by ActivationRuntime.get(this).state.collectAsState()
        val bg = BackgroundProbe.result.value

        var showAllPhysicalDevices by remember { mutableStateOf(false) }
        var selectedDeviceId by remember { mutableIntStateOf(-1) }
        var statusBanner by remember { mutableStateOf("") }
        var savedProfilesVersion by remember { mutableIntStateOf(0) }
        val savedProfiles = remember(savedProfilesVersion) { profileStore.allProfiles() }

        val candidateReports = remember(reports, showAllPhysicalDevices) {
            if (showAllPhysicalDevices) {
                reports
            } else {
                reports.filter {
                    it.classification.deviceClass == InputDeviceClass.CONFIRMED_GAMEPAD ||
                        it.classification.deviceClass == InputDeviceClass.SUSPECTED_KEYBOARD_GAMEPAD ||
                        it.classification.deviceClass == InputDeviceClass.UNKNOWN_DEVICE ||
                        it.authorizedForMapping
                }
            }
        }
        val selectedReport = candidateReports.firstOrNull { it.capabilities.deviceId == selectedDeviceId }
            ?: candidateReports.firstOrNull()
        if (selectedReport != null && selectedDeviceId != selectedReport.capabilities.deviceId) {
            selectedDeviceId = selectedReport.capabilities.deviceId
        }

        val activeTouches = remember { mutableStateMapOf<Long, Offset>() }
        var touchDiagSummary by remember { mutableStateOf("尚未运行触控引擎自检") }
        var touchDiagPointers by remember { mutableStateOf(0) }
        val simDispatcher = remember {
            TouchEventDispatcher(
                clockMs = { android.os.SystemClock.uptimeMillis() },
                maxPointers = 10,
                emit = { frame ->
                    touchDiagPointers = if (frame.phase == io.petitpad.poc.input.Phase.UP ||
                        frame.phase == io.petitpad.poc.input.Phase.CANCEL
                    ) 0 else frame.contacts.size
                    true
                },
            )
        }
        val simBackend = remember(simDispatcher) { DispatcherTouchBackend(simDispatcher) }

        val metrics = rememberAppLayoutMetrics()

        Column(
            modifier = Modifier
                .fillMaxSize()
                .systemBarsPadding(),
        ) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = metrics.horizontalPaddingDp.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text("手柄自动配置与校准", style = MaterialTheme.typography.titleLarge)
                    Text(
                        "主流手柄自动识别匹配；支持摇杆中心、死区灵敏度、扳机行程与自定义改键",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                TextButton(onClick = { monitor.refresh() }) { Text("刷新") }
                TextButton(onClick = { finish() }) { Text("返回") }
            }
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)

            AdaptiveTwoPaneContent(
                metrics = metrics,
                leftWeight = 0.48f,
                rightWeight = 0.52f,
                leftPane = {
                    if (connNotice.isNotEmpty()) {
                        Card(Modifier.fillMaxWidth(), shape = PetitCardShape, colors = petitCardColors(), border = petitCardBorder()) {
                            Text(
                                "设备连接变更：$connNotice",
                                Modifier.padding(12.dp),
                                color = MaterialTheme.colorScheme.primary,
                                style = MaterialTheme.typography.bodySmall,
                            )
                        }
                    }
                    if (statusBanner.isNotEmpty()) {
                        Text(statusBanner, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodySmall)
                    }

                    // 1. Device discovery & selection card
                    Card(Modifier.fillMaxWidth(), shape = PetitCardShape, colors = petitCardColors(), border = petitCardBorder()) {
                        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                Text("已发现输入设备（${candidateReports.size}）", Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
                                Text("显示全部系统设备", style = MaterialTheme.typography.labelSmall)
                                Switch(checked = showAllPhysicalDevices, onCheckedChange = { showAllPhysicalDevices = it })
                            }
                            if (candidateReports.isEmpty()) {
                                Text(
                                    "未检测到手柄或疑似手柄设备。请连接蓝牙 / USB 手柄；若手柄以键盘模式工作，可打开右上角「显示全部系统设备」查看其原始分类与过滤原因。",
                                    style = MaterialTheme.typography.bodySmall,
                                )
                            } else {
                                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                    candidateReports.forEach { rep ->
                                        val cap = rep.capabilities
                                        val modelTitle = rep.autoMatch?.controllerProfile?.modelName
                                            ?: cap.name.ifBlank { "Device ${cap.deviceId}" }
                                        FilterChip(
                                            selected = cap.deviceId == selectedReport?.capabilities?.deviceId,
                                            onClick = {
                                                selectedDeviceId = cap.deviceId
                                                learningTargetButton = null
                                                sequentialLearnQueue = emptyList()
                                                capturedLearnEvent = null
                                                centerCalibActiveDeviceId = -1
                                                triggerCalibActiveDeviceId = -1
                                            },
                                            label = { Text("$modelTitle · ${rep.classification.deviceClass.title}") },
                                        )
                                    }
                                }
                            }
                        }
                    }

                    // 2. Live visualizer & raw event telemetry stays visible alongside calibration on tablets
                    if (selectedReport != null) {
                        DeviceDiagnosticAndVisualizerCard(selectedReport)
                    }
                },
                rightPane = {
                    if (selectedReport != null && selectedReport.classification.canLearnAsGamepad) {
                        DeviceAutoCalibrationAndMappingCard(
                            report = selectedReport,
                            onProfileChanged = { msg ->
                                statusBanner = msg
                                savedProfilesVersion++
                                monitor.reloadDeviceProfile(selectedReport.capabilities.deviceSignature)
                            },
                        )
                    }

                    // 3. Per-device saved profiles manager
                    if (savedProfiles.isNotEmpty()) {
                        Card(Modifier.fillMaxWidth(), shape = PetitCardShape, colors = petitCardColors(), border = petitCardBorder()) {
                            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                Text("已独立保存的手柄配置（${savedProfiles.size} 只）", style = MaterialTheme.typography.titleMedium)
                                Text("每只手柄按稳定硬件签名独立存储，互不覆盖；重新连接自动恢复对应校准。", style = MaterialTheme.typography.bodySmall)
                                savedProfiles.forEach { prof ->
                                    Row(
                                        Modifier.fillMaxWidth(),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                                    ) {
                                        Column(Modifier.weight(1f)) {
                                            Text(prof.displayName, style = MaterialTheme.typography.titleSmall)
                                            Text(
                                                String.format(
                                                    Locale.ROOT,
                                                    "死区 %d%%/%d%% · 灵敏度 %.2f/%.2f · 扳机行程 %.0f%%-%.0f%% / %.0f%%-%.0f%% · 自定义键 %d",
                                                    (prof.deadzone.leftDeadzone * 100).toInt(),
                                                    (prof.deadzone.rightDeadzone * 100).toInt(),
                                                    prof.deadzone.leftSensitivity,
                                                    prof.deadzone.rightSensitivity,
                                                    prof.trigger.leftMinTravel * 100,
                                                    prof.trigger.leftMaxTravel * 100,
                                                    prof.trigger.rightMinTravel * 100,
                                                    prof.trigger.rightMaxTravel * 100,
                                                    prof.buttons.size,
                                                ),
                                                style = MaterialTheme.typography.labelSmall,
                                            )
                                        }
                                        TextButton(onClick = {
                                            profileStore.reset(prof.deviceSignature)
                                            savedProfilesVersion++
                                            monitor.reloadDeviceProfile(prof.deviceSignature)
                                            statusBanner = "已删除「${prof.displayName}」的独立配置，已回退自动匹配"
                                        }) { Text("删除") }
                                    }
                                }
                            }
                        }
                    }

                    // 4. Service health & multi-touch self-test card (preserved)
                    Card(Modifier.fillMaxWidth(), shape = PetitCardShape, colors = petitCardColors(), border = petitCardBorder()) {
                        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Text("服务健康状态与触控调度自检", style = MaterialTheme.typography.titleMedium)
                            val healthText = when (activation.state) {
                                ActivationState.ACTIVE -> "映射服务已就绪（${activation.backend.title}）"
                                ActivationState.DISCONNECTED -> "服务已断开，请返回首页重新连接"
                                ActivationState.PERMISSION_REVOKED -> "权限已失效，请恢复权限"
                                else -> "未激活（仅前台输入诊断与校准；后台映射需开启无障碍或无线调试服务）"
                            }
                            Text(healthText, color = MaterialTheme.colorScheme.primary)
                            Text(
                                "触控后端：${activation.touchOutputStatus.label} · 按键后端：${activation.keyOutputStatus.label} · 引擎活跃触点：$touchDiagPointers",
                                style = MaterialTheme.typography.bodySmall,
                            )
                            val snap = simDispatcher.metrics.snapshot(simDispatcher.activePointerCount)
                            Text(
                                String.format(
                                    Locale.ROOT,
                                    "触控调度延迟：样本 %d · Avg %.3fms · P95 %.3fms · P99 %.3fms · 丢弃 %d",
                                    snap.sampleCount, snap.avgMs, snap.p95Ms, snap.p99Ms, snap.droppedEvents,
                                ),
                                fontFamily = FontFamily.Monospace,
                                style = MaterialTheme.typography.bodySmall,
                            )
                            Text(touchDiagSummary, style = MaterialTheme.typography.bodySmall)
                            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                OutlinedButton(onClick = {
                                    val ok = simBackend.down(1, 500f, 500f) && simBackend.up(1)
                                    touchDiagSummary = if (ok && simDispatcher.activePointerCount == 0) "单点触摸自检通过（ACTION_DOWN → ACTION_UP，残留 0）" else "单点自检异常"
                                }) { Text("单点测试") }
                                OutlinedButton(onClick = {
                                    val ok = simBackend.down(1, 300f, 600f) &&
                                        simBackend.move(1, 360f, 580f) &&
                                        simBackend.move(1, 420f, 540f) &&
                                        simBackend.up(1)
                                    touchDiagSummary = if (ok && simDispatcher.activePointerCount == 0) "连续拖动自检通过（DOWN → MOVE×2 → UP，残留 0）" else "拖动自检异常"
                                }) { Text("连续拖动") }
                                OutlinedButton(onClick = {
                                    val ok = simBackend.down(1, 240f, 760f) &&
                                        simBackend.down(2, 1800f, 620f) &&
                                        simBackend.move(1, 320f, 700f) &&
                                        simBackend.up(2) &&
                                        simBackend.up(1)
                                    touchDiagSummary = if (ok && simDispatcher.activePointerCount == 0) "双点并发自检通过（移动+按键并发，残留 0）" else "双点自检异常"
                                }) { Text("双点并发") }
                                OutlinedButton(onClick = {
                                    var ok = true
                                    for (i in 1..5) ok = ok && simBackend.down(i, i * 200f, 500f)
                                    ok = ok && simBackend.move(1, 240f, 460f)
                                    for (i in listOf(3, 1, 5, 2, 4)) ok = ok && simBackend.up(i)
                                    touchDiagSummary = if (ok && simDispatcher.activePointerCount == 0) "五点并发乱序释放自检通过（并发 5 点，残留 0）" else "五点自检异常"
                                }) { Text("五点并发") }
                                OutlinedButton(onClick = {
                                    activeTouches.clear()
                                    simBackend.cancelAll()
                                    touchDiagPointers = 0
                                    touchDiagSummary = "已执行清理全部触点（残留 0）"
                                }) { Text("清理全部触点") }
                            }
                            if (bg.target.isNotEmpty()) {
                                Text(
                                    "最近后台捕获证据：目标 ${bg.target} · 窗口=${if (bg.targetSeen) "已见" else "未见"} · " +
                                        "按键 ${bg.keys} · 摇杆 ${bg.motions}",
                                    style = MaterialTheme.typography.bodySmall,
                                )
                            } else {
                                Text("后台捕获证据：尚无记录（可在调试工具中运行后台实验或启动游戏验证）", style = MaterialTheme.typography.bodySmall)
                            }
                        }
                    }

                    // 5. Multi-touch canvas (preserved)
                    Card(Modifier.fillMaxWidth(), shape = PetitCardShape, colors = petitCardColors(), border = petitCardBorder()) {
                        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                Text("多点触控验证画布", Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
                                Text("当前触点：${activeTouches.size}", color = MaterialTheme.colorScheme.primary)
                            }
                            Text("用多根手指在下方画布同时按住、移动并乱序抬起，验证多点跟踪与抬起清理。", style = MaterialTheme.typography.bodySmall)
                            Box(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .height(170.dp)
                                    .background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(14.dp))
                                    .pointerInput(Unit) {
                                        awaitPointerEventScope {
                                            while (true) {
                                                val event = awaitPointerEvent()
                                                event.changes.forEach { change ->
                                                    if (change.pressed) activeTouches[change.id.value] = change.position
                                                    else activeTouches.remove(change.id.value)
                                                }
                                            }
                                        }
                                    },
                            ) {
                                Canvas(Modifier.fillMaxSize()) {
                                    val palette = listOf(
                                        Color(0xFF22C55E), Color(0xFF38BDF8), Color(0xFFF59E0B),
                                        Color(0xFFEC4899), Color(0xFFA855F7), Color(0xFFEF4444),
                                    )
                                    activeTouches.entries.forEachIndexed { idx, (_, pos) ->
                                        val c = palette[idx % palette.size]
                                        drawCircle(c.copy(alpha = 0.25f), radius = 36.dp.toPx(), center = pos)
                                        drawCircle(c, radius = 14.dp.toPx(), center = pos, style = Stroke(3.dp.toPx()))
                                    }
                                }
                            }
                        }
                    }
                    Spacer(Modifier.height(16.dp))
                },
            )
        }
    }

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun DeviceDiagnosticAndVisualizerCard(report: DeviceCompatibilityReport) {
        val cap = report.capabilities
        val cls = report.classification
        val auto = report.autoMatch
        val effectiveProfile = report.profile ?: auto?.profile
        val st = report.normalizedState
        val leftDz = effectiveProfile?.deadzone?.leftDeadzone ?: 0.12f
        val rightDz = effectiveProfile?.deadzone?.rightDeadzone ?: 0.15f
        val profileSourceLabel = if (report.profile != null) {
            DeviceProfileSource.USER_CALIBRATED.label
        } else {
            DeviceProfileSource.AUTO_MATCHED.label
        }

        Card(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    auto?.controllerProfile?.let { "${it.brand} · ${it.modelName}" }
                        ?: cap.name.ifBlank { "未命名输入设备" },
                    style = MaterialTheme.typography.titleLarge,
                )
                Text(
                    "配置状态：$profileSourceLabel · ${auto?.confidence?.label ?: cls.deviceClass.title}",
                    color = PetitPadColors.SuccessGreen,
                    style = MaterialTheme.typography.titleSmall,
                )
                if (auto != null) {
                    Text(auto.summary, style = MaterialTheme.typography.bodySmall)
                }
                Text(
                    "系统名=${cap.name} · deviceId=${cap.deviceId} · VID:PID=${ControllerMonitor.usbId(cap.vendorId, cap.productId)} · 链路=${cap.transport.label}",
                    style = MaterialTheme.typography.labelSmall,
                )
                Text(
                    "来源：${InputCodeNames.sourcesSummary(cap.sources)} · keyboardType=${cap.keyboardType} · 疑似键盘型手柄=${if (report.isSuspectedKeyboardGamepad) "是" else "否"}",
                    style = MaterialTheme.typography.labelSmall,
                )
                Text(
                    "链路诊断：${report.stageStatus.title} — ${report.stageDetail}",
                    color = if (report.authorizedForMapping) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodySmall,
                )
                if (report.resolvedAxes.conflicts.isNotEmpty()) {
                    Text(
                        "轴冲突提示：${report.resolvedAxes.conflicts.joinToString("；")}",
                        color = PetitPadColors.WarningAmber,
                        style = MaterialTheme.typography.labelSmall,
                    )
                }

                HorizontalDivider()

                // Dual-stick visualizer
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceEvenly,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    StickCanvas(
                        label = "左摇杆 (死区 ${(leftDz * 100).toInt()}%)",
                        rawX = st.rawLeftX,
                        rawY = st.rawLeftY,
                        mappedX = st.leftX,
                        mappedY = st.leftY,
                        deadZone = leftDz,
                    )
                    StickCanvas(
                        label = "右摇杆 (死区 ${(rightDz * 100).toInt()}%)",
                        rawX = st.rawRightX,
                        rawY = st.rawRightY,
                        mappedX = st.rightX,
                        mappedY = st.rightY,
                        deadZone = rightDz,
                    )
                }

                // Trigger progress bars & hysteresis state
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(
                        String.format(
                            Locale.ROOT,
                            "LT: %.2f (%s)    RT: %.2f (%s)    HAT: (%d, %d)",
                            st.leftTrigger,
                            if (st.leftTriggerActive) "触发" else "松开",
                            st.rightTrigger,
                            if (st.rightTriggerActive) "触发" else "松开",
                            st.hatX,
                            st.hatY,
                        ),
                        fontFamily = FontFamily.Monospace,
                        style = MaterialTheme.typography.bodySmall,
                    )
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        LinearProgressIndicator(progress = { st.leftTrigger.coerceIn(0f, 1f) }, modifier = Modifier.weight(1f))
                        LinearProgressIndicator(progress = { st.rightTrigger.coerceIn(0f, 1f) }, modifier = Modifier.weight(1f))
                    }
                }

                // Standardized buttons highlight
                val stdButtons = listOf(
                    "SOUTH" to st.south, "EAST" to st.east, "WEST" to st.west, "NORTH" to st.north,
                    "L1" to st.l1, "R1" to st.r1, "L2" to st.l2, "R2" to st.r2,
                    "L3" to st.l3, "R3" to st.r3, "START" to st.start, "BACK" to st.back,
                    "GUIDE" to st.guide, "↑" to st.dpadUp, "↓" to st.dpadDown, "←" to st.dpadLeft, "→" to st.dpadRight,
                )
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    stdButtons.forEach { (label, pressed) ->
                        AssistChip(
                            onClick = {},
                            label = {
                                Text(
                                    label,
                                    color = if (pressed) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurface,
                                )
                            },
                            modifier = Modifier.background(
                                if (pressed) MaterialTheme.colorScheme.primary else Color.Transparent,
                                RoundedCornerShape(8.dp),
                            ),
                        )
                    }
                }

                Text(
                    "当前映射动作预览（只读）：" +
                        if (report.previewMappedActions.isEmpty()) "无"
                        else report.previewMappedActions.joinToString(" · "),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.primary,
                )

                HorizontalDivider()

                // Compact raw event telemetry
                val rk = report.lastRawKey
                Text(
                    if (rk == null) "最近 KeyEvent：等待按键"
                    else "KeyEvent：${rk.keyCodeName}(${rk.keyCode}) scan=${rk.scanCode} ${rk.actionLabel} rep=${rk.repeatCount} -> ${rk.disposition.label}",
                    fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.labelSmall,
                )
                val rm = report.lastRawMotion
                Text(
                    if (rm == null) "最近 MotionEvent：等待摇杆"
                    else "MotionEvent：hist=${rm.historySize} t=${rm.eventTimeMs}ms [${rm.axesSummary}]",
                    fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.labelSmall,
                )
                if (report.unknownKeys.isNotEmpty()) {
                    Text(
                        "未知键码记录：${report.unknownKeys.joinToString { "${it.keyCodeName}(${it.keyCode}/s${it.scanCode})" }}",
                        color = PetitPadColors.WarningAmber,
                        style = MaterialTheme.typography.labelSmall,
                    )
                }
            }
        }
    }

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun DeviceAutoCalibrationAndMappingCard(
        report: DeviceCompatibilityReport,
        onProfileChanged: (String) -> Unit,
    ) {
        val cap = report.capabilities
        val sig = cap.deviceSignature
        val autoRecommended = remember(cap) { DeviceAutoProfileMatcher.match(cap) }
        var draft by remember(sig, report.profile) {
            mutableStateOf(report.profile ?: autoRecommended.profile)
        }

        Card(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text("自动校准与自定义映射", Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
                    TextButton(onClick = {
                        draft = autoRecommended.profile
                        centerCalibFeedback = "已载入自动匹配推荐参数（点下方「保存本手柄配置」即可持久化）"
                    }) { Text("一键自动匹配") }
                }

                // A. Stick center calibration
                Text("1. 摇杆中心校准（消除漂移偏心）", style = MaterialTheme.typography.titleSmall)
                Text(
                    String.format(
                        Locale.ROOT,
                        "当前中心修正：左 (%+.3f, %+.3f) · 右 (%+.3f, %+.3f)",
                        draft.deadzone.leftCenterX, draft.deadzone.leftCenterY,
                        draft.deadzone.rightCenterX, draft.deadzone.rightCenterY,
                    ),
                    fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.labelSmall,
                )
                val centerActive = centerCalibActiveDeviceId == cap.deviceId
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (!centerActive) {
                        OutlinedButton(
                            onClick = {
                                centerCalibrator.reset()
                                val snap = monitor.uncalibratedTelemetry(cap.deviceId)
                                centerCalibrator.recordSample(snap.leftX, snap.leftY, snap.rightX, snap.rightY)
                                centerCalibSampleCount = centerCalibrator.sampleCount
                                centerCalibActiveDeviceId = cap.deviceId
                                centerCalibFeedback = "请松开双手勿触碰摇杆，等待 1 秒后点「完成中心校准」…"
                            },
                            modifier = Modifier.weight(1f),
                        ) { Text("开始校准摇杆中心") }
                    } else {
                        Button(
                            onClick = {
                                val snap = monitor.uncalibratedTelemetry(cap.deviceId)
                                centerCalibrator.recordSample(snap.leftX, snap.leftY, snap.rightX, snap.rightY)
                                centerCalibActiveDeviceId = -1
                                when (val res = centerCalibrator.finish()) {
                                    is StickCenterCalibrationResult.Success -> {
                                        draft = StickCenterCalibrator.applyToProfile(draft, res, applyRecommendedDeadzone = true)
                                        centerCalibFeedback = String.format(
                                            Locale.ROOT,
                                            "中心校准完成（%d 样本）：已修正偏心并推荐死区 %d%% / %d%%",
                                            res.sampleCount,
                                            (res.recommendedLeftDeadzone * 100).toInt(),
                                            (res.recommendedRightDeadzone * 100).toInt(),
                                        )
                                    }
                                    is StickCenterCalibrationResult.Rejected -> {
                                        centerCalibFeedback = res.reason
                                    }
                                }
                            },
                            modifier = Modifier.weight(1f),
                        ) { Text("完成中心校准（已采 $centerCalibSampleCount）") }
                    }
                    TextButton(onClick = {
                        centerCalibActiveDeviceId = -1
                        draft = draft.copy(
                            deadzone = draft.deadzone.copy(
                                leftCenterX = 0f, leftCenterY = 0f, rightCenterX = 0f, rightCenterY = 0f,
                            ),
                        )
                        centerCalibFeedback = "已归零摇杆中心偏移"
                    }) { Text("归零") }
                }
                if (centerCalibFeedback.isNotEmpty()) {
                    Text(centerCalibFeedback, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodySmall)
                }

                HorizontalDivider()

                // B. Deadzone, Sensitivity & Curve calibration
                Text("2. 死区与灵敏度校准", style = MaterialTheme.typography.titleSmall)
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    SensitivityPreset.entries.forEach { preset ->
                        val selected = draft.deadzone.leftSensitivity == preset.leftSensitivity &&
                            draft.deadzone.rightSensitivity == preset.rightSensitivity &&
                            draft.deadzone.rightCurve == preset.rightCurve
                        FilterChip(
                            selected = selected,
                            onClick = {
                                draft = draft.copy(
                                    deadzone = draft.deadzone.copy(
                                        leftSensitivity = preset.leftSensitivity,
                                        rightSensitivity = preset.rightSensitivity,
                                        leftCurve = preset.leftCurve,
                                        rightCurve = preset.rightCurve,
                                    ),
                                )
                            },
                            label = { Text(preset.title) },
                        )
                    }
                }
                Text("左摇杆死区：${(draft.deadzone.leftDeadzone * 100).toInt()}% · 左灵敏度：${String.format(Locale.ROOT, "%.2f", draft.deadzone.leftSensitivity)}", style = MaterialTheme.typography.bodySmall)
                Slider(
                    value = draft.deadzone.leftDeadzone,
                    onValueChange = { v -> draft = draft.copy(deadzone = draft.deadzone.copy(leftDeadzone = v.coerceIn(0f, 0.5f))) },
                    valueRange = 0f..0.5f,
                )
                Slider(
                    value = draft.deadzone.leftSensitivity,
                    onValueChange = { v -> draft = draft.copy(deadzone = draft.deadzone.copy(leftSensitivity = v.coerceIn(0.4f, 2.0f))) },
                    valueRange = 0.4f..2.0f,
                )
                Text("右摇杆死区：${(draft.deadzone.rightDeadzone * 100).toInt()}% · 右灵敏度：${String.format(Locale.ROOT, "%.2f", draft.deadzone.rightSensitivity)} · 曲线：${String.format(Locale.ROOT, "%.2f", draft.deadzone.rightCurve)}", style = MaterialTheme.typography.bodySmall)
                Slider(
                    value = draft.deadzone.rightDeadzone,
                    onValueChange = { v -> draft = draft.copy(deadzone = draft.deadzone.copy(rightDeadzone = v.coerceIn(0f, 0.5f))) },
                    valueRange = 0f..0.5f,
                )
                Slider(
                    value = draft.deadzone.rightSensitivity,
                    onValueChange = { v -> draft = draft.copy(deadzone = draft.deadzone.copy(rightSensitivity = v.coerceIn(0.4f, 2.5f))) },
                    valueRange = 0.4f..2.5f,
                )
                Slider(
                    value = draft.deadzone.rightCurve,
                    onValueChange = { v -> draft = draft.copy(deadzone = draft.deadzone.copy(rightCurve = v.coerceIn(0.6f, 2.2f))) },
                    valueRange = 0.6f..2.2f,
                )
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text("反转左摇杆 Y 轴", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
                    Switch(
                        checked = draft.axes.leftY?.invert == true,
                        onCheckedChange = { inv ->
                            val axis = draft.axes.leftY?.axis ?: MotionEvent.AXIS_Y
                            draft = draft.copy(axes = draft.axes.copy(leftY = AxisBinding(axis, invert = inv)))
                        },
                    )
                }
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text("反转右摇杆 Y 轴", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
                    Switch(
                        checked = draft.axes.rightY?.invert == true,
                        onCheckedChange = { inv ->
                            val axis = draft.axes.rightY?.axis ?: report.resolvedAxes.rightY?.axis ?: MotionEvent.AXIS_RZ
                            draft = draft.copy(axes = draft.axes.copy(rightY = AxisBinding(axis, invert = inv)))
                        },
                    )
                }

                HorizontalDivider()

                // C. Trigger travel & hysteresis calibration
                Text("3. 扳机行程校准（适配限位锁 / 老化扳机 / 数字扳机）", style = MaterialTheme.typography.titleSmall)
                Text(
                    String.format(
                        Locale.ROOT,
                        "当前行程：LT %.0f%%~%.0f%% · RT %.0f%%~%.0f%% · 触发/释放 %.2f/%.2f",
                        draft.trigger.leftMinTravel * 100, draft.trigger.leftMaxTravel * 100,
                        draft.trigger.rightMinTravel * 100, draft.trigger.rightMaxTravel * 100,
                        draft.trigger.leftActivation, draft.trigger.leftRelease,
                    ),
                    fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.labelSmall,
                )
                val triggerActive = triggerCalibActiveDeviceId == cap.deviceId
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (!triggerActive) {
                        OutlinedButton(
                            onClick = {
                                triggerCalibrator.reset()
                                val snap = monitor.uncalibratedTelemetry(cap.deviceId)
                                triggerCalibrator.recordRest(snap.leftTrigger, snap.rightTrigger)
                                triggerCalibLeftPeak = snap.leftTrigger
                                triggerCalibRightPeak = snap.rightTrigger
                                triggerCalibActiveDeviceId = cap.deviceId
                                triggerCalibFeedback = "已记录松手底噪；请分别将 LT 与 RT 按到底，然后点「完成行程校准」…"
                            },
                            modifier = Modifier.weight(1f),
                        ) { Text("开始校准扳机行程") }
                    } else {
                        Button(
                            onClick = {
                                triggerCalibActiveDeviceId = -1
                                when (val res = triggerCalibrator.finish()) {
                                    is TriggerTravelCalibrationResult.Success -> {
                                        draft = TriggerTravelCalibrator.applyToProfile(draft, res)
                                        triggerCalibFeedback = if (res.digitalOnlyNotice.isNotEmpty()) {
                                            res.digitalOnlyNotice
                                        } else {
                                            String.format(
                                                Locale.ROOT,
                                                "扳机行程校准完成：LT %.0f%%~%.0f%%，RT %.0f%%~%.0f%%",
                                                draft.trigger.leftMinTravel * 100,
                                                draft.trigger.leftMaxTravel * 100,
                                                draft.trigger.rightMinTravel * 100,
                                                draft.trigger.rightMaxTravel * 100,
                                            )
                                        }
                                    }
                                    is TriggerTravelCalibrationResult.Rejected -> {
                                        triggerCalibFeedback = res.reason
                                    }
                                }
                            },
                            modifier = Modifier.weight(1f),
                        ) {
                            Text(
                                String.format(Locale.ROOT, "完成行程校准 (峰值 %.0f%%/%.0f%%)", triggerCalibLeftPeak * 100, triggerCalibRightPeak * 100),
                            )
                        }
                    }
                    TextButton(onClick = {
                        triggerCalibActiveDeviceId = -1
                        draft = draft.copy(
                            trigger = draft.trigger.copy(leftMinTravel = 0f, leftMaxTravel = 1f, rightMinTravel = 0f, rightMaxTravel = 1f),
                        )
                        triggerCalibFeedback = "已重置扳机行程为 0%~100%"
                    }) { Text("归零") }
                }
                Slider(
                    value = draft.trigger.leftActivation,
                    onValueChange = { act ->
                        val clampedAct = act.coerceIn(0.15f, 0.90f)
                        val clampedRel = draft.trigger.leftRelease.coerceAtMost((clampedAct - 0.05f).coerceAtLeast(0.05f))
                        draft = draft.copy(
                            trigger = draft.trigger.copy(
                                leftActivation = clampedAct,
                                leftRelease = clampedRel,
                                rightActivation = clampedAct,
                                rightRelease = clampedRel,
                            ),
                        )
                    },
                    valueRange = 0.15f..0.90f,
                )
                if (triggerCalibFeedback.isNotEmpty()) {
                    Text(triggerCalibFeedback, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodySmall)
                }

                HorizontalDivider()

                // D. Custom button mapping & guided sequential learning
                Text("4. 自定义按键映射与键盘型手柄学习", style = MaterialTheme.typography.titleSmall)
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text("确认此设备作为游戏手柄", style = MaterialTheme.typography.bodyMedium)
                        Text(
                            if (report.isSuspectedKeyboardGamepad) "疑似键盘型手柄必须由您确认并保存后才生效"
                            else "允许此设备参与游戏映射并应用本手柄独立配置",
                            style = MaterialTheme.typography.labelSmall,
                        )
                    }
                    Switch(checked = draft.confirmedAsGamepad, onCheckedChange = { draft = draft.copy(confirmedAsGamepad = it) })
                }
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text("启用自定义按键映射", Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                    Switch(checked = draft.enableLearnedButtons, onCheckedChange = { draft = draft.copy(enableLearnedButtons = it) })
                }
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text("互换 Nintendo A/B 与 X/Y 位置", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
                    Switch(
                        checked = draft.swapNintendoFace == true,
                        onCheckedChange = { swap -> draft = draft.copy(swapNintendoFace = swap) },
                    )
                }

                OutlinedButton(
                    onClick = {
                        val seq = listOf(
                            StandardButton.SOUTH, StandardButton.EAST, StandardButton.WEST, StandardButton.NORTH,
                            StandardButton.L1, StandardButton.R1, StandardButton.L2, StandardButton.R2,
                            StandardButton.START, StandardButton.BACK,
                        )
                        learningDeviceId = cap.deviceId
                        sequentialLearnQueue = seq.drop(1)
                        learningTargetButton = seq.first()
                        capturedLearnEvent = null
                        learningFeedback = "向导第 1/${seq.size} 键：请按下【${seq.first().label}】…"
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("一键依次学习常用 10 键（自动跳下一键）") }

                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    StandardButton.LEARNABLE_BUTTONS.forEach { btn ->
                        val bound = draft.buttons[btn]
                        val isLearning = learningTargetButton == btn && learningDeviceId == cap.deviceId
                        FilterChip(
                            selected = isLearning || bound != null,
                            onClick = {
                                learningDeviceId = cap.deviceId
                                sequentialLearnQueue = emptyList()
                                learningTargetButton = btn
                                capturedLearnEvent = null
                                learningFeedback = "请按下手柄上的【${btn.label}】实体按键…"
                            },
                            label = {
                                Text(if (bound != null) "${btn.name}:${bound.keyCode ?: "s${bound.scanCode}"}" else btn.name)
                            },
                        )
                    }
                }

                if (learningFeedback.isNotEmpty() && (learningDeviceId == cap.deviceId || learningDeviceId == -1)) {
                    Text(learningFeedback, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodySmall)
                }
                val captured = capturedLearnEvent
                val targetBtn = learningTargetButton
                if (targetBtn != null && learningDeviceId == cap.deviceId) {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(
                            enabled = captured != null,
                            onClick = {
                                val ev = captured ?: return@Button
                                val updatedButtons = draft.buttons.toMutableMap()
                                updatedButtons[targetBtn] = ButtonBinding(
                                    keyCode = ev.keyCode.takeIf { it > 0 },
                                    scanCode = ev.scanCode.takeIf { it > 0 },
                                )
                                draft = draft.copy(
                                    confirmedAsGamepad = true,
                                    enableLearnedButtons = true,
                                    buttons = updatedButtons,
                                )
                                capturedLearnEvent = null
                                if (sequentialLearnQueue.isNotEmpty()) {
                                    val next = sequentialLearnQueue.first()
                                    sequentialLearnQueue = sequentialLearnQueue.drop(1)
                                    learningTargetButton = next
                                    learningFeedback = "已绑定 ${targetBtn.name}，下一键：请按下【${next.label}】…"
                                } else {
                                    learningTargetButton = null
                                    learningFeedback = "已绑定 ${targetBtn.label} -> key=${ev.keyCode}（请点下方「保存本手柄配置」）"
                                }
                            },
                            modifier = Modifier.weight(1f),
                        ) { Text("确认绑定 ${targetBtn.name}") }
                        OutlinedButton(
                            onClick = {
                                val updatedButtons = draft.buttons.toMutableMap()
                                updatedButtons.remove(targetBtn)
                                draft = draft.copy(buttons = updatedButtons)
                                learningTargetButton = null
                                sequentialLearnQueue = emptyList()
                                capturedLearnEvent = null
                                learningFeedback = "已清除 ${targetBtn.label} 自定义映射"
                            },
                        ) { Text("清除此键") }
                        TextButton(onClick = {
                            learningTargetButton = null
                            sequentialLearnQueue = emptyList()
                            capturedLearnEvent = null
                            learningFeedback = ""
                        }) { Text("取消") }
                    }
                }

                HorizontalDivider()

                // E. Save / Reset independent per-device profile
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(
                        onClick = {
                            val toSave = draft.copy(
                                source = DeviceProfileSource.USER_CALIBRATED,
                                matchedModel = autoRecommended.controllerProfile.modelName,
                                updatedAtMs = System.currentTimeMillis(),
                            )
                            runCatching { profileStore.save(toSave) }
                                .onSuccess { onProfileChanged("已独立保存「${toSave.displayName}」的校准与映射配置") }
                                .onFailure { onProfileChanged("保存设备配置失败：${it.message ?: "请检查存储"}") }
                        },
                        modifier = Modifier.weight(1f),
                    ) { Text("保存本手柄配置") }
                    OutlinedButton(
                        onClick = {
                            profileStore.reset(sig)
                            draft = autoRecommended.profile
                            learningTargetButton = null
                            sequentialLearnQueue = emptyList()
                            capturedLearnEvent = null
                            centerCalibActiveDeviceId = -1
                            triggerCalibActiveDeviceId = -1
                            learningFeedback = ""
                            centerCalibFeedback = ""
                            triggerCalibFeedback = ""
                            onProfileChanged("已重置为自动匹配默认配置")
                        },
                        modifier = Modifier.weight(1f),
                    ) { Text("重置为自动匹配") }
                }
            }
        }
    }

    @Composable
    private fun StickCanvas(
        label: String,
        rawX: Float,
        rawY: Float,
        mappedX: Float,
        mappedY: Float,
        deadZone: Float,
    ) {
        val primary = MaterialTheme.colorScheme.primary
        val outline = MaterialTheme.colorScheme.outline
        Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(label, style = MaterialTheme.typography.labelMedium)
            Canvas(Modifier.size(116.dp)) {
                val r = size.minDimension / 2f - 6.dp.toPx()
                val c = center
                drawCircle(outline.copy(alpha = 0.4f), r, c, style = Stroke(2.dp.toPx()))
                drawCircle(PetitPadColors.WarningAmber.copy(alpha = 0.45f), r * deadZone, c, style = Stroke(1.5.dp.toPx()))
                drawLine(outline.copy(alpha = 0.25f), Offset(c.x - r, c.y), Offset(c.x + r, c.y))
                drawLine(outline.copy(alpha = 0.25f), Offset(c.x, c.y - r), Offset(c.x, c.y + r))
                val rawPos = Offset(c.x + rawX * r, c.y + rawY * r)
                val mappedPos = Offset(c.x + mappedX * r, c.y + mappedY * r)
                drawCircle(outline, 4.dp.toPx(), rawPos)
                drawCircle(primary, 7.dp.toPx(), mappedPos)
            }
            Text(
                String.format(Locale.ROOT, "原始 %+.2f,%+.2f", rawX, rawY),
                fontFamily = FontFamily.Monospace,
                style = MaterialTheme.typography.labelSmall,
            )
            Text(
                String.format(Locale.ROOT, "输出 %+.2f,%+.2f", mappedX, mappedY),
                fontFamily = FontFamily.Monospace,
                style = MaterialTheme.typography.labelSmall,
                color = primary,
            )
        }
    }
}
