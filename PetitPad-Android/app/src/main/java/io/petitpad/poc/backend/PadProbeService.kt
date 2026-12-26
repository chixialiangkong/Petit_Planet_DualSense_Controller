package io.petitpad.poc.backend

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityServiceInfo
import android.accessibilityservice.GestureDescription
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.res.Configuration
import android.graphics.Rect
import android.hardware.display.DisplayManager
import android.hardware.input.InputManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import android.view.Display
import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.Surface
import android.view.WindowInsets
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityWindowInfo
import android.widget.Toast
import androidx.compose.runtime.mutableStateOf
import io.petitpad.poc.controller.ButtonLayoutFamily
import io.petitpad.poc.controller.ControllerBindingManager
import io.petitpad.poc.controller.ControllerDeviceRegistry
import io.petitpad.poc.controller.ControllerMonitor
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.controller.HapticsConfig
import io.petitpad.poc.controller.HapticsManager
import io.petitpad.poc.feedback.DefaultFeedbackEngine
import io.petitpad.poc.feedback.FeedbackEngine
import io.petitpad.poc.input.bridge.GameRuntimeInputBridge
import io.petitpad.poc.input.capture.DeviceCapabilityBuilder
import io.petitpad.poc.input.capture.DeviceClassifier
import io.petitpad.poc.input.capture.KeyInputAdapter
import io.petitpad.poc.input.capture.MotionInputAdapter
import io.petitpad.poc.input.diagnostic.InputDiagnosticsRuntime
import io.petitpad.poc.input.model.DeviceCapabilities
import io.petitpad.poc.input.normalize.ButtonLookupResult
import io.petitpad.poc.input.normalize.ButtonNormalizer
import io.petitpad.poc.input.normalize.InputNormalizer
import io.petitpad.poc.input.profile.DeviceAutoProfileMatcher
import io.petitpad.poc.input.profile.DeviceProfileRepository
import io.petitpad.poc.mapping.GameMappingRuntime
import io.petitpad.poc.mapping.GameRuntimeConfig
import io.petitpad.poc.overlay.CursorOverlayManager
import io.petitpad.poc.overlay.InGameHintModelBuilder
import io.petitpad.poc.overlay.InGameHintsOverlayManager
import io.petitpad.poc.overlay.MvpCalibrationDefaults
import io.petitpad.poc.overlay.MvpLiveCalibrationOverlayManager
import io.petitpad.poc.overlay.TouchDebugOverlayManager
import io.petitpad.poc.input.Point
import io.petitpad.poc.mapping.PcPetitPlanetCatalog
import io.petitpad.poc.profile.PetitPlanetGameRuleSet
import io.petitpad.poc.profile.ResolvedActionOutput
import io.petitpad.poc.presentation.DiagnosticsLogBuffer
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.ScreenCoordMapper
import io.petitpad.poc.touch.AccessibilityGestureScheduler
import io.petitpad.poc.touch.ActiveEngineKind
import io.petitpad.poc.touch.AndroidAccessibilityStrokeBridge
import io.petitpad.poc.touch.GestureBackend
import io.petitpad.poc.touch.GestureSchedulerMetrics
import io.petitpad.poc.touch.TouchEngineRuntime
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

data class AccessibilityEngineStatus(
    val serviceConnected: Boolean = false,
    val mappingActive: Boolean = false,
    val paused: Boolean = false,
    val targetPackage: String = GameProfile.PLANET_PACKAGE,
    val targetForeground: Boolean = false,
    val menuCursorActive: Boolean = false,
    val activeControllerName: String = "",
    val canPerformGestures: Boolean = false,
    val joystickSourceSupported: Boolean = Build.VERSION.SDK_INT >= 34,
    val metrics: GestureSchedulerMetrics = GestureSchedulerMetrics(),
    val lastNotice: String = "",
)

/**
 * Dual-purpose AccessibilityService:
 * 1) Android 14+ Primary Accessibility Touch Engine (Section 5):
 *    - Foreground game window detection (TYPE_WINDOW_STATE_CHANGED | TYPE_WINDOWS_CHANGED)
 *    - Controller KeyEvent filtering (onKeyEvent) & API 34+ Joystick MotionEvent capture (onMotionEvent)
 *    - Shares the exact same [GameMappingRuntime] with the Wireless ADB Engine (zero duplicated mapping logic)
 *    - Outputs unified multi-touch gestures via single-stream [AccessibilityGestureScheduler] (`continueStroke`)
 *    - Controller-only haptics via [ControllerHaptics], screen-off & controller-disconnect cleanup
 * 2) Backward-compatible [BackgroundProbe] and [GestureBackend] support for existing test tools.
 */
