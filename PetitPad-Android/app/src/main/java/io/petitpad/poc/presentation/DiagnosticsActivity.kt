package io.petitpad.poc.presentation

import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts.CreateDocument
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.core.net.toUri
import io.petitpad.poc.activation.ActivationRuntime
import io.petitpad.poc.activation.ActivationSnapshot
import io.petitpad.poc.activation.ActivationWizardActivity
import io.petitpad.poc.backend.PadProbeService
import io.petitpad.poc.backend.ShizukuProbe
import io.petitpad.poc.backend.UsageStatsHelper
import io.petitpad.poc.controller.ControllerMonitor
import io.petitpad.poc.overlay.OverlayService
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.ProfileRepository
import io.petitpad.poc.profile.ScreenCoordMapper
import io.petitpad.poc.touch.EngineCapabilitySnapshot
import io.petitpad.poc.touch.EnginePreference
import io.petitpad.poc.touch.TouchEngineRuntime

object DiagnosticsLogBuffer {
    private const val MAX_ENTRIES = 50
    private val entries = ArrayDeque<String>()

    @Synchronized
    fun record(category: String, summary: String) {
        // Strip potential 6-digit pairing codes or secrets defensively
        val sanitized = summary.replace(Regex("\\b\\d{6}\\b"), "******")
        val ts = android.os.SystemClock.elapsedRealtime()
        if (entries.size >= MAX_ENTRIES) entries.removeFirst()
        entries.addLast("[${ts}ms][$category] $sanitized")
    }

    @Synchronized
    fun snapshot(): List<String> = entries.toList()
}

