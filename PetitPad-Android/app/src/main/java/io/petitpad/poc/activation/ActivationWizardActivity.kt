package io.petitpad.poc.activation

import android.Manifest
import android.content.Intent
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts.RequestPermission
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
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import io.petitpad.poc.backend.PadProbeService
import io.petitpad.poc.backend.UsageStatsHelper
import io.petitpad.poc.local.LocalPorts
import io.petitpad.poc.local.PairingReply
import io.petitpad.poc.local.isWifiConnected
import io.petitpad.poc.presentation.AdaptiveTwoPaneContent
import io.petitpad.poc.presentation.ControllerTestActivity
import io.petitpad.poc.presentation.DiagnosticsActivity
import io.petitpad.poc.presentation.PadEditor
import io.petitpad.poc.presentation.PetitCardShape
import io.petitpad.poc.presentation.PetitPadColors
import io.petitpad.poc.presentation.PetitPadTheme
import io.petitpad.poc.presentation.StatusPill
import io.petitpad.poc.presentation.StatusTone
import io.petitpad.poc.presentation.petitCardBorder
import io.petitpad.poc.presentation.petitCardColors
import io.petitpad.poc.presentation.rememberAppLayoutMetrics
import io.petitpad.poc.touch.EngineCapabilitySnapshot
import io.petitpad.poc.touch.EnginePreference
import io.petitpad.poc.touch.TouchEngineRuntime
import rikka.shizuku.Shizuku

class ActivationWizardActivity : ComponentActivity() {
    private lateinit var manager: ActivationManager
    private var showPairingDialog by mutableStateOf(false)
    private var showActivationDialog by mutableStateOf(false)
    private var bannerMessage by mutableStateOf("")
    private var usageAccessGranted by mutableStateOf(false)
    private var networkCallback: ConnectivityManager.NetworkCallback? = null

    private val notificationPermission = registerForActivityResult(RequestPermission()) { granted ->
        if (granted) {
            manager.startPairingDiscovery()
            openDeveloperSettings()
        } else {
            bannerMessage = "未开启通知权限，已为您展开下方配对码输入框。"
            manager.startPairingDiscovery()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        manager = ActivationRuntime.get(this)

        setContent {
            PetitPadTheme {
                Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                    WizardContent()
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        consumeBackgroundPairingSuccessIfAny()
    }

    override fun onStart() {
        super.onStart()
        registerWifiMonitor()
    }

    override fun onResume() {
        super.onResume()
        usageAccessGranted = UsageStatsHelper.hasUsageAccessPermission(this)
        consumeBackgroundPairingSuccessIfAny()
        manager.checkStatus(autoVerifyIfReady = false)
    }

    override fun onStop() {
        unregisterWifiMonitor()
        super.onStop()
    }

    private fun consumeBackgroundPairingSuccessIfAny() {
        if (manager.consumePendingPairingSuccess()) {
            PairingReply.cancelAllNotifications(this)
            showPairingDialog = true
        }
    }

    private fun registerWifiMonitor() {
        val cm = getSystemService(ConnectivityManager::class.java) ?: return
        val request = NetworkRequest.Builder()
            .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
            .build()
        var lastNetworkId: String? = null
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                val id = network.toString()
                if (lastNetworkId != null && lastNetworkId != id) {
                    runOnUiThread {
                        bannerMessage = "检测到 Wi-Fi 网络切换，正在重新确认无线调试连接…"
                        manager.onWifiNetworkChanged(true)
                    }
                } else if (lastNetworkId == null) {
                    lastNetworkId = id
                    runOnUiThread { manager.onWifiNetworkChanged(true) }
                }
                lastNetworkId = id
            }

            override fun onLost(network: Network) {
                runOnUiThread {
                    if (!isWifiConnected(this@ActivationWizardActivity)) {
                        bannerMessage = "Wi-Fi 已断开，无线调试需要保持 Wi-Fi 连接。"
                        manager.onWifiNetworkChanged(false)
                    }
                }
            }
        }
        networkCallback = cb
        runCatching { cm.registerNetworkCallback(request, cb) }
    }

    private fun unregisterWifiMonitor() {
        val cb = networkCallback ?: return
        networkCallback = null
        runCatching { getSystemService(ConnectivityManager::class.java)?.unregisterNetworkCallback(cb) }
    }

    private fun openDeveloperSettings() {
        val opened = runCatching {
            startActivity(Intent(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS))
            true
        }.getOrDefault(false)
        if (!opened) {
            runCatching { startActivity(Intent(Settings.ACTION_DEVICE_INFO_SETTINGS)) }
                .onFailure {
                    runCatching { startActivity(Intent(Settings.ACTION_SETTINGS)) }
                }
            bannerMessage = "未直接进入开发者选项，请先在「关于手机」中连续点击版本号 7 次开启开发者模式。"
        }
    }

    private fun openWifiSettings() {
        runCatching { startActivity(Intent(Settings.ACTION_WIFI_SETTINGS)) }
            .onFailure { runCatching { startActivity(Intent(Settings.ACTION_SETTINGS)) } }
    }

    private fun openAccessibilitySettings() {
        runCatching { startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) }
            .onFailure { runCatching { startActivity(Intent(Settings.ACTION_SETTINGS)) } }
    }