class PadProbeService : AccessibilityService(), GestureBackend {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val inputManager by lazy { getSystemService(InputManager::class.java) }
    private val deviceProfileStore by lazy { DeviceProfileRepository.get(this) }
    private val inputNormalizer by lazy {
        InputNormalizer(profileLookup = { sig -> deviceProfileStore.load(sig) })
    }
    private val deviceCapsById = linkedMapOf<Int, DeviceCapabilities>()
    private val hapticsManager by lazy {
        HapticsManager(
            context = this,
            controllerDeviceProvider = ::resolveActiveControllerDevice,
        )
    }
    private val feedbackEngine: FeedbackEngine by lazy { DefaultFeedbackEngine(hapticsManager) }
    private val cursorOverlay by lazy { CursorOverlayManager(this, useAccessibilityOverlay = true) }
    private val hintsOverlay by lazy { InGameHintsOverlayManager(this, useAccessibilityOverlay = true) }
    private val touchDebugOverlay by lazy { TouchDebugOverlayManager(this, useAccessibilityOverlay = true) }
    private var mvpCalibrationOverlay: MvpLiveCalibrationOverlayManager? = null
    private var lastA11yInputSummary = "就绪"
    private var reportRate = io.petitpad.poc.input.ReportRate()
    private var lastMotionPublishAtMs = 0L
    private var lastTickPublishAtMs = 0L
    private val displayManager by lazy { getSystemService(DisplayManager::class.java) }
    private val displayListener = object : DisplayManager.DisplayListener {
        override fun onDisplayAdded(displayId: Int) = Unit
        override fun onDisplayRemoved(displayId: Int) = Unit
        override fun onDisplayChanged(displayId: Int) {
            if (displayId == Display.DEFAULT_DISPLAY && mappingActive) {
                syncRuntimeRectIfChanged()
            }
        }
    }
    private val capabilityNotifier by lazy {
        EngineCapabilityNotifier(
            cooldownMs = EngineCapabilityNotifier.DEFAULT_COOLDOWN_MS,
            clockMs = SystemClock::elapsedRealtime,
            onNotify = { keyCode, message ->
                DiagnosticsLogBuffer.record("A11yEngine", "按键输出降级提示 (keyCode=$keyCode): $message")
                mainHandler.post {
                    runCatching {
                        Toast.makeText(applicationContext, message, Toast.LENGTH_SHORT).show()
                    }
                    runCatching {
                        sendBroadcast(
                            Intent(EngineCapabilityNotifier.ACTION_HINT_SWITCH_ENGINE)
                                .setPackage(packageName)
                                .putExtra(EngineCapabilityNotifier.EXTRA_KEY_CODE, keyCode)
                                .putExtra(EngineCapabilityNotifier.EXTRA_MESSAGE, message),
                        )
                    }
                    publishStatus(message)
                }
            },
        )
    }

    private val foregroundMonitor by lazy {
        ForegroundGameMonitor(
            initialTargetPackage = targetPackage,
            pollIntervalMs = ForegroundGameMonitor.DEFAULT_POLL_INTERVAL_MS,
            queryUsageStatsForegroundPackage = { UsageStatsHelper.queryLatestForegroundPackage(this) },
            onTargetStateChanged = { isTargetGame, observedPkg ->
                mainHandler.post {
                    onForegroundGameStateChanged(isTargetGame, observedPkg)
                }
            },
        )
    }

    private val bindingManager by lazy {
        ControllerBindingManager(
            maxSlots = 1,
            onControllerDisconnected = { slot ->
                if (mappingActive) {
                    mainHandler.post {
                        releaseActiveTouches("手柄已断开（${slot.name.ifBlank { "槽位${slot.slotIndex}" }}），已安全释放全部触点")
                        DiagnosticsLogBuffer.record("A11yEngine", "手柄断开连接 (descriptor=${slot.descriptor})，保留槽位等待重连")
                    }
                }
            },
        )
    }

    private var scheduler: AccessibilityGestureScheduler<GestureDescription.StrokeDescription>? = null
    private var runtime: GameMappingRuntime? = null
    private var activeProfile: GameProfile? = null
    private var hapticsConfig: HapticsConfig = HapticsConfig()
    private var targetPackage: String = GameProfile.PLANET_PACKAGE
    private var mappingActive: Boolean = false
    private var mappingPaused: Boolean = false
    private var targetForeground: Boolean = false
    private var lastObservedPackage: String = ""
    private var tickScheduled: Boolean = false

    private val tickRunnable = object : Runnable {
        override fun run() {
            tickScheduled = false
            val rt = runtime ?: return
            if (!mappingActive || mappingPaused || !foregroundMonitor.isGameActive()) return
            val now = SystemClock.uptimeMillis()
            var progressed = false
            if (rt.hasWorkDue(now)) {
                rt.tick(now)
                progressed = true
            }
            if (scheduler?.needsRecoveryDispatch == true) {
                scheduler?.retryPendingDispatch()
                progressed = true
            }
            if (progressed && now - lastTickPublishAtMs >= 150L) {
                lastTickPublishAtMs = now
                publishStatus()
            }
            if (rt.needsTick || scheduler?.needsRecoveryDispatch == true) {
                val delayMs = if (rt.needsTick) rt.nextWorkDelayMs(now, rt.config.tickIntervalMs) else 24L
                scheduleTick(delayMs)
            }
        }
    }

