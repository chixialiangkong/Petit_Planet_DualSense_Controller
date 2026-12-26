package io.petitpad.poc

import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.Window
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Arrangement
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
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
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
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.net.toUri
import io.petitpad.poc.activation.ActivationBackendMode
import io.petitpad.poc.activation.ActivationManager
import io.petitpad.poc.activation.ActivationRuntime
import io.petitpad.poc.activation.ActivationSnapshot
import io.petitpad.poc.activation.ActivationState
import io.petitpad.poc.activation.ActivationWizardActivity
import io.petitpad.poc.activation.OnboardingPreferences
import io.petitpad.poc.backend.BackgroundProbe
import io.petitpad.poc.backend.GameLeftStickTrial
import io.petitpad.poc.backend.PadProbeService
import io.petitpad.poc.backend.ShellSampleProbe
import io.petitpad.poc.backend.ShizukuProbe
import io.petitpad.poc.backend.UsageStatsHelper
import io.petitpad.poc.controller.ButtonLayoutFamily
import io.petitpad.poc.controller.ControllerMonitor
import io.petitpad.poc.controller.ControllerReading
import io.petitpad.poc.controller.GamepadCompatibility
import io.petitpad.poc.controller.HapticsConfig
import io.petitpad.poc.input.InputRouter
import io.petitpad.poc.input.profile.DeviceProfileRepository
import io.petitpad.poc.input.profile.DeviceProfileSource
import io.petitpad.poc.local.LocalAdb
import io.petitpad.poc.mapping.PcPetitPlanetCatalog
import io.petitpad.poc.mapping.PcTriggerMode
import io.petitpad.poc.overlay.InGameHintModelBuilder
import io.petitpad.poc.presentation.AdaptiveLayoutMetrics
import io.petitpad.poc.presentation.AdaptiveNavDestination
import io.petitpad.poc.presentation.AdaptiveNavigationScaffold
import io.petitpad.poc.presentation.AdaptiveTwoPaneContent
import io.petitpad.poc.presentation.ChordBadgeRow
import io.petitpad.poc.presentation.ControllerTestActivity
import io.petitpad.poc.presentation.DiagnosticsActivity
import io.petitpad.poc.presentation.FaultSeverity
import io.petitpad.poc.presentation.GamepadButtonGlyphs
import io.petitpad.poc.presentation.InGameHintPreviewCard
import io.petitpad.poc.presentation.LiveControllerStatusPanel
import io.petitpad.poc.presentation.NavIconKind
import io.petitpad.poc.presentation.PermissionCheckStatus
import io.petitpad.poc.presentation.PetitCardShape
import io.petitpad.poc.presentation.PetitPadColors
import io.petitpad.poc.presentation.PetitPadTheme
import io.petitpad.poc.presentation.RepairActionKind
import io.petitpad.poc.presentation.StatusPill
import io.petitpad.poc.presentation.StatusTone
import io.petitpad.poc.presentation.SystemHealthEvaluator
import io.petitpad.poc.presentation.SystemHealthInput
import io.petitpad.poc.presentation.petitCardBorder
import io.petitpad.poc.presentation.petitCardColors
import io.petitpad.poc.presentation.rememberAppLayoutMetrics
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.Mode
import io.petitpad.poc.profile.PadTouch
import io.petitpad.poc.profile.PetitPlanetGameRuleSet
import io.petitpad.poc.profile.ProfileLoadResult
import io.petitpad.poc.profile.ProfileRepository
import io.petitpad.poc.profile.ScreenCoordMapper
import io.petitpad.poc.touch.ActiveEngineKind
import io.petitpad.poc.touch.EngineCapabilitySnapshot
import io.petitpad.poc.touch.EnginePreference
import io.petitpad.poc.touch.TouchCase
import io.petitpad.poc.touch.TouchEngineRuntime
import io.petitpad.poc.touch.TouchProbe
import io.petitpad.poc.touch.TouchSurface
import java.util.Locale