    private fun oemDeveloperGuide(): String {
        val brand = "${Build.MANUFACTURER} ${Build.BRAND}".lowercase()
        return when {
            "meizu" in brand -> "魅族 Flyme：设置 → 关于手机 → 连续点击「版本号」7 次 → 返回设置 → 辅助功能 → 开发者选项 → 开启「无线调试」。"
            "xiaomi" in brand || "redmi" in brand || "poco" in brand -> "小米 / HyperOS：设置 → 我的设备 → 全部参数与信息 → 连续点击「OS 版本」7 次 → 更多设置 → 开发者选项 → 开启「无线调试」与「USB 调试（安全设置）」。"
            "oppo" in brand || "oneplus" in brand || "realme" in brand -> "OPPO / 一加 / 真我：设置 → 关于本机 → 版本信息 → 连续点击「版本号」7 次 → 系统设置 → 开发者选项 → 开启「无线调试」与「禁止权限监控」。"
            "vivo" in brand || "iqoo" in brand -> "vivo / iQOO：设置 → 系统管理 → 关于手机 → 软件版本号连点 7 次 → 开发者选项 → 开启「无线调试」。"
            "huawei" in brand || "honor" in brand -> "华为 / 荣耀：设置 → 关于手机 → 连续点击「版本号」7 次 → 系统和更新 → 开发人员选项 → 开启「无线调试」。"
            "samsung" in brand -> "三星 One UI：设置 → 关于手机 → 软件信息 → 连续点击「编译编号」7 次 → 开发者选项 → 开启「无线调试」。"
            else -> "操作路径：设置 → 关于手机 → 连续点击「版本号」7 次 → 返回系统设置 → 开发者选项 → 开启「无线调试」。"
        }
    }

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun WizardContent() {
        val metrics = rememberAppLayoutMetrics()
        val snapshot by manager.state.collectAsState()
        val a11yService = PadProbeService.current.value
        val a11yReady = Build.VERSION.SDK_INT >= 34 && a11yService?.canPerformGesturesNow() == true
        val touchEngineManager = remember { TouchEngineRuntime.get(this) }

        val defaultTrack = remember {
            if (Build.VERSION.SDK_INT >= 34 && !snapshot.isReady) OnboardingSetupTrack.ACCESSIBILITY_FAST_TRACK
            else if (snapshot.backend == ActivationBackendMode.EXTERNAL_SHIZUKU) OnboardingSetupTrack.EXTERNAL_SHIZUKU
            else OnboardingSetupTrack.WIRELESS_ADB
        }
        var selectedTrack by rememberSaveable { mutableStateOf(defaultTrack) }
        var manualStepOverride by remember { mutableIntStateOf(0) }
        var manualPairingPort by remember { mutableStateOf("") }
        var manualPairingCode by remember { mutableStateOf("") }
        var manualConnectPort by remember { mutableStateOf("") }
        var showManualPairing by remember { mutableStateOf(false) }
        var showManualConnect by remember { mutableStateOf(false) }

        LaunchedEffect(a11yReady, snapshot.isReady) {
            if (a11yReady || snapshot.isReady) {
                OnboardingPreferences.markCompleted(this@ActivationWizardActivity)
            }
        }

        LaunchedEffect(manager) {
            manager.events.collect { event ->
                when (event) {
                    ActivationEvent.ShowPairingSuccess -> {
                        manager.consumePendingPairingSuccess()
                        PairingReply.cancelAllNotifications(this@ActivationWizardActivity)
                        manualPairingCode = ""
                        showPairingDialog = true
                    }
                    ActivationEvent.ShowActivationSuccess -> {
                        OnboardingPreferences.markCompleted(this@ActivationWizardActivity)
                        showActivationDialog = true
                    }
                    is ActivationEvent.ErrorNotice -> {
                        bannerMessage = event.message
                    }
                }
            }
        }

        val currentStep = if (manualStepOverride in 1..5) manualStepOverride else snapshot.currentWizardStep

        Column(Modifier.fillMaxSize().systemBarsPadding().imePadding()) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = metrics.horizontalPaddingDp.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text("首次激活向导", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
                    Text(
                        "Android ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT}) · 无需电脑与 Root",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                TextButton(onClick = { finish() }) { Text("关闭") }
            }
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)

            AdaptiveTwoPaneContent(
                metrics = metrics,
                leftWeight = 0.44f,
                rightWeight = 0.56f,
                leftPane = {
                    // Track Selection Card (Fast-Track Accessibility on API 34+ vs Wireless ADB vs Shizuku)
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = PetitCardShape,
                        colors = petitCardColors(),
                        border = petitCardBorder(),
                    ) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                            Text("选择激活方式", style = MaterialTheme.typography.titleMedium)
                            val tracks = buildList {
                                if (Build.VERSION.SDK_INT >= 34) add(OnboardingSetupTrack.ACCESSIBILITY_FAST_TRACK)
                                add(OnboardingSetupTrack.WIRELESS_ADB)
                                add(OnboardingSetupTrack.EXTERNAL_SHIZUKU)
                            }
                            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                tracks.forEach { track ->
                                    FilterChip(
                                        selected = selectedTrack == track,
                                        onClick = {
                                            selectedTrack = track
                                            manualStepOverride = 0
                                            bannerMessage = ""
                                            when (track) {
                                                OnboardingSetupTrack.ACCESSIBILITY_FAST_TRACK -> {
                                                    touchEngineManager.setPreference(
                                                        EnginePreference.ACCESSIBILITY,
                                                        EngineCapabilitySnapshot(
                                                            apiLevel = Build.VERSION.SDK_INT,
                                                            accessibilityServiceConnected = a11yService != null,
                                                            accessibilityJoystickCapable = Build.VERSION.SDK_INT >= 34,
                                                            accessibilityGestureCapable = a11yReady,
                                                            wirelessAdbReady = snapshot.backend == ActivationBackendMode.BUILT_IN_ADB && snapshot.isReady,
                                                            shizukuReady = snapshot.backend == ActivationBackendMode.EXTERNAL_SHIZUKU && snapshot.isReady,
                                                        ),
                                                    )
                                                }
                                                OnboardingSetupTrack.WIRELESS_ADB -> {
                                                    manager.selectBackend(ActivationBackendMode.BUILT_IN_ADB)
                                                    manager.checkStatus()
                                                }
                                                OnboardingSetupTrack.EXTERNAL_SHIZUKU -> {
                                                    manager.selectBackend(ActivationBackendMode.EXTERNAL_SHIZUKU)
                                                    manager.checkStatus()
                                                }
                                            }
                                        },
                                        label = { Text(track.title) },
                                    )
                                }
                            }
                            Text(
                                text = selectedTrack.subtitle,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }

                    // Progress Stepper Card
                    if (selectedTrack == OnboardingSetupTrack.ACCESSIBILITY_FAST_TRACK) {
                        val fastStep = if (a11yReady) 2 else 1
                        Card(
                            modifier = Modifier.fillMaxWidth(),
                            shape = PetitCardShape,
                            colors = petitCardColors(),
                            border = petitCardBorder(),
                        ) {
                            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                    Text("极速激活进度", Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
                                    StatusPill(
                                        text = if (a11yReady) "已就绪" else "第 $fastStep / 2 步",
                                        tone = if (a11yReady) StatusTone.SUCCESS else StatusTone.INFO,
                                    )
                                }
                                LinearProgressIndicator(
                                    progress = { if (a11yReady) 1f else 0.5f },
                                    modifier = Modifier.fillMaxWidth(),
                                )
                                CheckLine("1. 开启 Petit Planet 无障碍服务", a11yService != null)
                                CheckLine("2. 验证连续多指手势能力", a11yReady)
                                CheckLine("3. 可选：使用情况权限（防后台卡键）", usageAccessGranted)
                            }
                        }
                    } else {
                        Card(
                            modifier = Modifier.fillMaxWidth(),
                            shape = PetitCardShape,
                            colors = petitCardColors(),
                            border = petitCardBorder(),
                        ) {
                            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Text("第 $currentStep 步（共 5 步）· ${stepTitle(currentStep)}", style = MaterialTheme.typography.titleMedium)
                                    Text("${currentStep * 20}%", style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.primary)
                                }
                                LinearProgressIndicator(
                                    progress = { currentStep / 5f },
                                    modifier = Modifier.fillMaxWidth(),
                                )
                                StepDotsRow(currentStep = currentStep)
                            }
                        }
                    }

                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        OutlinedButton(
                            onClick = {
                                manualStepOverride = 0
                                bannerMessage = ""
                                manager.checkStatus()
                            },
                            enabled = !snapshot.isBusy,
                            modifier = Modifier.weight(1f),
                        ) { Text("重新检测") }
                        OutlinedButton(
                            onClick = { startActivity(Intent(this@ActivationWizardActivity, DiagnosticsActivity::class.java)) },
                            modifier = Modifier.weight(1f),
                        ) { Text("故障排查") }
                    }
                },
                rightPane = {
                    if (selectedTrack == OnboardingSetupTrack.ACCESSIBILITY_FAST_TRACK) {
                        AccessibilityFastTrackCard(a11yService != null, a11yReady)
                    } else {
                        val errorText = bannerMessage.ifEmpty { snapshot.lastError }
                        if (errorText.isNotEmpty() && snapshot.state != ActivationState.ACTIVE) {
                            ErrorRepairCard(
                                message = errorText,
                                snapshot = snapshot,
                                onOpenWifi = ::openWifiSettings,
                                onOpenDev = ::openDeveloperSettings,
                                onShowManualPairing = {
                                    showManualPairing = true
                                    manualStepOverride = 3
                                },
                                onShowManualConnect = {
                                    showManualConnect = true
                                    manualStepOverride = 4
                                },
                                onRePair = {
                                    manualStepOverride = 3
                                    bannerMessage = ""
                                    manager.resetCredentials()
                                },
                                onSwitchBuiltIn = {
                                    selectedTrack = OnboardingSetupTrack.WIRELESS_ADB
                                    manualStepOverride = 0
                                    bannerMessage = ""
                                    manager.selectBackend(ActivationBackendMode.BUILT_IN_ADB)
                                    manager.checkStatus()
                                },
                            )
                        }

                        Card(
                            modifier = Modifier.fillMaxWidth(),
                            shape = PetitCardShape,
                            colors = petitCardColors(),
                            border = petitCardBorder(),
                        ) {
                            Column(
                                Modifier
                                    .fillMaxWidth()
                                    .padding(18.dp),
                                verticalArrangement = Arrangement.spacedBy(12.dp),
                            ) {
                                when (currentStep) {
                                    1 -> StepDeveloperOptions(snapshot, onSkipNext = { manualStepOverride = 2 })
                                    2 -> StepWirelessDebugging(snapshot, onSkipNext = { manualStepOverride = 3 })
                                    3 -> StepPairing(
                                        snapshot = snapshot,
                                        showManual = showManualPairing,
                                        onToggleManual = { showManualPairing = !showManualPairing },
                                        portInput = manualPairingPort,
                                        onPortChange = { manualPairingPort = it.filter(Char::isDigit).take(5) },
                                        codeInput = manualPairingCode,
                                        onCodeChange = { manualPairingCode = it.filter(Char::isDigit).take(6) },
                                        onClearCode = { manualPairingCode = "" },
                                    )
                                    4 -> StepStartService(
                                        snapshot = snapshot,
                                        showManualPort = showManualConnect,
                                        onToggleManual = { showManualConnect = !showManualConnect },
                                        portInput = manualConnectPort,
                                        onPortChange = { manualConnectPort = it.filter(Char::isDigit).take(5) },
                                    )
                                    else -> StepComplete()
                                }
                            }
                        }

                        if (snapshot.hasCredentials) {
                            TextButton(
                                onClick = {
                                    manualStepOverride = 0
                                    bannerMessage = ""
                                    manager.resetCredentials()
                                },
                                enabled = !snapshot.isBusy,
                            ) { Text("清除本机配对并重新配对") }
                        }
                    }
                    Spacer(Modifier.height(16.dp))
                },
            )
        }

        if (showPairingDialog) {
            SuccessFeedbackDialog(
                kind = SuccessFeedbackKind.PAIRING_SUCCESS,
                onPrimaryAction = {
                    showPairingDialog = false
                    manualStepOverride = 4
                    manager.activateService()
                },
                onDismiss = {
                    showPairingDialog = false
                    manualStepOverride = 4
                },
            )
        }

        if (showActivationDialog) {
            SuccessFeedbackDialog(
                kind = SuccessFeedbackKind.ACTIVATION_SUCCESS,
                onPrimaryAction = {
                    showActivationDialog = false
                    manualStepOverride = 5
                },
                onDismiss = {
                    showActivationDialog = false
                    manualStepOverride = 5
                },
            )
        }
    }

    @Composable
    private fun AccessibilityFastTrackCard(serviceConnected: Boolean, gestureReady: Boolean) {
        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = PetitCardShape,
            colors = petitCardColors(),
            border = petitCardBorder(),
        ) {
            Column(Modifier.padding(18.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                if (gestureReady) {
                    StepComplete()
                } else {
                    Text("一步开启 Android 14+ 无障碍引擎", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                    Text(
                        "无需开启开发者选项、无需无线调试、也无需连接电脑。开启后支持全触控手柄游玩、游戏内操作提示条与 R3 菜单虚拟光标。",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    Text(
                        "若系统弹出「受限设置」拦截提示：请前往「系统设置 → 应用管理 → Petit Planet → 右上角更多 → 允许受限设置」，然后再返回开启无障碍开关。",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Button(
                        onClick = ::openAccessibilitySettings,
                        modifier = Modifier.fillMaxWidth().height(48.dp),
                    ) { Text(if (serviceConnected) "重新检查无障碍手势权限" else "前往开启 Petit Planet 无障碍服务") }
                    if (!usageAccessGranted) {
                        OutlinedButton(
                            onClick = { startActivity(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS)) },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text("可选：授予使用情况访问权限（切出游戏更稳）") }
                    }
                }
            }
        }
    }

    @Composable
    private fun StepDotsRow(currentStep: Int) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            for (step in 1..5) {
                val done = step < currentStep || (currentStep == 5 && step == 5)
                val active = step == currentStep
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    if (done) {
                        SmallGreenCheckIcon()
                    } else {
                        Box(
                            modifier = Modifier
                                .size(20.dp)
                                .background(
                                    color = if (active) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.surfaceVariant,
                                    shape = CircleShape,
                                ),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                text = step.toString(),
                                style = MaterialTheme.typography.labelSmall,
                                color = if (active) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    Text(
                        text = shortStepName(step),
                        style = MaterialTheme.typography.labelSmall,
                        color = if (active || done) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }

    @Composable
    private fun SmallGreenCheckIcon() {
        Canvas(modifier = Modifier.size(20.dp)) {
            drawCircle(color = PetitPadColors.SuccessGreen, radius = size.minDimension / 2f)
            val check = Path().apply {
                moveTo(size.width * 0.27f, size.height * 0.52f)
                lineTo(size.width * 0.44f, size.height * 0.69f)
                lineTo(size.width * 0.74f, size.height * 0.34f)
            }
            drawPath(
                path = check,
                color = Color.White,
                style = Stroke(width = 2.2.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round),
            )
        }
    }

    @Composable
    private fun ErrorRepairCard(
        message: String,
        snapshot: ActivationSnapshot,
        onOpenWifi: () -> Unit,
        onOpenDev: () -> Unit,
        onShowManualPairing: () -> Unit,
        onShowManualConnect: () -> Unit,
        onRePair: () -> Unit,
        onSwitchBuiltIn: () -> Unit,
    ) {
        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(14.dp),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.errorContainer),
        ) {
            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(message, color = MaterialTheme.colorScheme.onErrorContainer, style = MaterialTheme.typography.bodyMedium)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    when {
                        !snapshot.wifiConnected -> OutlinedButton(onClick = onOpenWifi) { Text("前往 Wi-Fi 设置") }
                        snapshot.state == ActivationState.PERMISSION_REVOKED -> OutlinedButton(onClick = onRePair) { Text("重新配对") }
                        snapshot.backend == ActivationBackendMode.EXTERNAL_SHIZUKU && !snapshot.shizukuRunning -> {
                            OutlinedButton(onClick = onSwitchBuiltIn) { Text("改用内置无线调试") }
                        }
                        snapshot.state == ActivationState.WAITING_FOR_PAIRING -> {
                            OutlinedButton(onClick = onOpenDev) { Text("打开无线调试") }
                            OutlinedButton(onClick = onShowManualPairing) { Text("手动填端口") }
                        }
                        else -> {
                            OutlinedButton(onClick = onOpenDev) { Text("检查无线调试") }
                            OutlinedButton(onClick = onShowManualConnect) { Text("手动填连接端口") }
                        }
                    }
                }
            }
        }
    }

    @Composable
    private fun StepDeveloperOptions(snapshot: ActivationSnapshot, onSkipNext: () -> Unit) {
        val statusText = when (snapshot.developerOptionsEnabled) {
            true -> "当前状态：已开启（将自动进入下一步）"
            false -> "当前状态：尚未开启"
            null -> "当前状态：待确认"
        }
        Text("首次启用无线调试映射需先开启「开发者选项」，全程在手机上即可完成，无需电脑或 Root。", style = MaterialTheme.typography.bodyMedium)
        Text(statusText, style = MaterialTheme.typography.titleSmall, color = MaterialTheme.colorScheme.primary)
        Text(oemDeveloperGuide(), style = MaterialTheme.typography.bodySmall)
        Button(onClick = ::openDeveloperSettings, modifier = Modifier.fillMaxWidth()) {
            Text("前往系统设置")
        }
        if (snapshot.developerOptionsEnabled != false) {
            TextButton(onClick = onSkipNext) { Text("我已开启，下一步") }
        }
    }

    @Composable
    private fun StepWirelessDebugging(snapshot: ActivationSnapshot, onSkipNext: () -> Unit) {
        val wifiText = if (snapshot.wifiConnected) "已连接" else "未连接（请先连接 Wi-Fi）"
        val debugText = when (snapshot.wirelessDebuggingEnabled) {
            true -> "已开启"
            false -> "未开启"
            null -> "待确认（请在开发者选项中确认已打开）"
        }
        Text("请在连接可信 Wi-Fi 后开启「无线调试」。无线调试仅用于在本机启动手柄映射服务，不会上传任何数据。")
        Text("Wi-Fi 状态：$wifiText", style = MaterialTheme.typography.bodyMedium)
        Text("无线调试：$debugText", style = MaterialTheme.typography.bodyMedium)
        if (!snapshot.wifiConnected) {
            Button(onClick = ::openWifiSettings, modifier = Modifier.fillMaxWidth()) {
                Text("连接 Wi-Fi")
            }
        }
        Button(onClick = ::openDeveloperSettings, modifier = Modifier.fillMaxWidth()) {
            Text("跳转无线调试设置")
        }
        TextButton(onClick = onSkipNext) { Text("已开启无线调试，下一步") }
    }

    @Composable
    private fun StepPairing(
        snapshot: ActivationSnapshot,
        showManual: Boolean,
        onToggleManual: () -> Unit,
        portInput: String,
        onPortChange: (String) -> Unit,
        codeInput: String,
        onCodeChange: (String) -> Unit,
        onClearCode: () -> Unit,
    ) {
        if (snapshot.backend == ActivationBackendMode.EXTERNAL_SHIZUKU) {
            Text("当前为外部 Shizuku 模式。请先启动 Shizuku 服务并授予 PetitPad 权限。")
            Text(
                "Shizuku：${if (snapshot.shizukuInstalled) "已安装" else "未安装"} · " +
                    "运行状态：${if (snapshot.shizukuRunning) "运行中" else "未启动"} · " +
                    "授权：${if (snapshot.shizukuAuthorized) "已授权" else "未授权"}",
            )
            if (snapshot.shizukuRunning && !snapshot.shizukuAuthorized) {
                Button(
                    onClick = { runCatching { Shizuku.requestPermission(102) } },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("授权 PetitPad") }
            } else {
                Button(
                    onClick = {
                        packageManager.getLaunchIntentForPackage("moe.shizuku.privileged.api")?.let(::startActivity)
                            ?: run { bannerMessage = "未安装 Shizuku，建议切回「内置无线调试」直接完成激活。" }
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("打开 Shizuku") }
            }
            return
        }

        Text("点击下方按钮后，在系统「无线调试」中点「使用配对码配对设备」，保持弹窗打开并下拉通知栏，在 PetitPad 通知里输入六位配对码即可自动完成。")
        val phaseLabel = when (snapshot.state) {
            ActivationState.DISCOVERING_PAIRING_SERVICE -> "当前状态：正在自动查找配对服务…"
            ActivationState.WAITING_FOR_PAIRING -> "当前状态：等待输入六位配对码"
            ActivationState.PAIRING -> "当前状态：正在配对设备…"
            ActivationState.PAIRED -> "当前状态：已完成配对"
            else -> "当前状态：等待开始配对"
        }
        Text(phaseLabel, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.titleSmall)

        Button(
            onClick = {
                bannerMessage = ""
                if (snapshot.notificationsEnabled) {
                    manager.startPairingDiscovery()
                    openDeveloperSettings()
                } else {
                    notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
                }
            },
            enabled = !snapshot.isBusy,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text("发送配对通知并打开设置")
        }

        TextButton(onClick = onToggleManual) {
            Text(if (showManual) "收起应用内输入" else "通知栏不可用或自动发现失败？改用应用内输入")
        }

        if (showManual || !snapshot.notificationsEnabled) {
            OutlinedTextField(
                value = codeInput,
                onValueChange = onCodeChange,
                singleLine = true,
                label = { Text("输入六位配对码（保留前导零）") },
                visualTransformation = PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = portInput,
                onValueChange = onPortChange,
                singleLine = true,
                label = { Text("配对端口（自动发现失败时填写）") },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                modifier = Modifier.fillMaxWidth(),
            )
            Button(
                onClick = {
                    val code = codeInput
                    val port = LocalPorts.parse(portInput)
                    onClearCode()
                    bannerMessage = ""
                    manager.submitPairingCode(code, manualPort = port)
                },
                enabled = !snapshot.isBusy && LocalPorts.pairingCode(codeInput) != null,
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("确认配对")
            }
        }
    }

    @Composable
    private fun StepStartService(
        snapshot: ActivationSnapshot,
        showManualPort: Boolean,
        onToggleManual: () -> Unit,
        portInput: String,
        onPortChange: (String) -> Unit,
    ) {
        Text("正在启动手柄映射服务并验证系统输入权限，验证通过后即可开始游戏。")
        CheckLine("设备配对 / 授权", snapshot.hasCredentials || (snapshot.backend == ActivationBackendMode.EXTERNAL_SHIZUKU && snapshot.shizukuAuthorized))
        CheckLine("输入服务连接", snapshot.serviceConnectionStatus == CapabilityState.VERIFIED)
        CheckLine("按键输出能力", snapshot.keyOutputStatus == CapabilityState.VERIFIED)
        CheckLine("触控输出能力（进游戏后验证）", snapshot.touchOutputStatus == CapabilityState.VERIFIED)
        CheckLine("目标游戏窗口（进游戏后验证）", snapshot.targetWindowStatus == CapabilityState.VERIFIED)

        if (snapshot.isBusy) {
            LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
        }
        if (snapshot.detail.isNotEmpty()) {
            Text(snapshot.detail, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodyMedium)
        }

        Button(
            onClick = {
                bannerMessage = ""
                manager.activateService(manualPort = LocalPorts.parse(portInput))
            },
            enabled = !snapshot.isBusy,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text(if (snapshot.isBusy) "正在启动并验证…" else "启动映射服务")
        }

        if (snapshot.backend == ActivationBackendMode.BUILT_IN_ADB) {
            TextButton(onClick = onToggleManual) {
                Text(if (showManualPort) "收起手动端口" else "自动连接失败？手动填写无线调试主页端口")
            }
            if (showManualPort) {
                OutlinedTextField(
                    value = portInput,
                    onValueChange = onPortChange,
                    singleLine = true,
                    label = { Text("无线调试主页连接端口") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
    }

    @Composable
    private fun StepComplete() {
        Column(
            modifier = Modifier.fillMaxWidth(),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Canvas(modifier = Modifier.size(56.dp)) {
                drawCircle(color = PetitPadColors.SuccessGreen, radius = size.minDimension / 2f)
                val check = Path().apply {
                    moveTo(size.width * 0.27f, size.height * 0.52f)
                    lineTo(size.width * 0.44f, size.height * 0.68f)
                    lineTo(size.width * 0.74f, size.height * 0.35f)
                }
                drawPath(
                    path = check,
                    color = Color.White,
                    style = Stroke(width = 5.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round),
                )
            }
            Text("激活成功", style = MaterialTheme.typography.headlineSmall)
            Text("手柄映射服务已准备就绪，现在可以连接手柄并测试按键与双摇杆。", style = MaterialTheme.typography.bodyMedium)
            Button(
                onClick = {
                    startActivity(Intent(this@ActivationWizardActivity, ControllerTestActivity::class.java))
                },
                modifier = Modifier.fillMaxWidth(),
            ) { Text("连接并校准手柄") }
            OutlinedButton(
                onClick = { startActivity(Intent(Settings.ACTION_BLUETOOTH_SETTINGS)) },
                modifier = Modifier.fillMaxWidth(),
            ) { Text("前往蓝牙设置连接手柄") }
            OutlinedButton(
                onClick = { startActivity(Intent(this@ActivationWizardActivity, PadEditor::class.java)) },
                modifier = Modifier.fillMaxWidth(),
            ) { Text("查看或编辑《星布谷地》键位") }
            TextButton(onClick = { finish() }, modifier = Modifier.fillMaxWidth()) {
                Text("返回首页开始使用")
            }
        }
    }

    @Composable
    private fun CheckLine(label: String, passed: Boolean) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(label, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
            if (passed) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    SmallGreenCheckIcon()
                    Text("已通过", color = PetitPadColors.SuccessGreen, style = MaterialTheme.typography.labelLarge)
                }
            } else {
                Text("待验证", color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.labelLarge)
            }
        }
    }

    private fun stepTitle(step: Int): String = when (step) {
        1 -> "开启开发者选项"
        2 -> "开启无线调试"
        3 -> "完成设备配对"
        4 -> "启动映射服务"
        else -> "激活完成"
    }

    private fun shortStepName(step: Int): String = when (step) {
        1 -> "开发者"
        2 -> "调试"
        3 -> "配对"
        4 -> "启动"
        else -> "完成"
    }
}