    private val screenOffReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (mappingActive) {
                foregroundMonitor.forceInactive("screen_off")
                releaseActiveTouches("屏幕已关闭，已自动释放全部触点")
            }
        }
    }

    private fun registerUsableDevice(device: InputDevice): DeviceCapabilities? {
        if (device.isVirtual) return null
        val caps = DeviceCapabilityBuilder.fromInputDevice(device)
        val cls = inputNormalizer.registerOrUpdateDevice(caps)
        val saved = deviceProfileStore.load(caps.deviceSignature)
        if (!DeviceClassifier.isAuthorizedForMapping(cls, saved)) {
            return null
        }
        deviceCapsById[device.id] = caps
        return caps
    }

    private val deviceListener = object : InputManager.InputDeviceListener {
        override fun onInputDeviceAdded(deviceId: Int) {
            if (!mappingActive) return
            val dev = inputManager?.getInputDevice(deviceId) ?: return
            val caps = registerUsableDevice(dev) ?: return
            val desc = caps.descriptor.ifBlank { caps.deviceSignature }
            val slot = bindingManager.onDeviceAdded(desc, deviceId, dev.vendorId, dev.productId, dev.name)
            if (slot != null) {
                inputNormalizer.setActiveDevice(deviceId, SystemClock.uptimeMillis())
                DiagnosticsLogBuffer.record("A11yEngine", "手柄已连接/重连：${dev.name} (id=$deviceId, slot=${slot.slotIndex})")
                publishStatus("手柄已重连：${dev.name}")
            } else {
                DiagnosticsLogBuffer.record("A11yEngine", "忽略未绑定手柄抢占尝试：${dev.name} (id=$deviceId)")
            }
        }

        override fun onInputDeviceRemoved(deviceId: Int) {
            if (!mappingActive) return
            deviceCapsById.remove(deviceId)
            val resets = inputNormalizer.onDeviceRemoved(deviceId, "手柄已断开连接", SystemClock.uptimeMillis())
            runtime?.let { GameRuntimeInputBridge.dispatchAll(resets, it) }
            bindingManager.onDeviceRemoved(deviceId)
        }

        override fun onInputDeviceChanged(deviceId: Int) {
            if (!mappingActive || !bindingManager.isDeviceAllowed(deviceId)) return
            val dev = inputManager?.getInputDevice(deviceId)
            if (dev == null || registerUsableDevice(dev) == null) {
                deviceCapsById.remove(deviceId)
                inputNormalizer.onDeviceRemoved(deviceId, "设备能力变更失效", SystemClock.uptimeMillis())
                bindingManager.onDeviceRemoved(deviceId)
            } else {
                inputNormalizer.resetDevice(deviceId, "设备能力变更，重新校准", SystemClock.uptimeMillis())
            }
        }
    }

    override fun onServiceConnected() {
        current.value = this
        scheduler = AccessibilityGestureScheduler(
            bridge = AndroidAccessibilityStrokeBridge(this, mainHandler),
            segmentMs = 20L,
            tapMs = 36L,
            holdKeepAliveMs = 48L,
        )
        runCatching {
            registerReceiver(screenOffReceiver, IntentFilter(Intent.ACTION_SCREEN_OFF), RECEIVER_NOT_EXPORTED)
        }
        runCatching {
            inputManager?.registerInputDeviceListener(deviceListener, mainHandler)
        }
        runCatching {
            displayManager?.registerDisplayListener(displayListener, mainHandler)
        }
        updateObservationSources()
        publishStatus("无障碍服务已连接")
        Log.i("PetitPlanet", "Accessibility connected")
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        if (mappingActive) {
            syncRuntimeRectIfChanged()
        }
    }

    fun startAccessibilityMapping(
        profile: GameProfile,
        deviceId: Int = -1,
        hapticsCfg: HapticsConfig = HapticsConfig(),
    ): Boolean {
        val info = serviceInfo
        if (info == null || (info.capabilities and AccessibilityServiceInfo.CAPABILITY_CAN_PERFORM_GESTURES) == 0) {
            publishStatus("当前无障碍服务未授予手势能力")
            return false
        }
        stopAccessibilityMapping()
        activeProfile = profile
        hapticsConfig = hapticsCfg
        targetPackage = profile.packageName
        bindingManager.clear()
        deviceCapsById.clear()
        deviceProfileStore.invalidateCache()
        inputNormalizer.resetAll("初始化无障碍映射会话", SystemClock.uptimeMillis())
        val dev = if (deviceId >= 0) {
            inputManager?.getInputDevice(deviceId)
        } else {
            inputManager?.inputDeviceIds?.asSequence()
                ?.mapNotNull { inputManager?.getInputDevice(it) }
                ?.firstOrNull { ControllerMonitor.isUsableGamepad(it, deviceProfileStore) }
        }
        val activeCaps = dev?.let { registerUsableDevice(it) }
        val activeDeviceProfile = activeCaps?.let {
            DeviceAutoProfileMatcher.resolveEffectiveProfile(it, deviceProfileStore).first
        }
        if (dev != null && activeCaps != null) {
            val desc = activeCaps.descriptor.ifBlank { activeCaps.deviceSignature }
            bindingManager.bind(desc, dev.id, dev.vendorId, dev.productId, dev.name)
            inputNormalizer.setActiveDevice(dev.id, SystemClock.uptimeMillis())
        }

        val rect = resolveCurrentGameRect()
        val effectiveProfile = profile.copy(
            analog = true,
            tuning = profile.tuning.copy(
                pcSchemeEnabled = profile.tuning.pcSchemeEnabled || profile.packageName == GameProfile.PLANET_PACKAGE,
                pcHybridTouch = true,
                pcFullTouch = true,
            ),
        )
        val baseCfg = GameRuntimeConfig.fromProfile(
            profile = effectiveProfile,
            targetSpec = GamepadTargetSpec(
                vendorId = dev?.vendorId ?: 0,
                productId = dev?.productId ?: 0,
                deviceName = dev?.name.orEmpty(),
            ),
        )
        val cfg = GameRuntimeInputBridge.applyDeviceCalibration(
            baseConfig = baseCfg,
            deviceProfile = activeDeviceProfile,
            normalizerAppliesAxisInvert = true,
        )
        val sched = scheduler ?: AccessibilityGestureScheduler(
            bridge = AndroidAccessibilityStrokeBridge(this, mainHandler),
            segmentMs = 20L,
            tapMs = 36L,
            holdKeepAliveMs = 48L,
        ).also { scheduler = it }
        sched.updateSegmentMs(if (cfg.tuning.refreshRateHz >= 90) 16L else 20L)
        sched.cancelAll()

        targetForeground = detectTargetWindowForeground()
        foregroundMonitor.configure(targetPackage, initiallyActive = targetForeground)
        feedbackEngine.updateConfig(hapticsCfg)
        feedbackEngine.reset()
        runtime = GameMappingRuntime(
            config = cfg,
            initialRect = rect,
            clockMs = SystemClock::uptimeMillis,
            emitKey = { code, down ->
                capabilityNotifier.onUnsupportedKeyAttempt(code, down)
                false
            },
            emitTouchFrame = { frame ->
                touchDebugOverlay.recordFrame(frame)
                sched.applyTouchFrame(frame)
            },
            supportsKeyEmission = false,
            isForegroundGameActive = { foregroundMonitor.isGameActive() },
            onMenuCursorChanged = { visible, x, y ->
                cursorOverlay.update(visible, x, y)
            },
            feedbackEngine = feedbackEngine,
            // Accessibility uses single-batch atomic OneShot(tapMs=48ms) taps when minTapDwellMs=0L,
            // eliminating fragile two-batch continueStroke IPC for every button press!
            minTapDwellMs = 0L,
            adaptiveHudPoints = true,
            onSystemBack = { performGlobalAction(GLOBAL_ACTION_BACK) },
        )
        mappingActive = true
        mappingPaused = false
        reportRate = io.petitpad.poc.input.ReportRate()
        lastA11yInputSummary = "就绪"
        mvpCalibrationOverlay?.destroy()
        mvpCalibrationOverlay = MvpLiveCalibrationOverlayManager(
            context = this,
            useAccessibilityOverlay = true,
            rectProvider = { runtime?.contentRect ?: resolveCurrentGameRect() },
            profileProvider = { activeProfile ?: GameProfile.planet() },
            onEditModeChanged = { editing ->
                setMappingPaused(editing)
                mappingActive && mappingPaused == editing
            },
            applyLive = { updateLiveProfile(it) },
        )
        foregroundMonitor.startPolling(mainHandler)
        updateObservationSources()
        DiagnosticsLogBuffer.record("A11yEngine", "已启动无障碍映射引擎，目标=$targetPackage，前台=$targetForeground")
        publishStatus(if (targetForeground) "无障碍映射运行中" else "等待进入目标游戏")
        return true
    }

    /**
     * Hot-reloads calibrated coordinates / tuning into the running Accessibility runtime WITHOUT
     * tearing down overlays, controller bindings, or foreground polling.
     */
    private fun updateLiveProfile(updated: GameProfile): Boolean {
        if (!mappingActive) return false
        val currentRect = runtime?.contentRect ?: resolveCurrentGameRect()
        val dev = resolveActiveControllerDevice()
        val activeCaps = dev?.let { deviceCapsById[it.id] ?: registerUsableDevice(it) }
        val activeDeviceProfile = activeCaps?.let {
            DeviceAutoProfileMatcher.resolveEffectiveProfile(it, deviceProfileStore).first
        }
        val effectiveProfile = updated.copy(
            analog = true,
            tuning = updated.tuning.copy(
                pcSchemeEnabled = updated.tuning.pcSchemeEnabled || updated.packageName == GameProfile.PLANET_PACKAGE,
                pcHybridTouch = true,
                pcFullTouch = true,
            ),
        )
        val baseCfg = GameRuntimeConfig.fromProfile(
            profile = effectiveProfile,
            targetSpec = GamepadTargetSpec(
                vendorId = dev?.vendorId ?: 0,
                productId = dev?.productId ?: 0,
                deviceName = dev?.name.orEmpty(),
            ),
        )
        val cfg = GameRuntimeInputBridge.applyDeviceCalibration(
            baseConfig = baseCfg,
            deviceProfile = activeDeviceProfile,
            normalizerAppliesAxisInvert = true,
        )
        val sched = scheduler ?: return false
        sched.updateSegmentMs(if (cfg.tuning.refreshRateHz >= 90) 16L else 20L)
        if (runtime?.releaseAll() != true) return false
        runtime = GameMappingRuntime(
            config = cfg,
            initialRect = currentRect,
            clockMs = SystemClock::uptimeMillis,
            emitKey = { code, down ->
                capabilityNotifier.onUnsupportedKeyAttempt(code, down)
                false
            },
            emitTouchFrame = { frame ->
                touchDebugOverlay.recordFrame(frame)
                sched.applyTouchFrame(frame)
            },
            supportsKeyEmission = false,
            isForegroundGameActive = { foregroundMonitor.isGameActive() },
            onMenuCursorChanged = { visible, x, y -> cursorOverlay.update(visible, x, y) },
            feedbackEngine = feedbackEngine,
            minTapDwellMs = 0L,
            adaptiveHudPoints = true,
            onSystemBack = { performGlobalAction(GLOBAL_ACTION_BACK) },
        )
        activeProfile = updated
        lastA11yInputSummary = "已热更新坐标"
        publishStatus("已更新游戏内校准坐标")
        return true
    }

    fun stopAccessibilityMapping(reason: String = "") {
        mainHandler.removeCallbacks(tickRunnable)
        foregroundMonitor.stopPolling()
        foregroundMonitor.forceInactive("stopped")
        tickScheduled = false
        mappingActive = false
        mappingPaused = false
        targetForeground = false
        inputNormalizer.resetAll(reason.ifEmpty { "停止无障碍映射" }, SystemClock.uptimeMillis())
        inputNormalizer.setActiveDevice(null, SystemClock.uptimeMillis())
        deviceCapsById.clear()
        runtime?.exitMenuMode()
        cursorOverlay.hide()
        hintsOverlay.hide()
        touchDebugOverlay.hide()
        mvpCalibrationOverlay?.hideAll()
        runtime?.releaseAll()
        runtime = null
        scheduler?.releaseAll()
        bindingManager.clear()
        updateObservationSources()
        publishStatus(reason.ifEmpty { "无障碍映射已停止" })
    }

    fun setMappingPaused(paused: Boolean) {
        if (!mappingActive) return
        mappingPaused = paused
        if (paused) {
            releaseActiveTouches("已暂停映射并释放触点")
        }
        updateObservationSources()
        publishStatus(if (paused) "映射已暂停" else "映射已恢复")
    }

    private fun releaseActiveTouches(notice: String) {
        mainHandler.removeCallbacks(tickRunnable)
        tickScheduled = false
        inputNormalizer.resetAll(notice, SystemClock.uptimeMillis())
        runtime?.exitMenuMode()
        cursorOverlay.hide()
        hintsOverlay.hide()
        touchDebugOverlay.hide()
        if (mvpCalibrationOverlay?.isEditing != true) {
            mvpCalibrationOverlay?.hideAll()
        }
        runtime?.releaseAll()
        scheduler?.releaseAll()
        publishStatus(notice)
    }

    private fun onForegroundGameStateChanged(isTargetGame: Boolean, observedPkg: String?) {
        if (!mappingActive) return
        targetForeground = isTargetGame
        if (!isTargetGame) {
            releaseActiveTouches("已离开目标游戏（${observedPkg ?: "后台"}），所有触点已安全释放")
            DiagnosticsLogBuffer.record("A11yEngine", "前台切出至 ${observedPkg ?: "未知"}，已释放全部触点")
        } else {
            runtime?.updateContentRect(resolveCurrentGameRect())
            publishStatus("已识别到目标游戏前台运行")
        }
        updateObservationSources()
    }

    private fun visibleApplicationPackages(): List<String> {
        val winList = runCatching { windows }.getOrNull().orEmpty()
        return winList.mapNotNull { win ->
            if (win.type == AccessibilityWindowInfo.TYPE_APPLICATION) {
                runCatching { win.root?.packageName?.toString() }.getOrNull()
            } else null
        }
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent) {
        val type = event.eventType
        val eventPkg = event.packageName?.toString()
        if (type == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) {
            if (!eventPkg.isNullOrBlank()) lastObservedPackage = eventPkg
            BackgroundProbe.observeWindow(eventPkg)
        }
        if (mappingActive && (type == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED ||
                type == AccessibilityEvent.TYPE_WINDOWS_CHANGED)
        ) {
            val visibleApps = visibleApplicationPackages()
            val fastPkg = if (type == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) eventPkg else null
            val nowForeground = foregroundMonitor.onAccessibilityWindowChanged(fastPkg, visibleApps)
            if (nowForeground) {
                val rect = resolveCurrentGameRect()
                runtime?.updateContentRect(rect)
            }
        }
    }

    override fun onKeyEvent(event: KeyEvent): Boolean {
        val device = event.device ?: return false
        // Never intercept system-protected keys (volume, power, home, back, navigation, media)
        if (DeviceClassifier.isSystemProtectedKey(event.keyCode)) return false

        val caps = deviceCapsById[device.id] ?: registerUsableDevice(device) ?: return false

        // Preserve BackgroundProbe instrumentation
        if (BackgroundProbe.activeForTarget &&
            (event.action == KeyEvent.ACTION_DOWN || event.action == KeyEvent.ACTION_UP)
        ) {
            BackgroundProbe.recordKey(
                "id=${event.deviceId} ${KeyEvent.keyCodeToString(event.keyCode)} " +
                    "scan=${event.scanCode} action=${event.action} t=${event.eventTime}",
            )
        }

        val rt = runtime ?: return false
        if (!mappingActive || mappingPaused || !foregroundMonitor.isGameActive()) return false
        if (rt.contentRect.width < rt.contentRect.height) syncRuntimeRectIfChanged()
        if (bindingManager.allSlots().isEmpty()) {
            val desc = caps.descriptor.ifBlank { caps.deviceSignature }
            bindingManager.bind(desc, device.id, device.vendorId, device.productId, device.name)
            inputNormalizer.setActiveDevice(device.id, SystemClock.uptimeMillis())
        }
        if (!bindingManager.isDeviceAllowed(event.deviceId)) return false

        val cls = inputNormalizer.classificationFor(device.id) ?: return false
        val effectiveProfile = inputNormalizer.effectiveProfileFor(device.id) ?: deviceProfileStore.load(caps.deviceSignature)
        val controllerProfile = ControllerDeviceRegistry.resolve(device.vendorId, device.productId, device.name)
        val lookup = ButtonNormalizer.lookup(
            rawKeyCode = event.keyCode,
            rawScanCode = event.scanCode,
            classification = cls,
            controllerProfile = controllerProfile,
            deviceProfile = effectiveProfile,
        )
        val raw = KeyInputAdapter.fromAndroid(event, caps.deviceSignature)
        if (lookup !is ButtonLookupResult.Mapped) {
            // Unknown or ignored keys are NEVER swallowed — pass through and record diagnostics
            val outcome = inputNormalizer.process(raw)
            InputDiagnosticsRuntime.shared.recordKey(
                raw = raw,
                outcome = outcome,
                touchBackendReady = canPerformGesturesNow(),
                inDiagnosticReadOnly = false,
                mappingActive = mappingActive,
            )
            return false
        }

        val gamepadBtn = lookup.button.toGamepadButton() ?: return false
        val isMenuExclusive = rt.isMenuMode &&
            (gamepadBtn == GamepadButton.SOUTH || gamepadBtn == GamepadButton.EAST || gamepadBtn == GamepadButton.R3)
        if (!isMenuExclusive && !rt.isButtonMapped(gamepadBtn)) {
            return false
        }

        val outcome = inputNormalizer.process(raw)
        InputDiagnosticsRuntime.shared.recordKey(
            raw = raw,
            outcome = outcome,
            touchBackendReady = canPerformGesturesNow(),
            inDiagnosticReadOnly = false,
            mappingActive = mappingActive,
        )
        if (outcome.events.isNotEmpty()) {
            lastA11yInputSummary = "${gamepadBtn.name}${if (event.action == KeyEvent.ACTION_DOWN) "↓" else "↑"}"
            GameRuntimeInputBridge.dispatchAll(outcome.events, rt)
            val nowMs = SystemClock.uptimeMillis()
            if ((rt.needsTick || scheduler?.needsRecoveryDispatch == true) && !tickScheduled) {
                scheduleTick(if (rt.needsTick) rt.nextWorkDelayMs(nowMs, rt.config.tickIntervalMs) else 24L)
            }
            if (nowMs - lastTickPublishAtMs >= 100L) {
                lastTickPublishAtMs = nowMs
                publishStatus()
            }
        }
        // Key is taken over by mapping table (including repeatCount > 0 consumed without re-emit)
        return event.action == KeyEvent.ACTION_DOWN || event.action == KeyEvent.ACTION_UP
    }

    override fun onMotionEvent(event: MotionEvent) {
        val device = event.device ?: return
        val caps = deviceCapsById[device.id] ?: registerUsableDevice(device) ?: return
        val resolvedAxes = inputNormalizer.resolvedAxesFor(device.id) ?: return
        if (event.actionMasked != MotionEvent.ACTION_MOVE) return
        if (!event.isFromSource(InputDevice.SOURCE_JOYSTICK) && !resolvedAxes.hasAnyAxis()) return

        // Preserve BackgroundProbe instrumentation
        if (BackgroundProbe.activeForTarget) {
            BackgroundProbe.recordMotion(
                "id=${event.deviceId} X=${event.x} Y=${event.y} " +
                    "Z=${event.getAxisValue(MotionEvent.AXIS_Z)} RZ=${event.getAxisValue(MotionEvent.AXIS_RZ)} " +
                    "RX=${event.getAxisValue(MotionEvent.AXIS_RX)} RY=${event.getAxisValue(MotionEvent.AXIS_RY)} hist=${event.historySize}",
            )
        }

        val rt = runtime ?: return
        if (!mappingActive || mappingPaused || !foregroundMonitor.isGameActive()) return
        if (rt.contentRect.width < rt.contentRect.height) syncRuntimeRectIfChanged()
        if (bindingManager.allSlots().isEmpty()) {
            val desc = caps.descriptor.ifBlank { caps.deviceSignature }
            bindingManager.bind(desc, device.id, device.vendorId, device.productId, device.name)
            inputNormalizer.setActiveDevice(device.id, SystemClock.uptimeMillis())
        }
        // O(1) runtime ownership gate by deviceId — prevents unbound / same-model controller hijack!
        if (!bindingManager.isDeviceAllowed(event.deviceId)) return

        val trackedAxes = resolvedAxes.trackedAxes()
        if (trackedAxes.isEmpty()) return

        // Consume ALL chronological historical samples (0 until event.historySize) + current frame
        val raw = MotionInputAdapter.fromAndroid(event, caps.deviceSignature, trackedAxes)
        val outcome = inputNormalizer.process(raw)
        reportRate.record(SystemClock.uptimeMillis(), outcome.processedSamples)
        InputDiagnosticsRuntime.shared.recordMotion(
            raw = raw,
            outcome = outcome,
            touchBackendReady = canPerformGesturesNow(),
            inDiagnosticReadOnly = false,
            mappingActive = mappingActive,
        )
        if (outcome.events.isNotEmpty()) {
            GameRuntimeInputBridge.dispatchAll(outcome.events, rt)
            val nowMs = SystemClock.uptimeMillis()
            if (nowMs - lastMotionPublishAtMs >= 150L) {
                lastMotionPublishAtMs = nowMs
                lastA11yInputSummary = String.format(
                    java.util.Locale.ROOT,
                    "LS(%+.1f,%+.1f) RS(%+.1f,%+.1f)",
                    outcome.state.leftX,
                    outcome.state.leftY,
                    outcome.state.rightX,
                    outcome.state.rightY,
                )
                publishStatus()
            }
        }
        if ((rt.needsTick || scheduler?.needsRecoveryDispatch == true) && !tickScheduled) {
            val nowMs = SystemClock.uptimeMillis()
            scheduleTick(if (rt.needsTick) rt.nextWorkDelayMs(nowMs, rt.config.tickIntervalMs) else 24L)
        }
    }

    private fun scheduleTick(intervalMs: Long) {
        if (tickScheduled) return
        tickScheduled = true
        mainHandler.postDelayed(tickRunnable, intervalMs.coerceIn(4L, 32L))
    }

    private fun detectTargetWindowForeground(): Boolean {
        val pkg = targetPackage
        if (pkg.isBlank()) return false
        val winList = runCatching { windows }.getOrNull().orEmpty()
        for (win in winList) {
            if (win.type == AccessibilityWindowInfo.TYPE_APPLICATION) {
                val rootPkg = runCatching { win.root?.packageName?.toString() }.getOrNull()
                if (rootPkg == pkg) return true
            }
        }
        return lastObservedPackage == pkg
    }

    private fun syncRuntimeRectIfChanged() {
        val rt = runtime ?: return
        val next = resolveCurrentGameRect()
        if (next != rt.contentRect) {
            rt.updateContentRect(next)
            syncTouchDebugOverlay()
        }
    }

    private fun resolveCurrentGameRect(): ContentRect {
        val display = displayManager?.getDisplay(Display.DEFAULT_DISPLAY)
        val rotation = display?.rotation ?: 0
        val isLand = rotation == Surface.ROTATION_90 || rotation == Surface.ROTATION_270
        // 1) Prefer actual game AccessibilityWindowInfo screen bounds when orientation matches display
        val winList = runCatching { windows }.getOrNull().orEmpty()
        for (win in winList) {
            if (win.type == AccessibilityWindowInfo.TYPE_APPLICATION) {
                val rootPkg = runCatching { win.root?.packageName?.toString() }.getOrNull()
                if (rootPkg == targetPackage) {
                    val r = Rect()
                    win.getBoundsInScreen(r)
                    val orientationMatches = !isLand || r.width() >= r.height()
                    if (r.width() > 100 && r.height() > 100 && orientationMatches) {
                        return ContentRect(
                            left = r.left.toFloat().coerceAtLeast(0f),
                            top = r.top.toFloat().coerceAtLeast(0f),
                            width = r.width().toFloat(),
                            height = r.height().toFloat(),
                            rotation = rotation,
                        )
                    }
                }
            }
        }
        // 2) Full display WindowMetrics normalized to display rotation (matches edge-to-edge games & screenshot calibration)
        val wm = getSystemService(WindowManager::class.java)
        if (wm != null) {
            val b = wm.maximumWindowMetrics.bounds
            var w = b.width()
            var h = b.height()
            if (isLand && w < h) {
                val tmp = w; w = h; h = tmp
            }
            return ContentRect(0f, 0f, w.coerceAtLeast(1).toFloat(), h.coerceAtLeast(1).toFloat(), rotation)
        }
        return ContentRect(0f, 0f, 2400f, 1080f, rotation)
    }

    private fun resolveActiveControllerDevice(): InputDevice? {
        val mgr = inputManager ?: return null
        val boundId = bindingManager.primaryConnectedDeviceId()
        if (boundId != null) {
            mgr.getInputDevice(boundId)?.let { return it }
        }
        return mgr.inputDeviceIds.asSequence()
            .mapNotNull { mgr.getInputDevice(it) }
            .firstOrNull { ControllerMonitor.isUsableGamepad(it, deviceProfileStore) }
    }

    fun updateObservationSources() {
        val configuration = serviceInfo ?: return
        val keyFlag = AccessibilityServiceInfo.FLAG_REQUEST_FILTER_KEY_EVENTS
        val winFlag = AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS
        val needKeys = BackgroundProbe.result.value.active || (mappingActive && !mappingPaused && targetForeground)
        var flags = configuration.flags or winFlag
        flags = if (needKeys) flags or keyFlag else flags and keyFlag.inv()
        var changed = configuration.flags != flags
        configuration.flags = flags

        if (Build.VERSION.SDK_INT >= 34) {
            val needAxes = (BackgroundProbe.activeForTarget && BackgroundProbe.result.value.observeAxes) ||
                (mappingActive && !mappingPaused && targetForeground)
            val axes = if (needAxes) InputDevice.SOURCE_JOYSTICK else 0
            if (configuration.motionEventSources != axes) {
                configuration.motionEventSources = axes
                changed = true
            }
        }
        if (changed) serviceInfo = configuration
    }

    fun canPerformGesturesNow(): Boolean {
        val info = serviceInfo ?: return false
        return (info.capabilities and AccessibilityServiceInfo.CAPABILITY_CAN_PERFORM_GESTURES) != 0
    }

    private fun syncInGameHints() {
        val rt = runtime
        val activeDev = resolveActiveControllerDevice()
        val layout = activeDev?.let {
            ControllerDeviceRegistry.resolve(it.vendorId, it.productId, it.name).layout
        } ?: ButtonLayoutFamily.XBOX
        val fgActive = mappingActive && !mappingPaused && targetForeground
        hintsOverlay.update(
            InGameHintModelBuilder.build(
                enabled = rt?.config?.tuning?.showInGameHints == true && rt.config.tuning.mvpDirectMode != true,
                foregroundActive = fgActive,
                layout = layout,
                buildMode = rt?.buildMode == true,
                buildToolGroup = rt?.buildToolGroup ?: 0,
                menuMode = rt?.isMenuMode == true,
                pcSchemeEnabled = rt?.config?.tuning?.pcSchemeEnabled == true,
            ),
        )
        if (fgActive && (rt?.config?.tuning?.mvpDirectMode == true || rt?.config?.tuning?.showTouchDebugOverlay == true)) {
            val m = scheduler?.metrics() ?: GestureSchedulerMetrics()
            val modeTag = if (rt.config.tuning.mvpDirectMode) "MVP(无障碍)" else "无障碍"
            mvpCalibrationOverlay?.showPill("$modeTag · 接收${reportRate.current(SystemClock.uptimeMillis())}Hz · 触点:${rt.activeTouchCount} · 批:${m.completedBatches}/消:${m.cancelledBatches} · $lastA11yInputSummary")
        } else if (mvpCalibrationOverlay?.isEditing != true) {
            mvpCalibrationOverlay?.hideAll()
        }
    }

    private fun syncTouchDebugOverlay() {
        val rt = runtime
        if (rt == null || !mappingActive || mappingPaused || !targetForeground || !rt.config.tuning.showTouchDebugOverlay) {
            touchDebugOverlay.hide()
            return
        }
        val rect = rt.contentRect
        val guides = listOf(
            "RT工具" to "use_tool",
            "A交互" to "interact",
            "X背包" to "bag",
            "LB冲刺" to "sprint",
            "LT工具环" to "tool_wheel",
            "Y建设" to "planet_build",
        ).mapNotNull { (lbl, actionId) ->
            val out = PetitPlanetGameRuleSet.resolveOutput(
                actionId = actionId,
                customBindings = rt.config.bindings,
                fullTouch = rt.config.tuning.pcFullTouch,
                hybridTouch = rt.config.tuning.pcHybridTouch,
            )
            if (out is ResolvedActionOutput.Touch) {
                val pt = ScreenCoordMapper.resolveAdaptiveHudPoint(out.target.u, out.target.v, rect)
                lbl to Point(pt.x, pt.y)
            } else null
        }
        touchDebugOverlay.configure(
            show = true,
            rect = rect,
            leftCenterU = rt.config.leftCenterU,
            leftCenterV = rt.config.leftCenterV,
            leftRadiusFraction = rt.config.leftRadiusFraction,
            guidePoints = guides,
        )
    }

    private fun publishStatus(notice: String = _engineStatus.value.lastNotice) {
        syncInGameHints()
        syncTouchDebugOverlay()
        val devName = resolveActiveControllerDevice()?.name.orEmpty()
        _engineStatus.value = AccessibilityEngineStatus(
            serviceConnected = true,
            mappingActive = mappingActive,
            paused = mappingPaused,
            targetPackage = targetPackage,
            targetForeground = targetForeground,
            menuCursorActive = runtime?.menuCursorActive == true,
            activeControllerName = devName,
            canPerformGestures = canPerformGesturesNow(),
            joystickSourceSupported = Build.VERSION.SDK_INT >= 34,
            metrics = scheduler?.metrics() ?: GestureSchedulerMetrics(),
            lastNotice = notice,
        )
    }

    override fun submit(gesture: GestureDescription, result: (Boolean) -> Unit): Boolean =
        dispatchGesture(
            gesture,
            object : GestureResultCallback() {
                override fun onCompleted(gestureDescription: GestureDescription) = result(true)
                override fun onCancelled(gestureDescription: GestureDescription) = result(false)
            },
            null,
        )

    override fun onInterrupt() {
        Log.i("PetitPlanet", "Accessibility interrupted")
        stopAccessibilityMapping("无障碍服务被系统中断")
        TouchEngineRuntime.get(this).stopActiveEngine("无障碍服务被中断")
        BackgroundProbe.stop("无障碍服务中断")
    }

    override fun onDestroy() {
        stopAccessibilityMapping("无障碍服务已关闭")
        cursorOverlay.destroy()
        hintsOverlay.destroy()
        touchDebugOverlay.destroy()
        mvpCalibrationOverlay?.destroy()
        mvpCalibrationOverlay = null
        TouchEngineRuntime.get(this).stopActiveEngine("无障碍服务已关闭")
        runCatching { unregisterReceiver(screenOffReceiver) }
        runCatching { inputManager?.unregisterInputDeviceListener(deviceListener) }
        runCatching { displayManager?.unregisterDisplayListener(displayListener) }
        current.value = null
        _engineStatus.value = AccessibilityEngineStatus(serviceConnected = false, lastNotice = "无障碍服务已断开")
        BackgroundProbe.stop("无障碍服务断开")
        Log.i("PetitPlanet", "Accessibility disconnected")
        super.onDestroy()
    }

    companion object {
        val current = mutableStateOf<PadProbeService?>(null)
        private val _engineStatus = MutableStateFlow(AccessibilityEngineStatus())
        val engineStatus: StateFlow<AccessibilityEngineStatus> = _engineStatus.asStateFlow()

        internal fun filterAndDispatchKeyEvent(
            deviceId: Int,
            keyCode: Int,
            action: Int,
            repeatCount: Int,
            swapNintendo: Boolean,
            nowMs: Long,
            bindingManager: ControllerBindingManager,
            runtime: GameMappingRuntime,
            isForegroundActive: Boolean,
            isPaused: Boolean,
        ): Boolean {
            // 1) Verify device ownership AND whether the key is taken over by the mapping table first.
            //    Unmapped keys or unbound devices ALWAYS return false (never swallow system key repeats!).
            if (isPaused || !isForegroundActive) return false
            if (!bindingManager.isDeviceAllowed(deviceId)) return false
            val btn = mapAndroidKeyCode(keyCode, swapNintendo) ?: return false
            val isMenuExclusive = runtime.isMenuMode &&
                (btn == GamepadButton.SOUTH || btn == GamepadButton.EAST || btn == GamepadButton.R3)
            if (!isMenuExclusive && !runtime.isButtonMapped(btn)) return false

            // 2) Menu-mode exclusive key interception
            if (runtime.isMenuMode) {
                if (action == KeyEvent.ACTION_DOWN && repeatCount > 0) return true
                val down = when (action) {
                    KeyEvent.ACTION_DOWN -> true
                    KeyEvent.ACTION_UP -> false
                    else -> return false
                }
                runtime.onEvent(EvdevNormalizedEvent.ButtonChange(btn, down, nowMs))
                return true
            }

            // 3) Confirmed taken over by mapping table -> filter Android key auto-repeat on ACTION_DOWN
            if (action == KeyEvent.ACTION_DOWN && repeatCount > 0) return true
            val down = when (action) {
                KeyEvent.ACTION_DOWN -> true
                KeyEvent.ACTION_UP -> false
                else -> return false
            }
            runtime.onEvent(EvdevNormalizedEvent.ButtonChange(btn, down, nowMs))
            return true
        }

        internal fun mapAndroidKeyCode(keyCode: Int, swapNintendo: Boolean): GamepadButton? = when (keyCode) {
            KeyEvent.KEYCODE_BUTTON_A -> if (swapNintendo) GamepadButton.EAST else GamepadButton.SOUTH
            KeyEvent.KEYCODE_BUTTON_B -> if (swapNintendo) GamepadButton.SOUTH else GamepadButton.EAST
            KeyEvent.KEYCODE_BUTTON_X -> if (swapNintendo) GamepadButton.NORTH else GamepadButton.WEST
            KeyEvent.KEYCODE_BUTTON_Y -> if (swapNintendo) GamepadButton.WEST else GamepadButton.NORTH
            KeyEvent.KEYCODE_BUTTON_L1 -> GamepadButton.LB
            KeyEvent.KEYCODE_BUTTON_R1 -> GamepadButton.RB
            KeyEvent.KEYCODE_BUTTON_L2 -> GamepadButton.LT
            KeyEvent.KEYCODE_BUTTON_R2 -> GamepadButton.RT
            KeyEvent.KEYCODE_BUTTON_THUMBL -> GamepadButton.L3
            KeyEvent.KEYCODE_BUTTON_THUMBR -> GamepadButton.R3
            KeyEvent.KEYCODE_BUTTON_START -> GamepadButton.START
            KeyEvent.KEYCODE_BUTTON_SELECT -> GamepadButton.SELECT
            KeyEvent.KEYCODE_BUTTON_MODE -> GamepadButton.GUIDE
            KeyEvent.KEYCODE_DPAD_UP -> GamepadButton.DPAD_UP
            KeyEvent.KEYCODE_DPAD_DOWN -> GamepadButton.DPAD_DOWN
            KeyEvent.KEYCODE_DPAD_LEFT -> GamepadButton.DPAD_LEFT
            KeyEvent.KEYCODE_DPAD_RIGHT -> GamepadButton.DPAD_RIGHT
            else -> null
        }
    }
}