@OptIn(ExperimentalLayoutApi::class)
class MainActivity : ComponentActivity() {
    private val profiles by lazy { ProfileRepository(this) }
    private val deviceProfileStore by lazy { DeviceProfileRepository.get(this) }
    private lateinit var activationManager: ActivationManager
    private var profile by mutableStateOf<GameProfile?>(null)
    private var profileWarning by mutableStateOf("")
    private var overlayAllowed by mutableStateOf(false)
    private var usageAccessGranted by mutableStateOf(false)
    private var localPort by mutableStateOf(0)
    private var canLaunch by mutableStateOf(false)
    private var notice by mutableStateOf("")
    private var onboardingDismissed by mutableStateOf(false)
    private var pendingLaunch: android.os.ResultReceiver? by mutableStateOf(null)
    private var showControllerEvents = false
    private lateinit var controllerMonitor: ControllerMonitor
    private lateinit var engine: io.petitpad.poc.privilege.ShizukuManager
    private lateinit var shizuku: ShizukuProbe
    private lateinit var shellSample: ShellSampleProbe
    private lateinit var leftStickTrial: GameLeftStickTrial
    private val touch = TouchProbe()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        activationManager = ActivationRuntime.get(this)
        onboardingDismissed = OnboardingPreferences.isCompleted(this)
        controllerMonitor = ControllerMonitor(this).also { it.start() }
        shizuku = ShizukuProbe(this).also { it.start() }
        engine = io.petitpad.poc.privilege.ShizukuManager(this, shizuku, inspectOnly = true)
        shellSample = ShellSampleProbe(this)
        leftStickTrial = GameLeftStickTrial(this, shellSample)
        val original = window.callback
        window.callback = object : Window.Callback by original {
            override fun dispatchKeyEvent(event: KeyEvent): Boolean {
                if (showControllerEvents && hasWindowFocus()) controllerMonitor.key(event)
                return original.dispatchKeyEvent(event)
            }
        }
        setContent { MainAppShell() }
    }

    override fun onStart() {
        super.onStart()
        BackgroundProbe.visibility(true)
    }

    override fun onResume() {
        super.onResume()
        controllerMonitor.refresh()
        shizuku.refresh()
        activationManager.checkOrAutoRecoverOnLaunch()
        onboardingDismissed = OnboardingPreferences.isCompleted(this)
        when (val load = runCatching { profiles.readSafe() }.getOrElse {
            ProfileLoadResult.Corrupted(profiles.selected, it.message ?: "读取失败")
        }) {
            is ProfileLoadResult.Ok -> {
                profile = load.profile
                profileWarning = when {
                    load.warning.isNotEmpty() -> load.warning
                    load.migratedFromSchema != null -> "已自动备份并安全升级旧版配置"
                    else -> ""
                }
            }
            is ProfileLoadResult.RecoveredFromBackup -> {
                profile = load.profile
                profileWarning = if (load.persistedToDisk) {
                    "检测到配置损坏，已自动从备份恢复并写回磁盘（${load.reason}）"
                } else {
                    "检测到配置损坏，当前仅在内存中加载备份，写回失败（${load.writeError}），请检查存储空间"
                }
            }
            is ProfileLoadResult.Corrupted -> {
                profile = null
                profileWarning = "当前配置文件损坏：${load.reason}，可尝试恢复默认配置"
            }
        }
        localPort = LocalAdb.port(this)
        overlayAllowed = Settings.canDrawOverlays(this)
        usageAccessGranted = UsageStatsHelper.hasUsageAccessPermission(this)
        canLaunch = profile?.let { packageManager.getLaunchIntentForPackage(it.packageName) != null } == true
        notice = ""
    }

    override fun onStop() {
        if (pendingLaunch != null) {
            pendingLaunch = null
            stopService(Intent(this, io.petitpad.poc.overlay.OverlayService::class.java))
        }
        touch.stopWhenHidden()
        BackgroundProbe.visibility(false)
        engine.disconnect()
        super.onStop()
    }

    override fun onDestroy() {
        if (isFinishing) BackgroundProbe.stop("验证工具已退出")
        controllerMonitor.stop()
        leftStickTrial.stop("验证工具已关闭")
        shellSample.stop()
        shizuku.stop()
        super.onDestroy()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (!hasFocus && ::controllerMonitor.isInitialized) {
            controllerMonitor.clearHeldState()
            touch.stopWhenHidden()
        }
    }

    override fun dispatchGenericMotionEvent(event: MotionEvent): Boolean {
        if (showControllerEvents && hasWindowFocus()) controllerMonitor.motion(event)
        return super.dispatchGenericMotionEvent(event)
    }

    @Composable
    private fun MainAppShell() {
        val metrics = rememberAppLayoutMetrics()
        var currentTab by rememberSaveable { mutableStateOf("home") }
        var debugMode by rememberSaveable { mutableStateOf(false) }
        var debugSection by rememberSaveable { mutableIntStateOf(0) }
        var selectedGamepadId by rememberSaveable { mutableIntStateOf(-1) }

        SideEffect {
            showControllerEvents = currentTab == "home" || currentTab == "controller" || (debugMode && debugSection == 0)
        }

        val destinations = remember {
            listOf(
                AdaptiveNavDestination("home", "首页", NavIconKind.HOME),
                AdaptiveNavDestination("controller", "手柄", NavIconKind.GAMEPAD),
                AdaptiveNavDestination("mapping", "键位", NavIconKind.MAPPING),
                AdaptiveNavDestination("diagnostics", "诊断", NavIconKind.DIAGNOSTICS),
            )
        }

        val activation by activationManager.state.collectAsState()
        val a11yStatus by PadProbeService.engineStatus.collectAsState()
        val a11yService = PadProbeService.current.value
        val allControllers = controllerMonitor.readings.value
        val selectedController = allControllers.firstOrNull { it.id == selectedGamepadId }
            ?: allControllers.firstOrNull { it.usableForGame }
            ?: allControllers.firstOrNull()
        if (selectedController != null && selectedGamepadId != selectedController.id) {
            selectedGamepadId = selectedController.id
        }

        PetitPadTheme {
            AdaptiveNavigationScaffold(
                metrics = metrics,
                destinations = destinations,
                selectedId = currentTab,
                onSelect = { tab ->
                    touch.stopWhenHidden()
                    debugMode = false
                    currentTab = tab
                },
                topBar = {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = metrics.horizontalPaddingDp.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text(
                                text = "PetitPad",
                                style = MaterialTheme.typography.titleLarge,
                                fontWeight = FontWeight.Bold,
                            )
                            Text(
                                text = "${profile?.name ?: "未选择游戏"} · ${metrics.widthClass.title}",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        if (a11yStatus.mappingActive || activation.mappingRunning) {
                            StatusPill(
                                text = if (a11yStatus.paused) "已暂停" else "映射运行中",
                                tone = if (a11yStatus.paused) StatusTone.WARNING else StatusTone.SUCCESS,
                            )
                        }
                        TextButton(onClick = {
                            touch.stopWhenHidden()
                            debugMode = !debugMode
                        }) { Text(if (debugMode) "返回界面" else "调试工具") }
                    }
                },
            ) {
                if (debugMode) {
                    DeveloperDebugWorkspace(
                        metrics = metrics,
                        section = debugSection,
                        onSelectSection = {
                            touch.stopWhenHidden()
                            debugSection = it
                        },
                    )
                } else {
                    when (currentTab) {
                        "home" -> HomeHubScreen(
                            metrics = metrics,
                            activation = activation,
                            allControllers = allControllers,
                            selectedController = selectedController,
                            onSelectController = { id ->
                                if (selectedGamepadId != id) {
                                    PadProbeService.current.value?.stopAccessibilityMapping("切换活动手柄，已释放旧触点")
                                    selectedGamepadId = id
                                }
                            },
                            onOpenTab = { currentTab = it },
                        )
                        "controller" -> ControllerHubScreen(
                            metrics = metrics,
                            allControllers = allControllers,
                            selectedController = selectedController,
                            onSelectController = { selectedGamepadId = it },
                            mappingReady = activation.isReady || (a11yService?.canPerformGesturesNow() == true && Build.VERSION.SDK_INT >= 34),
                        )
                        "mapping" -> MappingOverviewScreen(
                            metrics = metrics,
                            layout = selectedController?.profile?.layout ?: ButtonLayoutFamily.XBOX,
                        )
                        "diagnostics" -> DiagnosticsHubScreen(
                            metrics = metrics,
                            activation = activation,
                            allControllers = allControllers,
                        )
                    }
                }
            }
        }
    }

    @Composable
    private fun HomeHubScreen(
        metrics: AdaptiveLayoutMetrics,
        activation: ActivationSnapshot,
        allControllers: List<ControllerReading>,
        selectedController: ControllerReading?,
        onSelectController: (Int) -> Unit,
        onOpenTab: (String) -> Unit,
    ) {
        val touchEngineManager = remember { TouchEngineRuntime.get(this) }
        val engineState by touchEngineManager.state.collectAsState()
        val a11yStatus by PadProbeService.engineStatus.collectAsState()
        val a11yService = PadProbeService.current.value
        val state = shizuku.status.value
        val active = profile
        val mode = active?.let { InputRouter.resolve(it.mode, it.confirmed) }

        val screenBounds = windowManager.maximumWindowMetrics.bounds
        val screenLong = maxOf(screenBounds.width(), screenBounds.height()).coerceAtLeast(1)
        val screenShort = minOf(screenBounds.width(), screenBounds.height()).coerceAtLeast(1)
        val screenLayout = ScreenCoordMapper.detectLayoutProfile(ContentRect(0f, 0f, screenLong.toFloat(), screenShort.toFloat()))
        val screenRatio = ScreenCoordMapper.formatAspectRatio(screenLong, screenShort)

        val usableController = selectedController?.takeIf { it.usableForGame }
        var preferScreen by rememberSaveable { mutableStateOf(false) }
        val pad = usableController != null && !preferScreen && mode != null
        val screen = if (mode == Mode.TOUCH) "屏幕触控" else "屏幕键盘"

        fun configure() = startActivity(Intent(this, io.petitpad.poc.presentation.GameProfileEditor::class.java))
        fun setup() = startActivity(Intent(this, ActivationWizardActivity::class.java))

        val externalReady = state.running && state.authorized && state.uid == 2000 &&
            (state.version ?: 0) >= 13 && state.injectEvents == true
        val backendReady = when (activation.backend) {
            ActivationBackendMode.EXTERNAL_SHIZUKU -> externalReady && activation.state == ActivationState.ACTIVE
            ActivationBackendMode.BUILT_IN_ADB -> activation.isReady && (activation.connectionPort ?: 0) > 0
        }
        val capabilities = EngineCapabilitySnapshot(
            apiLevel = Build.VERSION.SDK_INT,
            accessibilityServiceConnected = a11yService != null,
            accessibilityJoystickCapable = Build.VERSION.SDK_INT >= 34,
            accessibilityGestureCapable = a11yService?.canPerformGesturesNow() == true,
            wirelessAdbReady = activation.backend == ActivationBackendMode.BUILT_IN_ADB && backendReady,
            shizukuReady = activation.backend == ActivationBackendMode.EXTERNAL_SHIZUKU && backendReady,
            targetGameForeground = a11yStatus.targetForeground,
        )
        val engineResolution = touchEngineManager.resolve(capabilities, engineState.preference)
        val useAccessibilityEngine = pad && engineResolution.selectedEngine == ActiveEngineKind.ACCESSIBILITY
        val a11yReadyNow = capabilities.accessibilityServiceConnected &&
            capabilities.accessibilityJoystickCapable &&
            capabilities.accessibilityGestureCapable
        val anyEngineReady = a11yReadyNow || backendReady
        val title = active?.name ?: "未选择游戏"
        val busy = shellSample.active.value || BackgroundProbe.result.value.active

        LaunchedEffect(anyEngineReady) {
            if (anyEngineReady && !onboardingDismissed) {
                OnboardingPreferences.markCompleted(this@MainActivity)
                onboardingDismissed = true
            }
        }

        val guideState = OnboardingPreferences.currentGuideState(
            context = this,
            accessibilityReady = a11yReadyNow,
            wirelessAdbReady = backendReady,
            controllerConnected = usableController != null,
        )

        AdaptiveTwoPaneContent(
            metrics = metrics,
            leftWeight = 0.50f,
            rightWeight = 0.50f,
            leftPane = {
                // 1. First-run onboarding hero card (dismissible, automatically hides once ready)
                if (!onboardingDismissed && guideState.shouldShowWelcomeCard) {
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = PetitCardShape,
                        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.primaryContainer),
                    ) {
                        Column(
                            modifier = Modifier.padding(16.dp),
                            verticalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Text(
                                text = "欢迎使用 PetitPad · 首次激活引导",
                                style = MaterialTheme.typography.titleMedium,
                                fontWeight = FontWeight.SemiBold,
                                color = MaterialTheme.colorScheme.onPrimaryContainer,
                            )
                            Text(
                                text = "推荐方案：${guideState.recommendedTrack.title}。${guideState.recommendedTrack.subtitle}。",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onPrimaryContainer,
                            )
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Button(onClick = ::setup, modifier = Modifier.weight(1f)) {
                                    Text("开始激活向导")
                                }
                                TextButton(onClick = {
                                    OnboardingPreferences.markCompleted(this@MainActivity)
                                    onboardingDismissed = true
                                }) { Text("稍后再说") }
                            }
                        }
                    }
                }

                if (profileWarning.isNotEmpty()) {
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = PetitCardShape,
                        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.errorContainer),
                    ) {
                        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Text(profileWarning, color = MaterialTheme.colorScheme.onErrorContainer, style = MaterialTheme.typography.bodySmall)
                            if (active == null) {
                                Button(onClick = {
                                    runCatching { profiles.restoreDefault(profiles.selected) }
                                        .onSuccess {
                                            profile = it
                                            profileWarning = "已恢复默认配置"
                                        }
                                        .onFailure {
                                            profileWarning = "恢复默认配置失败：${it.message ?: "请检查存储空间"}"
                                        }
                                }) { Text("恢复默认配置") }
                            }
                        }
                    }
                }

                // 2. Primary Game Launch & Control Scheme Card
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = PetitCardShape,
                    colors = petitCardColors(),
                    border = petitCardBorder(),
                ) {
                    Column(Modifier.fillMaxWidth().padding(18.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Text(title, Modifier.weight(1f), style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.SemiBold)
                            StatusPill(
                                text = "${active?.tuning?.refreshRateHz ?: 60}Hz",
                                tone = StatusTone.INFO,
                            )
                        }

                        if (mode != null) {
                            if (usableController != null) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Text("实体手柄映射（${usableController.profile.modelName}）", Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                                    Switch(checked = pad, onCheckedChange = { preferScreen = !it })
                                }
                            }
                            val planetProfile = active?.takeIf { it.packageName == GameProfile.PLANET_PACKAGE }
                            if (planetProfile != null) {
                                val pcEnabled = planetProfile.tuning.pcSchemeEnabled
                                val pcHybrid = planetProfile.tuning.pcHybridTouch
                                val pcFullTouch = planetProfile.tuning.pcFullTouch
                                val mvpDirect = planetProfile.tuning.mvpDirectMode
                                fun savePlanet(updated: GameProfile) {
                                    runCatching { profiles.save(updated) }
                                        .onSuccess { profile = updated; profileWarning = "" }
                                        .onFailure { profileWarning = "保存配置失败：${it.message ?: "请检查存储空间"}" }
                                }
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Column(Modifier.weight(1f)) {
                                        Text("极简直通模式（推荐首测：走动 + 视角 + 6 键）", style = MaterialTheme.typography.titleSmall)
                                        Text(
                                            "无组合键等待：左摇杆走动 · 右摇杆视角 · A交互 · RT工具 · LB冲刺 · X背包 · Y建设 · B返回（进游戏点顶部「校准」直接拖拽对齐）",
                                            style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        )
                                    }
                                    Switch(
                                        checked = mvpDirect,
                                        onCheckedChange = { enabled ->
                                            savePlanet(planetProfile.copy(
                                                tuning = planetProfile.tuning.copy(mvpDirectMode = enabled),
                                            ))
                                        },
                                    )
                                }
                                if (!mvpDirect) {
                                    Row(verticalAlignment = Alignment.CenterVertically) {
                                        Column(Modifier.weight(1f)) {
                                            Text("《星布谷地》30 项完整手柄方案", style = MaterialTheme.typography.titleSmall)
                                            Text(
                                                "左摇杆拖拽 · 右摇杆视角 · LB/RB 组合键 · 建造模式",
                                                style = MaterialTheme.typography.bodySmall,
                                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                            )
                                        }
                                        Switch(
                                            checked = pcEnabled,
                                            onCheckedChange = { enabled ->
                                                savePlanet(planetProfile.copy(tuning = planetProfile.tuning.copy(pcSchemeEnabled = enabled)))
                                            },
                                        )
                                    }
                                    if (pcEnabled) {
                                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                            FilterChip(
                                                selected = pcFullTouch,
                                                onClick = {
                                                    val fixLegacyCenter = planetProfile.centerX == 0.25f && planetProfile.centerY == 0.32f
                                                    savePlanet(
                                                        planetProfile.copy(
                                                            analog = true,
                                                            centerX = if (fixLegacyCenter) 0.16f else planetProfile.centerX,
                                                            centerY = if (fixLegacyCenter) 0.74f else planetProfile.centerY,
                                                            radius = if (fixLegacyCenter) 0.13f else planetProfile.radius,
                                                            tuning = planetProfile.tuning.copy(
                                                                mvpDirectMode = false,
                                                                pcSchemeEnabled = true,
                                                                pcHybridTouch = true,
                                                                pcFullTouch = true,
                                                            ),
                                                        ),
                                                    )
                                                },
                                                label = { Text("全触控手游（推荐）") },
                                            )
                                            FilterChip(
                                                selected = !pcFullTouch && pcHybrid,
                                                onClick = {
                                                    savePlanet(
                                                        planetProfile.copy(
                                                            analog = false,
                                                            tuning = planetProfile.tuning.copy(
                                                                mvpDirectMode = false,
                                                                pcSchemeEnabled = true,
                                                                pcHybridTouch = true,
                                                                pcFullTouch = false,
                                                            ),
                                                        ),
                                                    )
                                                },
                                                label = { Text("PC 混合") },
                                            )
                                            FilterChip(
                                                selected = !pcFullTouch && !pcHybrid,
                                                onClick = {
                                                    savePlanet(
                                                        planetProfile.copy(
                                                            analog = false,
                                                            tuning = planetProfile.tuning.copy(
                                                                mvpDirectMode = false,
                                                                pcSchemeEnabled = true,
                                                                pcHybridTouch = false,
                                                                pcFullTouch = false,
                                                            ),
                                                        ),
                                                    )
                                                },
                                                label = { Text("纯键盘") },
                                            )
                                        }
                                    }
                                }
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Column(Modifier.weight(1f)) {
                                        Text("游戏内操作提示条", style = MaterialTheme.typography.bodyMedium)
                                        Text(
                                            "顶部悬浮显示按键提示，随探索/建造/菜单光标自动切换，不遮挡触控",
                                            style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        )
                                    }
                                    Switch(
                                        checked = planetProfile.tuning.showInGameHints,
                                        onCheckedChange = { show ->
                                            savePlanet(planetProfile.copy(tuning = planetProfile.tuning.copy(showInGameHints = show)))
                                        },
                                    )
                                }
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Column(Modifier.weight(1f)) {
                                        Text("游戏内触点可视化调试", style = MaterialTheme.typography.bodyMedium)
                                        Text(
                                            "叠加显示左摇杆范围、实时拖动向量与各按钮落点，快速核对坐标是否对齐",
                                            style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        )
                                    }
                                    Switch(
                                        checked = planetProfile.tuning.showTouchDebugOverlay,
                                        onCheckedChange = { show ->
                                            savePlanet(planetProfile.copy(tuning = planetProfile.tuning.copy(showTouchDebugOverlay = show)))
                                        },
                                    )
                                }
                            }
                        }

                        val step = when {
                            active == null -> LaunchStep("无法读取配置，请恢复默认或重新选择游戏。", "选择游戏", ::configure)
                            !canLaunch -> LaunchStep("未找到$title，请确认已安装或选择其他游戏。", "选择游戏", ::configure)
                            mode == null -> LaunchStep("请先选择输入模式。", "游戏配置", ::configure)
                            !pad && mode == Mode.TOUCH && Build.VERSION.SDK_INT < 36 ->
                                LaunchStep("屏幕触控悬浮窗需要 Android 16；连接实体手柄后可在 Android 14 及以上版本 直接使用全触控手柄映射。", "游戏配置", ::configure)
                            useAccessibilityEngine && !engineResolution.readyToRun -> LaunchStep(
                                engineResolution.guidance,
                                "开启无障碍服务",
                                ::openAccessibilitySettings,
                            )
                            useAccessibilityEngine && engineResolution.readyToRun -> LaunchStep(
                                "Android 14+ 无障碍引擎已就绪（R3 切换菜单虚拟光标 · 免无线调试）",
                                "使用手柄启动（无障碍引擎）",
                            ) {
                                val svc = PadProbeService.current.value
                                if (svc == null) {
                                    notice = "请先开启 Petit Planet 无障碍服务"
                                    return@LaunchStep
                                }
                                stopService(Intent(this@MainActivity, io.petitpad.poc.overlay.OverlayService::class.java))
                                val started = touchEngineManager.activateEngine(
                                    target = ActiveEngineKind.ACCESSIBILITY,
                                    capabilities = capabilities,
                                    startNewEngine = {
                                        svc.startAccessibilityMapping(
                                            profile = active,
                                            deviceId = usableController?.id ?: -1,
                                            hapticsCfg = HapticsConfig(
                                                enabled = active.tuning.hapticsEnabled,
                                                intensity = active.tuning.hapticsIntensity,
                                            ),
                                        )
                                    },
                                    stopNewEngine = {
                                        svc.stopAccessibilityMapping("引擎切换停止")
                                        true
                                    },
                                )
                                if (started) {
                                    val launchIntent = packageManager.getLaunchIntentForPackage(active.packageName)
                                    if (launchIntent != null) startActivity(launchIntent)
                                    else notice = "未找到可启动应用 · ${active.packageName}"
                                } else {
                                    notice = "无障碍映射启动失败，请确认已授予无障碍手势权限"
                                }
                            }
                            !backendReady -> LaunchStep(
                                if (activation.backend == ActivationBackendMode.EXTERNAL_SHIZUKU)
                                    "当前选择了外部 Shizuku，请先启动并授权 Shizuku，或切回内置无线调试。"
                                else "首次使用请先完成激活向导，无需电脑或 Root。",
                                "打开激活向导",
                                ::setup,
                            )
                            !pad && !overlayAllowed -> LaunchStep("允许悬浮窗后即可显示$screen。", "允许悬浮窗") {
                                startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, "package:$packageName".toUri()))
                            }
                            else -> LaunchStep(null, if (pad) "使用手柄启动（无线调试引擎）" else "启动游戏 · $screen") {
                                PadProbeService.current.value?.stopAccessibilityMapping("已切换至无线调试引擎")
                                val effectivePort = if (activation.backend == ActivationBackendMode.BUILT_IN_ADB) {
                                    activation.connectionPort ?: localPort
                                } else 0
                                touchEngineManager.activateEngine(
                                    target = ActiveEngineKind.WIRELESS_ADB,
                                    capabilities = capabilities,
                                    startNewEngine = { true },
                                    stopNewEngine = {
                                        stopService(Intent(this@MainActivity, io.petitpad.poc.overlay.OverlayService::class.java))
                                        true
                                    },
                                )
                                launchTarget(
                                    touch = !pad && mode == Mode.TOUCH,
                                    live = !pad && mode == Mode.TOUCH,
                                    game = active.packageName,
                                    controller = if (pad) usableController else null,
                                    quick = true,
                                    backendMode = activation.backend,
                                    builtInPort = effectivePort,
                                )
                            }
                        }

                        if (busy) Text("请先结束调试工具中的后台实验。", style = MaterialTheme.typography.bodySmall)
                        else step.hint?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }

                        Button(
                            onClick = step.action,
                            modifier = Modifier.fillMaxWidth().height(50.dp),
                            enabled = !busy && pendingLaunch == null,
                        ) { Text(if (pendingLaunch != null) "正在连接输入服务…" else step.label) }

                        if (notice.isNotEmpty()) {
                            Text(notice, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                        }

                        if (pad && !useAccessibilityEngine && !overlayAllowed &&
                            (active?.tuning?.mvpDirectMode == true || active?.tuning?.showTouchDebugOverlay == true)
                        ) {
                            OutlinedButton(
                                onClick = {
                                    startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, "package:$packageName".toUri()))
                                },
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Text("授予悬浮窗权限（显示游戏内顶部状态条与点位校准）")
                            }
                        }
                    }
                }

                // 3. Dual-Engine Selector & Screen Adaptation Card
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = PetitCardShape,
                    colors = petitCardColors(),
                    border = petitCardBorder(),
                ) {
                    Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Text("双引擎与屏幕适配", Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
                            StatusPill(
                                text = if (a11yStatus.mappingActive) (if (a11yStatus.paused) "已暂停" else "无障碍运行中")
                                else if (activation.mappingRunning) "无线调试运行中"
                                else engineResolution.selectedEngine.title,
                                tone = if (engineResolution.readyToRun) StatusTone.SUCCESS else StatusTone.WARNING,
                            )
                        }
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            EnginePreference.entries.forEach { pref ->
                                FilterChip(
                                    selected = engineState.preference == pref,
                                    onClick = {
                                        PadProbeService.current.value?.stopAccessibilityMapping("已切换映射引擎")
                                        stopService(Intent(this@MainActivity, io.petitpad.poc.overlay.OverlayService::class.java))
                                        touchEngineManager.setPreference(pref, capabilities)
                                    },
                                    label = { Text(pref.title) },
                                )
                            }
                        }
                        Text(
                            "屏幕：${screenLayout.title} · ${screenLong}×${screenShort}（$screenRatio）",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Text(engineResolution.guidance, style = MaterialTheme.typography.bodySmall)
                        if (a11yStatus.mappingActive) {
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                OutlinedButton(
                                    onClick = {
                                        val nextPaused = !a11yStatus.paused
                                        PadProbeService.current.value?.setMappingPaused(nextPaused)
                                        touchEngineManager.setPaused(nextPaused)
                                    },
                                    modifier = Modifier.weight(1f),
                                ) { Text(if (a11yStatus.paused) "恢复映射" else "暂停映射") }
                                OutlinedButton(
                                    onClick = {
                                        PadProbeService.current.value?.stopAccessibilityMapping("用户已停止映射")
                                        touchEngineManager.stopActiveEngine()
                                    },
                                    modifier = Modifier.weight(1f),
                                ) { Text("停止无障碍映射") }
                            }
                        } else if (engineResolution.needsAccessibilityPermission) {
                            Button(
                                onClick = ::openAccessibilitySettings,
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text("开启无障碍服务（Android 14+ 免无线调试）") }
                        }
                    }
                }

                if (!useAccessibilityEngine || engineState.preference == EnginePreference.WIRELESS_ADB) {
                    PermissionServiceStatusCard(activation, onOpenWizard = ::setup)
                }
            },
            rightPane = {
                // 4. Real-time Controller Status Widget right on Home!
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = PetitCardShape,
                    colors = petitCardColors(),
                    border = petitCardBorder(),
                ) {
                    Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Text("实时手柄状态", Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
                            TextButton(onClick = { controllerMonitor.refresh() }) { Text("重新检测") }
                            TextButton(onClick = {
                                startActivity(Intent(this@MainActivity, ControllerTestActivity::class.java))
                            }) { Text("校准") }
                        }
                        if (allControllers.isEmpty()) {
                            Text(
                                "未检测到已连接的手柄。通过蓝牙或 USB 连接主流手柄（Xbox / DualSense / Switch Pro / 飞智 / 小鸡 / 8BitDo / 雷蛇等）后将自动识别并匹配配置。",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Button(
                                    onClick = { startActivity(Intent(Settings.ACTION_BLUETOOTH_SETTINGS)) },
                                    modifier = Modifier.weight(1f),
                                ) { Text("连接蓝牙手柄") }
                                OutlinedButton(
                                    onClick = { startActivity(Intent(this@MainActivity, ControllerTestActivity::class.java)) },
                                    modifier = Modifier.weight(1f),
                                ) { Text("兼容检测") }
                            }
                        } else {
                            if (allControllers.size > 1) {
                                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                    allControllers.forEach { dev ->
                                        FilterChip(
                                            selected = dev.id == selectedController?.id,
                                            onClick = { onSelectController(dev.id) },
                                            label = { Text("${dev.profile.modelName} (${dev.transport})") },
                                        )
                                    }
                                }
                            }
                            selectedController?.let { dev ->
                                val saved = deviceProfileStore.load(dev.deviceSignature)
                                val calibLabel = if (saved != null) DeviceProfileSource.USER_CALIBRATED.label else DeviceProfileSource.AUTO_MATCHED.label
                                val preview = PetitPlanetGameRuleSet.previewActions(GamepadButtonGlyphs.toNormalizedPreviewState(dev))
                                LiveControllerStatusPanel(
                                    reading = dev,
                                    previewActions = preview,
                                    calibrationSourceLabel = calibLabel,
                                    mappingReady = dev.usableForGame && (backendReady || useAccessibilityEngine),
                                )
                                if (dev.profile.compatibility == GamepadCompatibility.UNCONFIRMED && !dev.confirmedByUser) {
                                    Text(
                                        "该设备缺少标准手柄描述，暂未确认兼容，请点击右上角「校准」进行按键核对。",
                                        color = MaterialTheme.colorScheme.error,
                                        style = MaterialTheme.typography.bodySmall,
                                    )
                                }
                            }
                        }
                        val suspected = controllerMonitor.suspectedKeyboardGamepads.value
                        if (suspected.isNotEmpty()) {
                            Text(
                                "检测到 ${suspected.size} 个疑似键盘型手柄（${suspected.joinToString { it.capabilities.name }}），未自动映射；请进入「校准」手动确认并学习按键。",
                                color = PetitPadColors.WarningAmber,
                                style = MaterialTheme.typography.bodySmall,
                            )
                        }
                    }
                }

                // 5. In-Game Control Hints Preview Card
                val activeLayout = selectedController?.profile?.layout ?: ButtonLayoutFamily.XBOX
                var previewHintMode by remember { mutableIntStateOf(0) } // 0=探索, 1=建造, 2=菜单光标
                val previewModel = InGameHintModelBuilder.build(
                    enabled = true,
                    foregroundActive = true,
                    layout = activeLayout,
                    buildMode = previewHintMode == 1,
                    buildToolGroup = 0,
                    menuMode = previewHintMode == 2,
                    pcSchemeEnabled = active?.tuning?.pcSchemeEnabled != false,
                )
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = PetitCardShape,
                    colors = petitCardColors(),
                    border = petitCardBorder(),
                ) {
                    Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Text("游戏内操作提示预览", Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
                            StatusPill(
                                text = if (active?.tuning?.showInGameHints != false) "已开启" else "已关闭",
                                tone = if (active?.tuning?.showInGameHints != false) StatusTone.SUCCESS else StatusTone.NEUTRAL,
                            )
                        }
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            listOf("探索模式", "建造模式", "菜单光标").forEachIndexed { idx, lbl ->
                                FilterChip(
                                    selected = previewHintMode == idx,
                                    onClick = { previewHintMode = idx },
                                    label = { Text(lbl) },
                                )
                            }
                        }
                        InGameHintPreviewCard(
                            title = "${previewModel.modeTag} · ${activeLayout.title} 按键图标",
                            items = previewModel.hints.map { it.keyLegend to it.actionLabel },
                        )
                    }
                }

                // 6. Quick Actions Grid
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = PetitCardShape,
                    colors = petitCardColors(),
                    border = petitCardBorder(),
                ) {
                    Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text("快捷配置入口", style = MaterialTheme.typography.titleMedium)
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedButton(
                                onClick = { startActivity(Intent(this@MainActivity, io.petitpad.poc.presentation.PadEditor::class.java)) },
                                modifier = Modifier.weight(1f),
                            ) { Text("按键映射编辑器") }
                            OutlinedButton(
                                onClick = { startActivity(Intent(this@MainActivity, ControllerTestActivity::class.java)) },
                                modifier = Modifier.weight(1f),
                            ) { Text("摇杆与扳机校准") }
                        }
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedButton(onClick = ::configure, modifier = Modifier.weight(1f)) {
                                Text("游戏与手感参数")
                            }
                            OutlinedButton(onClick = { onOpenTab("diagnostics") }, modifier = Modifier.weight(1f)) {
                                Text("权限体检与诊断")
                            }
                        }
                        Text(
                            "切出游戏或断开手柄会自动释放全部触点，避免人物卡方向或误触。",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            },
        )
    }

    @Composable
    private fun ControllerHubScreen(
        metrics: AdaptiveLayoutMetrics,
        allControllers: List<ControllerReading>,
        selectedController: ControllerReading?,
        onSelectController: (Int) -> Unit,
        mappingReady: Boolean,
    ) {
        AdaptiveTwoPaneContent(
            metrics = metrics,
            leftPane = {
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = PetitCardShape,
                    colors = petitCardColors(),
                    border = petitCardBorder(),
                ) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Text("已连接手柄（${allControllers.size}）", Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
                            TextButton(onClick = { controllerMonitor.refresh() }) { Text("刷新") }
                        }
                        if (allControllers.isEmpty()) {
                            Text(
                                "尚未检测到实体手柄。请通过蓝牙或 USB-C 连接手柄，然后按任意键查看实时响应。",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            Button(
                                onClick = { startActivity(Intent(Settings.ACTION_BLUETOOTH_SETTINGS)) },
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text("打开蓝牙设置") }
                        } else {
                            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                allControllers.forEach { dev ->
                                    FilterChip(
                                        selected = dev.id == selectedController?.id,
                                        onClick = { onSelectController(dev.id) },
                                        label = { Text("${dev.profile.modelName} · ${dev.transport}") },
                                    )
                                }
                            }
                            selectedController?.let { dev ->
                                val saved = deviceProfileStore.load(dev.deviceSignature)
                                val calibLabel = if (saved != null) DeviceProfileSource.USER_CALIBRATED.label else DeviceProfileSource.AUTO_MATCHED.label
                                val preview = PetitPlanetGameRuleSet.previewActions(GamepadButtonGlyphs.toNormalizedPreviewState(dev))
                                LiveControllerStatusPanel(
                                    reading = dev,
                                    previewActions = preview,
                                    calibrationSourceLabel = calibLabel,
                                    mappingReady = dev.usableForGame && mappingReady,
                                )
                            }
                        }
                    }
                }
            },
            rightPane = {
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = PetitCardShape,
                    colors = petitCardColors(),
                    border = petitCardBorder(),
                ) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Text("自动匹配与专属校准", style = MaterialTheme.typography.titleMedium)
                        Text(
                            "支持摇杆中心归零、死区与灵敏度预设、扳机行程限位校准、自定义改键与多手柄独立配置保存。",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Button(
                            onClick = { startActivity(Intent(this@MainActivity, ControllerTestActivity::class.java)) },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text("打开手柄校准与测试工作台") }
                        val savedList = remember(allControllers.size) { deviceProfileStore.allProfiles() }
                        HorizontalDivider()
                        Text("已保存独立配置（${savedList.size} 台设备）", style = MaterialTheme.typography.titleSmall)
                        if (savedList.isEmpty()) {
                            Text(
                                "当前所有手柄均使用开箱即用的自动匹配推荐参数；保存过专属校准的手柄将显示在此列表。",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        } else {
                            savedList.forEach { sp ->
                                Text(
                                    "• ${sp.displayName} · 死区 ${(sp.deadzone.leftDeadzone * 100).toInt()}%/${(sp.deadzone.rightDeadzone * 100).toInt()}% · 中心 (${String.format(Locale.ROOT, "%+.2f,%+.2f", sp.deadzone.leftCenterX, sp.deadzone.leftCenterY)})",
                                    style = MaterialTheme.typography.bodySmall,
                                )
                            }
                        }
                    }
                }

                selectedController?.let { reading ->
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = PetitCardShape,
                        colors = petitCardColors(),
                        border = petitCardBorder(),
                    ) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Text("硬件标识与原始事件", style = MaterialTheme.typography.titleMedium)
                            Text(
                                "系统名：${reading.name} · VID:PID ${ControllerMonitor.usbId(reading.vendor, reading.product)} · ID ${reading.id}",
                                style = MaterialTheme.typography.bodySmall,
                            )
                            Text("声明轴：${reading.axes.ifEmpty { "无 joystick 轴" }}", style = MaterialTheme.typography.bodySmall)
                            Text("按键计数 ${reading.keys} · ${reading.lastKey}", fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.labelSmall)
                            Text("摇杆计数 ${reading.motions} · ${reading.lastMotion}", fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.labelSmall)
                        }
                    }
                }
            },
        )
    }

    @Composable
    private fun MappingOverviewScreen(
        metrics: AdaptiveLayoutMetrics,
        layout: ButtonLayoutFamily,
    ) {
        var previewLayout by remember(layout) { mutableStateOf(layout) }
        var groupFilter by remember { mutableStateOf("core") }
        val filteredActions = remember(groupFilter) {
            PcPetitPlanetCatalog.ACTIONS.filter { it.group == groupFilter }
        }

        AdaptiveTwoPaneContent(
            metrics = metrics,
            leftWeight = 0.42f,
            rightWeight = 0.58f,
            leftPane = {
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = PetitCardShape,
                    colors = petitCardColors(),
                    border = petitCardBorder(),
                ) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Text("按键映射与编辑器", style = MaterialTheme.typography.titleMedium)
                        Text(
                            "支持在手柄示意图上直接点选键位、上传游戏横屏截图点选坐标、以及切换全触控 / 混合 / 纯键盘模式。",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Button(
                            onClick = { startActivity(Intent(this@MainActivity, io.petitpad.poc.presentation.PadEditor::class.java)) },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text("打开可视化按键映射编辑器") }
                        OutlinedButton(
                            onClick = { startActivity(Intent(this@MainActivity, io.petitpad.poc.presentation.GameProfileEditor::class.java)) },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text("摇杆灵敏度、曲线与震动设置") }
                        OutlinedButton(
                            onClick = { startActivity(Intent(this@MainActivity, io.petitpad.poc.presentation.KeyboardEditor::class.java)) },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text("编辑屏幕虚拟键盘布局") }
                        HorizontalDivider()
                        Text("按键图标样式预览", style = MaterialTheme.typography.titleSmall)
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            listOf(
                                ButtonLayoutFamily.XBOX to "Xbox (ABXY)",
                                ButtonLayoutFamily.PLAYSTATION to "PS (×○□△)",
                                ButtonLayoutFamily.NINTENDO to "Switch (BAYX)",
                            ).forEach { (fam, lbl) ->
                                FilterChip(
                                    selected = previewLayout == fam,
                                    onClick = { previewLayout = fam },
                                    label = { Text(lbl) },
                                )
                            }
                        }
                    }
                }
            },
            rightPane = {
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = PetitCardShape,
                    colors = petitCardColors(),
                    border = petitCardBorder(),
                ) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Text("《星布谷地》动作键位速查表", style = MaterialTheme.typography.titleMedium)
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            listOf("core" to "核心操作", "menu" to "菜单与快捷", "build" to "建造模式").forEach { (g, lbl) ->
                                FilterChip(
                                    selected = groupFilter == g,
                                    onClick = { groupFilter = g },
                                    label = { Text(lbl) },
                                )
                            }
                        }
                        val buildBindings = remember { PcPetitPlanetCatalog.effectiveBindings(buildMode = true, toolGroup = 0) }
                        filteredActions.forEach { spec ->
                            val chords = if (groupFilter == "build") buildBindings[spec.id].orEmpty() else spec.defaultChords
                            if (chords.isNotEmpty()) {
                                Row(
                                    modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                ) {
                                    Text(spec.name, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                                    ChordBadgeRow(
                                        chord = chords.first(),
                                        layout = previewLayout,
                                        isLongPress = spec.mode == PcTriggerMode.LONG,
                                    )
                                }
                                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f))
                            }
                        }
                    }
                }
            },
        )
    }

    @Composable
    private fun DiagnosticsHubScreen(
        metrics: AdaptiveLayoutMetrics,
        activation: ActivationSnapshot,
        allControllers: List<ControllerReading>,
    ) {
        val touchEngineManager = remember { TouchEngineRuntime.get(this) }
        val engineState by touchEngineManager.state.collectAsState()
        val a11yStatus by PadProbeService.engineStatus.collectAsState()
        val a11yService = PadProbeService.current.value
        val state = shizuku.status.value
        val externalReady = state.running && state.authorized && state.uid == 2000 &&
            (state.version ?: 0) >= 13 && state.injectEvents == true
        val backendReady = when (activation.backend) {
            ActivationBackendMode.EXTERNAL_SHIZUKU -> externalReady && activation.state == ActivationState.ACTIVE
            ActivationBackendMode.BUILT_IN_ADB -> activation.isReady && (activation.connectionPort ?: 0) > 0
        }
        val capabilities = EngineCapabilitySnapshot(
            apiLevel = Build.VERSION.SDK_INT,
            accessibilityServiceConnected = a11yService != null,
            accessibilityJoystickCapable = Build.VERSION.SDK_INT >= 34,
            accessibilityGestureCapable = a11yService?.canPerformGesturesNow() == true,
            wirelessAdbReady = activation.backend == ActivationBackendMode.BUILT_IN_ADB && backendReady,
            shizukuReady = activation.backend == ActivationBackendMode.EXTERNAL_SHIZUKU && backendReady,
            targetGameForeground = a11yStatus.targetForeground,
        )
        val engineResolution = touchEngineManager.resolve(capabilities, engineState.preference)
        val report = SystemHealthEvaluator.evaluate(
            SystemHealthInput(
                apiLevel = Build.VERSION.SDK_INT,
                enginePreference = engineState.preference,
                selectedEngine = engineResolution.selectedEngine,
                activationBackend = activation.backend,
                activationState = activation.state,
                activationReady = backendReady,
                accessibilityConnected = a11yService != null,
                accessibilityGestureCapable = a11yService?.canPerformGesturesNow() == true,
                overlayPermissionGranted = overlayAllowed,
                usageAccessGranted = usageAccessGranted,
                notificationsEnabled = activation.notificationsEnabled,
                wifiConnected = activation.wifiConnected,
                developerOptionsEnabled = activation.developerOptionsEnabled,
                wirelessDebuggingEnabled = activation.wirelessDebuggingEnabled,
                hasAdbCredentials = activation.hasCredentials,
                shizukuRunning = state.running,
                shizukuAuthorized = state.authorized,
                connectedControllerCount = allControllers.size,
                verifiedControllerInput = allControllers.any { it.inputVerified },
                suspectedKeyboardGamepadCount = controllerMonitor.suspectedKeyboardGamepads.value.size,
                profileWarning = profileWarning,
                lastActivationError = activation.lastError,
                cancelledAccessibilityBatches = a11yStatus.metrics.cancelledBatches,
            ),
        )

        fun executeRepair(action: RepairActionKind) {
            when (action) {
                RepairActionKind.NONE -> Unit
                RepairActionKind.OPEN_ACCESSIBILITY -> openAccessibilitySettings()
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
                RepairActionKind.RECOVER_SERVICE -> activationManager.recover()
                RepairActionKind.SWITCH_TO_WIRELESS_ADB -> {
                    touchEngineManager.setPreference(EnginePreference.WIRELESS_ADB, capabilities)
                    startActivity(Intent(this, ActivationWizardActivity::class.java))
                }
            }
        }

        AdaptiveTwoPaneContent(
            metrics = metrics,
            leftPane = {
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = PetitCardShape,
                    colors = petitCardColors(),
                    border = petitCardBorder(),
                ) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text(report.headline, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                                Text(report.summary, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            StatusPill(
                                text = "${report.readinessScore} 分",
                                tone = when {
                                    report.allRequiredReady -> StatusTone.SUCCESS
                                    report.readinessScore >= 60 -> StatusTone.WARNING
                                    else -> StatusTone.ERROR
                                },
                            )
                        }
                        LinearProgressIndicator(
                            progress = { report.readinessScore / 100f },
                            modifier = Modifier.fillMaxWidth(),
                        )
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Button(
                                onClick = { startActivity(Intent(this@MainActivity, DiagnosticsActivity::class.java)) },
                                modifier = Modifier.weight(1f),
                            ) { Text("完整诊断与导出日志") }
                            OutlinedButton(
                                onClick = { startActivity(Intent(this@MainActivity, ActivationWizardActivity::class.java)) },
                                modifier = Modifier.weight(1f),
                            ) { Text("激活向导") }
                        }
                    }
                }

                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = PetitCardShape,
                    colors = petitCardColors(),
                    border = petitCardBorder(),
                ) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Text("权限与通道状态检测", style = MaterialTheme.typography.titleMedium)
                        report.permissions.forEach { item ->
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                        Text(item.title, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                                    }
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
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = PetitCardShape,
                    colors = petitCardColors(),
                    border = petitCardBorder(),
                ) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Text("自动故障诊断（${report.faults.size}）", style = MaterialTheme.typography.titleMedium)
                        if (report.faults.isEmpty()) {
                            Text(
                                "未检测到权限、通道或手柄连接异常，可直接返回首页启动游戏。",
                                style = MaterialTheme.typography.bodySmall,
                                color = PetitPadColors.SuccessGreen,
                            )
                        } else {
                            report.faults.forEach { fault ->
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
                                    Text("建议：${fault.solution}", style = MaterialTheme.typography.bodySmall)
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
            },
        )
    }

    @Composable
    private fun DeveloperDebugWorkspace(
        metrics: AdaptiveLayoutMetrics,
        section: Int,
        onSelectSection: (Int) -> Unit,
    ) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(horizontal = metrics.horizontalPaddingDp.dp, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf("手柄原始数据", "触控靶区", "服务与后台实验", "Shizuku 输入").forEachIndexed { index, label ->
                    FilterChip(
                        selected = section == index,
                        onClick = { onSelectSection(index) },
                        label = { Text(label) },
                    )
                }
            }
            Column(
                modifier = Modifier
                    .weight(1f)
                    .verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                when (section) {
                    0 -> ControllerPanel()
                    1 -> TouchPanel()
                    2 -> ServicePanel()
                    else -> InputPanel()
                }
            }
        }
    }

    @Composable
    private fun PermissionServiceStatusCard(snapshot: ActivationSnapshot, onOpenWizard: () -> Unit) {
        val activatingStates = setOf(
            ActivationState.CHECKING,
            ActivationState.DISCOVERING_PAIRING_SERVICE,
            ActivationState.PAIRING,
            ActivationState.DISCOVERING_CONNECTION_SERVICE,
            ActivationState.CONNECTING,
            ActivationState.CONNECTED,
            ActivationState.STARTING_SERVICE,
            ActivationState.VERIFYING_PERMISSION,
            ActivationState.RECOVERING,
        )
        val inProgress = snapshot.state in activatingStates || snapshot.isBusy
        val statusHeadline = when (snapshot.state) {
            ActivationState.ACTIVE -> if (snapshot.mappingRunning) "映射服务运行中" else "映射服务已就绪"
            ActivationState.DISCONNECTED -> "映射服务已断开"
            ActivationState.PERMISSION_REVOKED, ActivationState.PERMISSION_REQUIRED -> "权限已失效，需要重新授权"
            ActivationState.FAILED -> "激活或连接遇到问题"
            ActivationState.PAIRED -> "已完成本机配对，可启动映射服务"
            else -> if (inProgress) "正在激活与验证服务…" else "尚未激活手柄映射服务"
        }

        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = PetitCardShape,
            colors = petitCardColors(),
            border = petitCardBorder(),
        ) {
            Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text("激活通道 · ${snapshot.backend.title}", Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
                    TextButton(onClick = onOpenWizard) {
                        Text(if (snapshot.isReady) "切换/向导" else "激活向导")
                    }
                    TextButton(onClick = {
                        startActivity(Intent(this@MainActivity, DiagnosticsActivity::class.java))
                    }) { Text("排查") }
                }
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    if (snapshot.isReady) {
                        Canvas(modifier = Modifier.size(20.dp)) {
                            val r = size.minDimension / 2f
                            drawCircle(color = PetitPadColors.SuccessGreen, radius = r, center = center)
                            val check = Path().apply {
                                moveTo(center.x - r * 0.45f, center.y + r * 0.05f)
                                lineTo(center.x - r * 0.12f, center.y + r * 0.38f)
                                lineTo(center.x + r * 0.48f, center.y - r * 0.32f)
                            }
                            drawPath(
                                path = check,
                                color = Color.White,
                                style = Stroke(
                                    width = 2.2.dp.toPx(),
                                    cap = StrokeCap.Round,
                                    join = StrokeJoin.Round,
                                ),
                            )
                        }
                    }
                    Text(
                        statusHeadline,
                        color = if (snapshot.isReady) PetitPadColors.SuccessGreen else MaterialTheme.colorScheme.primary,
                        style = MaterialTheme.typography.titleSmall,
                    )
                }
                Text(
                    "连接：${snapshot.serviceConnectionStatus.label} · 按键：${snapshot.keyOutputStatus.label} · 触控：${snapshot.touchOutputStatus.label} · 窗口：${snapshot.targetWindowStatus.label}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                if (snapshot.detail.isNotEmpty() && !snapshot.isReady) {
                    Text(snapshot.detail, style = MaterialTheme.typography.bodySmall)
                }
                if (inProgress) {
                    LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                }
                when (snapshot.state) {
                    ActivationState.ACTIVE -> Unit
                    ActivationState.DISCONNECTED -> Button(
                        onClick = { activationManager.recover() },
                        enabled = !inProgress,
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("重新连接") }
                    ActivationState.PERMISSION_REVOKED, ActivationState.PERMISSION_REQUIRED -> Button(
                        onClick = onOpenWizard,
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("恢复权限") }
                    ActivationState.FAILED -> OutlinedButton(
                        onClick = { startActivity(Intent(this@MainActivity, DiagnosticsActivity::class.java)) },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("查看解决方法") }
                    else -> Button(
                        onClick = onOpenWizard,
                        enabled = !inProgress,
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text(if (snapshot.state == ActivationState.PAIRED) "启动映射服务" else "立即激活") }
                }
            }
        }
    }

    @Composable
    private fun ControllerPanel() {
        val readings = controllerMonitor.readings.value
        Text("已检测到 ${readings.size} 个控制器", style = MaterialTheme.typography.titleLarge)
        if (readings.isEmpty()) Text("通过系统蓝牙设置或 USB 连接手柄，然后移动摇杆或按键。")
        readings.forEach { ControllerCard(it) }
    }

    @Composable
    private fun ControllerCard(reading: ControllerReading) {
        val state = reading.state
        val heldButtons = listOf(
            "A/Cross" to state.buttonSouth, "B/Circle" to state.buttonEast,
            "X/Square" to state.buttonWest, "Y/Triangle" to state.buttonNorth,
            "L1" to state.leftShoulder, "R1" to state.rightShoulder,
            "L3" to state.leftStickButton, "R3" to state.rightStickButton,
            "Options" to state.options, "Create" to state.share, "PS/MODE" to state.ps,
        ).filter { it.second }.joinToString { it.first }.ifEmpty { "无" }
        Card(Modifier.fillMaxWidth(), shape = PetitCardShape, colors = petitCardColors(), border = petitCardBorder()) {
            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                Text("${reading.profile.modelName} (${reading.name})", style = MaterialTheme.typography.titleMedium)
                Text(
                    listOfNotNull(
                        reading.profile.layout.title,
                        reading.profile.compatibility.label,
                        ControllerMonitor.usbId(reading.vendor, reading.product),
                        "ID ${reading.id}",
                        reading.transport,
                    ).joinToString(" · "),
                )
                Text(
                    "L ${number(state.leftStickX)}, ${number(state.leftStickY)}    " +
                        "R ${number(state.rightStickX)}, ${number(state.rightStickY)}",
                    fontFamily = FontFamily.Monospace,
                )
                Text(
                    "L2 ${number(state.leftTrigger)}    R2 ${number(state.rightTrigger)}    " +
                        "D-pad ${state.dpad.x}, ${state.dpad.y}",
                    fontFamily = FontFamily.Monospace,
                )
                Text("按住 $heldButtons")
                Text("声明轴 ${reading.axes.ifEmpty { "无 joystick 轴" }}")
                Text("按键 ${reading.keys} · ${reading.lastKey}")
                Text("摇杆 ${reading.motions} · ${reading.lastMotion}")
            }
        }
    }

    @Composable
    private fun TouchPanel() {
        var surface by remember { mutableStateOf<TouchSurface?>(null) }
        val service = PadProbeService.current.value
        Text("触控靶区", style = MaterialTheme.typography.titleLarge)
        if (service == null) {
            OutlinedButton(onClick = ::openAccessibilitySettings) { Text("启用无障碍验证服务") }
        }
        AndroidView(
            factory = { context -> TouchSurface(context, touch).also { surface = it } },
            modifier = Modifier.fillMaxWidth().height(156.dp),
        )
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            TouchCase.entries.forEach { case ->
                OutlinedButton(onClick = { touch.start(case, surface, service) }, enabled = !touch.busy.value) {
                    Text(case.title)
                }
            }
        }
        Text(surface?.rawEvent?.value ?: "等待触控事件")
        Text(touch.result.value)
    }

    private fun launchTarget(
        touch: Boolean,
        live: Boolean = false,
        game: String = GameProfile.TEST_PACKAGE,
        controller: ControllerReading? = null,
        quick: Boolean = false,
        backendMode: ActivationBackendMode = ActivationBackendMode.BUILT_IN_ADB,
        builtInPort: Int = 0,
    ) {
        val target = packageManager.getLaunchIntentForPackage(game)
        if (target == null) {
            notice = "未找到可启动应用 · $game"
            engine.detail.value = notice
            return
        }
        val gamepadId = controller?.id ?: -1
        val service = Intent(this, io.petitpad.poc.overlay.OverlayService::class.java)
            .putExtra("touch", touch)
            .putExtra("live", live)
            .putExtra("package", game)
            .putExtra("backendMode", backendMode.name)
            .putExtra("localPort", if (backendMode == ActivationBackendMode.BUILT_IN_ADB) builtInPort else 0)
            .putExtra("quick", quick)
            .putExtra("gamepadId", gamepadId)
            .putExtra("gamepadVendor", controller?.vendor ?: 0)
            .putExtra("gamepadProduct", controller?.product ?: 0)
            .putExtra("gamepadBus", controller?.transportType?.evdevBusHex ?: "")
            .putExtra("gamepadName", controller?.name.orEmpty())

        if (game == GameProfile.TEST_PACKAGE) {
            if (touch) target.setClassName(game, "$game.TouchTestActivity")
            val onExit = io.petitpad.poc.overlay.TargetLifetime(applicationContext).forTarget()
            target.addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP)
            target.putExtra("onExit", onExit).putExtra("live", live)
        }
        engine.disconnect()
        try {
            if (gamepadId >= 0) {
                if (pendingLaunch != null) return
                notice = ""
                val result = object : android.os.ResultReceiver(android.os.Handler(mainLooper)) {
                    override fun onReceiveResult(resultCode: Int, resultData: Bundle?) {
                        if (pendingLaunch !== this) return
                        pendingLaunch = null
                        if (resultCode != RESULT_OK) {
                            notice = "手柄未就绪，请检查蓝牙连接与权限服务后重试"
                            return
                        }
                        if (!lifecycle.currentState.isAtLeast(androidx.lifecycle.Lifecycle.State.RESUMED) ||
                            runCatching { startActivity(target) }.isFailure
                        ) {
                            stopService(service)
                            notice = "启动已取消"
                        }
                    }
                }
                pendingLaunch = result
                service.putExtra("launch", result)
            }
            startForegroundService(service)
            if (gamepadId < 0) startActivity(target)
        } catch (e: RuntimeException) {
            pendingLaunch = null
            stopService(service)
            notice = "启动失败 · ${e.javaClass.simpleName}"
            engine.detail.value = notice
        }
    }

    private class LaunchStep(val hint: String?, val label: String, val action: () -> Unit)

    @Composable
    private fun InputPanel() {
        val state = shizuku.status.value
        Text("系统输入", style = MaterialTheme.typography.titleLarge)
        Text(
            when {
                !state.running -> "未连接 Shizuku，请用 ADB 启动服务"
                !state.authorized -> state.detail
                else -> "Shizuku API ${state.version} · UID ${state.uid} · 已授权"
            },
        )
        Text(engine.detail.value)
        val active = profile
        val mode = active?.let { InputRouter.resolve(it.mode, it.confirmed) }
        Text(
            if (active == null) "请检查游戏配置"
            else "${active.name}  ·  ${active.layout.name}  ·  ${mode?.title ?: "待确认"}",
        )
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = {
                startActivity(Intent(this@MainActivity, io.petitpad.poc.presentation.GameProfileEditor::class.java))
            }) { Text("游戏配置") }
            OutlinedButton(onClick = {
                startActivity(Intent(this@MainActivity, io.petitpad.poc.presentation.KeyboardEditor::class.java))
            }) { Text("编辑键盘") }
        }
        if (state.authorized && state.injectEvents == true && state.uid == 2000) {
            var allowed by remember { mutableStateOf(Settings.canDrawOverlays(this)) }
            val permission = androidx.activity.compose.rememberLauncherForActivityResult(
                androidx.activity.result.contract.ActivityResultContracts.StartActivityForResult(),
            ) { allowed = Settings.canDrawOverlays(this) }
            if (!allowed) {
                Button(onClick = {
                    permission.launch(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, "package:$packageName".toUri()))
                }) { Text("设置悬浮窗权限") }
            } else {
                when {
                    active == null || mode == null -> Text("可先使用靶场。请在游戏配置中选择模式或确认自动模式。")
                    mode == Mode.TOUCH && Build.VERSION.SDK_INT < 36 ->
                        Text("此系统只提供触控回放测试，实时触控需要已验证的 Android 16 环境。")
                    else -> Button(onClick = {
                        launchTarget(
                            mode == Mode.TOUCH,
                            mode == Mode.TOUCH,
                            active.packageName,
                            backendMode = ActivationBackendMode.EXTERNAL_SHIZUKU,
                        )
                    }) { Text("启动 · ${active.name}") }
                }
                Button(onClick = { launchTarget(false, backendMode = ActivationBackendMode.EXTERNAL_SHIZUKU) }) { Text("打开键盘靶场") }
                if (Build.VERSION.SDK_INT >= 36) {
                    Button(onClick = { launchTarget(true, true, backendMode = ActivationBackendMode.EXTERNAL_SHIZUKU) }) { Text("触控靶场 · 实时") }
                }
                Button(onClick = { launchTarget(true, backendMode = ActivationBackendMode.EXTERNAL_SHIZUKU) }) { Text("触控靶场 · 松手后回放") }
                Text("回放模式会等所有按键松开再发送触摸。回放期间请勿触屏。旋转后需重开靶场。")
            }
        }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (state.running && !state.authorized) {
                Button(onClick = shizuku::requestPermission) { Text("请求授权") }
            } else if (engine.ready.value) {
                Button(onClick = { engine.disconnect() }) { Text("断开连接") }
            } else {
                Button(onClick = engine::connect, enabled = state.running) { Text("验证输入服务") }
            }
            OutlinedButton(onClick = shizuku::refresh) { Text("刷新状态") }
        }
    }

    @Composable
    private fun ServicePanel() {
        val state = shizuku.status.value
        val service = PadProbeService.current.value
        val background = BackgroundProbe.result.value
        var target by rememberSaveable { mutableStateOf("") }
        var observeAxes by rememberSaveable { mutableStateOf(false) }
        val packageName = target.trim()
        Text("Shizuku", style = MaterialTheme.typography.titleLarge)
        Text(
            "管理器 ${if (state.installed) "已安装" else "未检测到"} · Binder " +
                "${if (state.running) "已连接" else "未连接"} · 应用授权 " +
                if (state.authorized) "已获准" else "未获准",
        )
        if (state.detail.isNotEmpty()) Text(state.detail)
        if (state.authorized) {
            Text("服务 UID ${state.uid} · API ${state.version}")
            Text("INJECT_EVENTS ${permission(state.injectEvents)} · MONITOR_INPUT ${permission(state.monitorInput)}")
            Text("远端权限探针 · 触控测试使用无障碍服务")
        }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = shizuku::refresh) { Text("刷新状态") }
            if (state.running && !state.authorized) {
                Button(onClick = shizuku::requestPermission) { Text("请求授权") }
            }
        }
        if (state.authorized && state.uid == 2000 && state.injectEvents == true && service != null) {
            if (leftStickTrial.active.value) {
                OutlinedButton(onClick = { leftStickTrial.stop("已手动停止") }) { Text("停止左摇杆验证") }
            } else {
                Button(onClick = leftStickTrial::start, enabled = !shellSample.active.value && !background.active) {
                    Text("验证游戏左摇杆")
                }
            }
        }
        if (leftStickTrial.status.value.isNotEmpty()) Text(leftStickTrial.status.value)
        if (state.authorized && state.uid == 2000) {
            if (shellSample.active.value) {
                OutlinedButton(onClick = shellSample::stop) { Text("停止 Shizuku 采样") }
            } else {
                OutlinedButton(onClick = shellSample::start) { Text("Shizuku 采样 60 秒") }
            }
        }
        if (shellSample.detail.value.isNotEmpty()) Text(shellSample.detail.value)
        shellSample.reading.value?.let {
            Text("UserService UID ${it.getInt("uid")} · 按键 ${it.getInt("keys")} · 轴事件 ${it.getInt("motions")}")
            Text("按键 ${it.getString("keyCodes").orEmpty().ifEmpty { "无" }}")
            Text("轴 ${it.getString("axes").orEmpty().ifEmpty { "无" }}")
            it.getString("last")?.takeIf(String::isNotEmpty)?.let { sample -> Text("最近事件 $sample") }
        }
        Text("后台手柄实验", style = MaterialTheme.typography.titleLarge)
        Text("无障碍服务 ${if (service != null) "已连接" else "未连接"}")
        if (service == null) OutlinedButton(onClick = ::openAccessibilitySettings) { Text("打开无障碍设置") }
        OutlinedTextField(
            value = target,
            onValueChange = { target = it },
            label = { Text("目标应用包名") },
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
            enabled = !background.active,
        )
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Switch(checked = observeAxes, onCheckedChange = { observeAxes = it }, enabled = !background.active)
            Text("采集摇杆事件，实验期间目标应用可能收不到摇杆输入")
        }
        if (background.active) {
            OutlinedButton(onClick = { BackgroundProbe.stop("手动停止") }) { Text("停止实验") }
            Text(
                if (leftStickTrial.active.value) "切回探索画面，先让左摇杆回中。"
                else "现在切到目标应用操作手柄，30 秒内记录样本。",
            )
        } else {
            Button(
                enabled = service != null && packageName != this.packageName && PACKAGE.matches(packageName),
                onClick = { BackgroundProbe.start(packageName, observeAxes) },
            ) { Text("开始 30 秒实验") }
        }
        Text(background.outcome)
        if (background.target.isNotEmpty()) {
            Text("目标 ${background.target} · 窗口事件 ${if (background.targetSeen) "已观察" else "未观察"}")
            Text("后台按键 ${background.keys} · 摇杆 ${background.motions}")
            if (background.lastKey.isNotEmpty()) Text(background.lastKey)
            if (background.lastMotion.isNotEmpty()) Text(background.lastMotion)
        }
    }

    private fun openAccessibilitySettings() = startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
    private fun number(value: Float) = String.format(Locale.ROOT, "%+.2f", value)
    private fun permission(value: Boolean?) = when (value) {
        null -> "未查询"
        true -> "已授予"
        false -> "未授予"
    }

    private companion object {
        val PACKAGE = Regex("[a-zA-Z][a-zA-Z0-9_]*(\\.[a-zA-Z][a-zA-Z0-9_]*)+")
    }
}