class DiagnosticsActivity : ComponentActivity() {
    private lateinit var monitor: ControllerMonitor
    private lateinit var shizuku: ShizukuProbe
    private var notice by mutableStateOf("")
    private var overlayGranted by mutableStateOf(false)
    private var usageGranted by mutableStateOf(false)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        monitor = ControllerMonitor(this).also { it.start() }
        shizuku = ShizukuProbe(this).also { it.start() }
        setContent {
            PetitPadTheme {
                Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                    DiagnosticsScreen()
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        monitor.refresh()
        shizuku.refresh()
        overlayGranted = Settings.canDrawOverlays(this)
        usageGranted = UsageStatsHelper.hasUsageAccessPermission(this)
    }

    override fun onDestroy() {
        monitor.stop()
        shizuku.stop()
        super.onDestroy()
    }

    private fun buildSanitizedReport(snapshot: ActivationSnapshot, health: SystemHealthReport): String {
        val controllers = monitor.readings.value
        val profile = runCatching { ProfileRepository(this).read() }.getOrNull()
        return buildString {
            val engineState = TouchEngineRuntime.get(this@DiagnosticsActivity).state.value
            val a11y = PadProbeService.engineStatus.value
            val bounds = windowManager.maximumWindowMetrics.bounds
            val longSide = maxOf(bounds.width(), bounds.height()).coerceAtLeast(1)
            val shortSide = minOf(bounds.width(), bounds.height()).coerceAtLeast(1)
            val layout = ScreenCoordMapper.detectLayoutProfile(ContentRect(0f, 0f, longSide.toFloat(), shortSide.toFloat()))
            appendLine("=== Petit Planet Android 脱敏诊断报告 ===")
            appendLine("Device: ${Build.MANUFACTURER} ${Build.MODEL} (${Build.BRAND})")
            appendLine("Android: ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT})")
            appendLine("Screen: ${longSide}x${shortSide} (${ScreenCoordMapper.formatAspectRatio(longSide, shortSide)}, ${layout.title})")
            appendLine("HealthScore: ${health.readinessScore}/100 (${health.headline})")
            appendLine("EnginePreference: ${engineState.preference.name} | ActiveEngine: ${engineState.activeEngine.name} | Switches: ${engineState.switchCount}")
            appendLine("A11yServiceConnected: ${a11y.serviceConnected} | A11yMappingActive: ${a11y.mappingActive} | TargetFg: ${a11y.targetForeground} | Cursor: ${a11y.menuCursorActive}")
            appendLine("A11yGestures: dispatched=${a11y.metrics.dispatchedBatches} completed=${a11y.metrics.completedBatches} cancelled=${a11y.metrics.cancelledBatches} activeSlots=${a11y.metrics.activeSlots}")
            appendLine("Permissions: overlay=$overlayGranted usageStats=$usageGranted notifications=${snapshot.notificationsEnabled}")
            appendLine("Build: ${Build.DISPLAY}")
            appendLine("Backend: ${snapshot.backend.name}")
            appendLine("ActivationState: ${snapshot.state.name}")
            appendLine("WiFiConnected: ${snapshot.wifiConnected}")
            appendLine("HasCredentials: ${snapshot.hasCredentials}")
            appendLine("ServiceUid: ${snapshot.serviceUid ?: "none"}")
            appendLine("ServiceConnection: ${snapshot.serviceConnectionStatus.name}")
            appendLine("KeyOutput: ${snapshot.keyOutputStatus.name}")
            appendLine("TouchOutput: ${snapshot.touchOutputStatus.name}")
            appendLine("TargetWindow: ${snapshot.targetWindowStatus.name}")
            appendLine("MappingRunning: ${snapshot.mappingRunning}")
            appendLine("ControllersDetected: ${controllers.size}")
            controllers.forEach { c ->
                appendLine("  - ${c.profile.modelName} [${ControllerMonitor.usbId(c.vendor, c.product)}] (${c.transport})")
            }
            appendLine("SelectedProfile: ${profile?.packageName ?: "error"} (${profile?.mode?.name ?: "n/a"})")
            appendLine("--- Permission Checks ---")
            health.permissions.forEach { p ->
                appendLine("  [${p.status.name}] ${p.id}: ${p.detail}")
            }
            appendLine("--- Detected Faults (${health.faults.size}) ---")
            health.faults.forEach { f ->
                appendLine("  [${f.severity.name}] ${f.id}: ${f.title} | ${f.cause}")
            }
            if (snapshot.lastError.isNotEmpty()) {
                appendLine("LastErrorSummary: ${snapshot.lastError}")
            }
            appendLine("--- Recent Events ---")
            val logs = DiagnosticsLogBuffer.snapshot()
            if (logs.isEmpty()) appendLine("(none)")
            else logs.forEach { appendLine(it) }
        }
    }

    private fun oemBackgroundAdvice(): String {
        val brand = "${Build.MANUFACTURER} ${Build.BRAND}".lowercase()
        return when {
            "meizu" in brand -> "魅族 Flyme：请在「手机管家 → 权限管理 → 后台管理」中将 PetitPad 设为「允许后台运行」，并在电池设置中关闭智能冻结；若系统提示无线调试端口变化，返回首页点“重新连接”即可。"
            "xiaomi" in brand || "redmi" in brand -> "小米 / HyperOS：在应用信息中开启「自启动」并将省电策略设为「无限制」，开发者选项中需同时开启「USB 调试（安全设置）」。"
            "oppo" in brand || "oneplus" in brand || "realme" in brand -> "OPPO / 一加：在电池管理中允许 PetitPad 后台运行，开发者选项中开启「禁止权限监控」。"
            "huawei" in brand || "honor" in brand -> "华为 / 荣耀：在「应用启动管理」中将 PetitPad 改为手动管理，允许后台活动。"
            else -> "通用建议：在系统电池优化中将 PetitPad 设为不受限制，游戏期间保持 Wi-Fi 与无线调试开启。"
        }
    }

    @Composable
    private fun DiagnosticsScreen() {
        val metrics = rememberAppLayoutMetrics()
        val manager = ActivationRuntime.get(this)
        val snapshot by manager.state.collectAsState()
        val touchEngineManager = remember { TouchEngineRuntime.get(this) }
        val engineState by touchEngineManager.state.collectAsState()
        val a11yStatus by PadProbeService.engineStatus.collectAsState()
        val a11yService = PadProbeService.current.value
        val shizukuStatus = shizuku.status.value
        val controllers = monitor.readings.value

        val capabilities = EngineCapabilitySnapshot(
            apiLevel = Build.VERSION.SDK_INT,
            accessibilityServiceConnected = a11yService != null,
            accessibilityJoystickCapable = Build.VERSION.SDK_INT >= 34,
            accessibilityGestureCapable = a11yService?.canPerformGesturesNow() == true,
            wirelessAdbReady = snapshot.isReady,
            shizukuReady = shizukuStatus.running && shizukuStatus.authorized,
            targetGameForeground = a11yStatus.targetForeground,
        )
        val resolution = touchEngineManager.resolve(capabilities, engineState.preference)
        val health = SystemHealthEvaluator.evaluate(
            SystemHealthInput(
                apiLevel = Build.VERSION.SDK_INT,
                enginePreference = engineState.preference,
                selectedEngine = resolution.selectedEngine,
                activationBackend = snapshot.backend,
                activationState = snapshot.state,
                activationReady = snapshot.isReady,
                accessibilityConnected = a11yService != null,
                accessibilityGestureCapable = a11yService?.canPerformGesturesNow() == true,
                overlayPermissionGranted = overlayGranted,
                usageAccessGranted = usageGranted,
                notificationsEnabled = snapshot.notificationsEnabled,
                wifiConnected = snapshot.wifiConnected,
                developerOptionsEnabled = snapshot.developerOptionsEnabled,
                wirelessDebuggingEnabled = snapshot.wirelessDebuggingEnabled,
                hasAdbCredentials = snapshot.hasCredentials,
                shizukuRunning = shizukuStatus.running,
                shizukuAuthorized = shizukuStatus.authorized,
                connectedControllerCount = controllers.size,
                verifiedControllerInput = controllers.any { it.inputVerified },
                suspectedKeyboardGamepadCount = monitor.suspectedKeyboardGamepads.value.size,
                lastActivationError = snapshot.lastError,
                cancelledAccessibilityBatches = a11yStatus.metrics.cancelledBatches,
            ),
        )

        fun executeRepair(action: RepairActionKind) {
            when (action) {
                RepairActionKind.NONE -> Unit
                RepairActionKind.OPEN_ACCESSIBILITY -> startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
                RepairActionKind.OPEN_OVERLAY -> startActivity(
                    Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, "package:$packageName".toUri()),
                )
                RepairActionKind.OPEN_USAGE_ACCESS -> startActivity(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS))
                RepairActionKind.OPEN_NOTIFICATIONS -> startActivity(
                    Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName),
                )
                RepairActionKind.OPEN_WIFI -> startActivity(Intent(Settings.ACTION_WIFI_SETTINGS))
                RepairActionKind.OPEN_DEV_SETTINGS -> runCatching {
                    startActivity(Intent(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS))
                }
                RepairActionKind.OPEN_WIZARD -> startActivity(Intent(this, ActivationWizardActivity::class.java))
                RepairActionKind.OPEN_BLUETOOTH -> startActivity(Intent(Settings.ACTION_BLUETOOTH_SETTINGS))
                RepairActionKind.OPEN_CONTROLLER_TEST -> startActivity(Intent(this, ControllerTestActivity::class.java))
                RepairActionKind.RECOVER_SERVICE -> manager.recover()
                RepairActionKind.SWITCH_TO_WIRELESS_ADB -> {
                    touchEngineManager.setPreference(EnginePreference.WIRELESS_ADB, capabilities)
                    startActivity(Intent(this, ActivationWizardActivity::class.java))
                }
            }
        }

        val exportLauncher = rememberLauncherForActivityResult(CreateDocument("text/plain")) { uri ->
            if (uri != null) {
                runCatching {
                    contentResolver.openOutputStream(uri, "wt")?.bufferedWriter()?.use {
                        it.write(buildSanitizedReport(snapshot, health))
                    }
                }.onSuccess { notice = "已导出脱敏诊断日志（不含配对码与私钥）" }
                    .onFailure { notice = "导出失败，请重试" }
            }
        }

        Column(Modifier.fillMaxSize().systemBarsPadding()) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = metrics.horizontalPaddingDp.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Column(Modifier.weight(1f)) {
                    Text("权限检测与故障诊断", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
                    Text(
                        "${Build.MANUFACTURER} ${Build.MODEL} · Android ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT})",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                TextButton(onClick = {
                    monitor.refresh()
                    shizuku.refresh()
                    manager.checkStatus()
                    overlayGranted = Settings.canDrawOverlays(this@DiagnosticsActivity)
                    usageGranted = UsageStatsHelper.hasUsageAccessPermission(this@DiagnosticsActivity)
                    notice = "已重新体检所有权限与服务状态"
                }) { Text("重新体检") }
                TextButton(onClick = { finish() }) { Text("返回") }
            }
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)

            AdaptiveTwoPaneContent(
                metrics = metrics,
                leftWeight = 0.50f,
                rightWeight = 0.50f,
                leftPane = {
                    if (notice.isNotEmpty()) {
                        Text(notice, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodySmall)
                    }

                    // Readiness Score Summary Card
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = PetitCardShape,
                        colors = petitCardColors(),
                        border = petitCardBorder(),
                    ) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                Column(Modifier.weight(1f)) {
                                    Text(health.headline, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                                    Text(health.summary, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                                StatusPill(
                                    text = "${health.readinessScore} 分",
                                    tone = when {
                                        health.allRequiredReady -> StatusTone.SUCCESS
                                        health.readinessScore >= 60 -> StatusTone.WARNING
                                        else -> StatusTone.ERROR
                                    },
                                )
                            }
                            LinearProgressIndicator(
                                progress = { health.readinessScore / 100f },
                                modifier = Modifier.fillMaxWidth(),
                            )
                        }
                    }

                    // Permission Matrix Card
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = PetitCardShape,
                        colors = petitCardColors(),
                        border = petitCardBorder(),
                    ) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                            Text("权限状态检测清单", style = MaterialTheme.typography.titleMedium)
                            health.permissions.forEach { item ->
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                ) {
                                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                        Text(item.title, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                                        Text(item.detail, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                    }
                                    if (item.actionKind != RepairActionKind.NONE && item.actionLabel.isNotEmpty()) {
                                        OutlinedButton(onClick = { executeRepair(item.actionKind) }) {
                                            Text(item.actionLabel)
                                        }
                                    } else {
                                        StatusPill(
                                            text = item.status.label,
                                            tone = when (item.status) {
                                                PermissionCheckStatus.GRANTED -> StatusTone.SUCCESS
                                                PermissionCheckStatus.MISSING_REQUIRED -> StatusTone.ERROR
                                                PermissionCheckStatus.MISSING_OPTIONAL -> StatusTone.WARNING
                                                PermissionCheckStatus.UNAVAILABLE -> StatusTone.NEUTRAL
                                            },
                                        )
                                    }
                                }
                                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f))
                            }
                        }
                    }
                },
                rightPane = {
                    // Automated Fault Diagnosis Card
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = PetitCardShape,
                        colors = petitCardColors(),
                        border = petitCardBorder(),
                    ) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                            Text("智能故障诊断（${health.faults.size}）", style = MaterialTheme.typography.titleMedium)
                            if (health.faults.isEmpty()) {
                                Text(
                                    "全部核心权限、输入链路与手柄状态正常，未发现阻塞异常。",
                                    color = PetitPadColors.SuccessGreen,
                                    style = MaterialTheme.typography.bodyMedium,
                                )
                            } else {
                                health.faults.forEach { fault ->
                                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                        Row(
                                            modifier = Modifier.fillMaxWidth(),
                                            verticalAlignment = Alignment.CenterVertically,
                                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                                        ) {
                                            StatusPill(
                                                text = fault.severity.label,
                                                tone = when (fault.severity) {
                                                    FaultSeverity.CRITICAL -> StatusTone.ERROR
                                                    FaultSeverity.WARNING -> StatusTone.WARNING
                                                    FaultSeverity.INFO -> StatusTone.INFO
                                                },
                                            )
                                            Text(fault.title, Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
                                        }
                                        Text("原因：${fault.cause}", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                        Text("修复：${fault.solution}", style = MaterialTheme.typography.bodySmall)
                                        if (fault.actionKind != RepairActionKind.NONE && fault.actionLabel.isNotEmpty()) {
                                            OutlinedButton(onClick = { executeRepair(fault.actionKind) }) {
                                                Text(fault.actionLabel)
                                            }
                                        }
                                    }
                                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f))
                                }
                            }
                        }
                    }

                    // OEM Background Advice Card
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = PetitCardShape,
                        colors = petitCardColors(),
                        border = petitCardBorder(),
                    ) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Text("厂商后台限制与恢复建议", style = MaterialTheme.typography.titleMedium)
                            Text(oemBackgroundAdvice(), style = MaterialTheme.typography.bodySmall)
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Button(
                                    onClick = { manager.recover() },
                                    modifier = Modifier.weight(1f),
                                ) { Text("快速恢复服务") }
                                OutlinedButton(
                                    onClick = { startActivity(Intent(this@DiagnosticsActivity, ActivationWizardActivity::class.java)) },
                                    modifier = Modifier.weight(1f),
                                ) { Text("打开激活向导") }
                            }
                        }
                    }

                    // Safety & Sanitized Export Card
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = PetitCardShape,
                        colors = petitCardColors(),
                        border = petitCardBorder(),
                    ) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Text("安全与授权控制", style = MaterialTheme.typography.titleMedium)
                            Text(
                                "PetitPad 仅在您明确启动映射时监听手柄，停止后立即释放全部触点与连接，不采集账号或游戏私有数据。",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            OutlinedButton(
                                onClick = {
                                    PadProbeService.current.value?.stopAccessibilityMapping("用户从诊断页停止映射")
                                    stopService(Intent(this@DiagnosticsActivity, OverlayService::class.java))
                                    notice = "已请求停止全部手柄映射服务并释放输入"
                                },
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text("立即停止全部手柄映射服务") }
                            OutlinedButton(
                                onClick = {
                                    runCatching { startActivity(Intent(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS)) }
                                    notice = "请在系统「无线调试 → 已配对设备」中移除 PetitPad 以撤销系统授权"
                                },
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text("前往系统设置撤销无线调试授权") }
                            OutlinedButton(
                                onClick = {
                                    manager.resetCredentials()
                                    notice = "已删除本机配对凭据"
                                },
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text("删除本机配对凭据") }
                            Button(
                                onClick = { exportLauncher.launch("petitpad-diagnostics.txt") },
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text("导出脱敏诊断日志") }
                        }
                    }
                    Spacer(Modifier.height(16.dp))
                },
            )
        }
    }
}
