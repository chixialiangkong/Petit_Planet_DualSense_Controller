package io.petitpad.poc.overlay

import android.app.*
import android.content.*
import android.content.res.Configuration
import android.hardware.display.DisplayManager
import android.hardware.input.InputManager
import android.os.*
import android.provider.Settings
import android.util.Log
import android.view.Display
import android.view.WindowInsets
import android.view.WindowManager
import android.widget.Toast
import io.petitpad.poc.R
import io.petitpad.poc.activation.ActivationBackendMode
import io.petitpad.poc.activation.ActivationRuntime
import io.petitpad.poc.activation.CapabilityState
import io.petitpad.poc.backend.GamepadTargetSpec
import io.petitpad.poc.backend.ShizukuProbe
import io.petitpad.poc.controller.ControllerBindingManager
import io.petitpad.poc.controller.ControllerDeviceRegistry
import io.petitpad.poc.controller.ControllerMonitor
import io.petitpad.poc.controller.ControllerTransport
import io.petitpad.poc.input.Point
import io.petitpad.poc.input.ReleaseStatus
import io.petitpad.poc.input.bridge.GameRuntimeInputBridge
import io.petitpad.poc.input.capture.DeviceCapabilityBuilder
import io.petitpad.poc.input.profile.DeviceAutoProfileMatcher
import io.petitpad.poc.input.profile.DeviceProfileRepository
import io.petitpad.poc.local.LocalAdb
import io.petitpad.poc.local.LocalSession
import io.petitpad.poc.local.discoverPort
import io.petitpad.poc.mapping.GameRuntimeConfig
import io.petitpad.poc.presentation.DiagnosticsLogBuffer
import io.petitpad.poc.privilege.IInputSession
import io.petitpad.poc.privilege.ShizukuManager
import io.petitpad.poc.profile.*
import kotlinx.coroutines.*
import kotlinx.coroutines.channels.Channel

internal enum class SessionStopReason {
    USER_STOPPED,
    GAME_BACKGROUNDED,
    CONTROLLER_DISCONNECTED,
    CONTROLLER_CHANGED,
    WINDOW_CHANGED,
    TRANSPORT_DISCONNECTED,
    PERMISSION_REVOKED,
    INPUT_REJECTED,
    INTERNAL_ERROR,
}

class OverlayService : Service() {
    private val probe by lazy { ShizukuProbe(this) }
    private val manager by lazy { ShizukuManager(this, probe) }
    private val owner = Binder()
    private var target = GameProfile.TEST_PACKAGE
    private var gamepadId = -1
    private var gamepadVendor = 0
    private var gamepadProduct = 0
    private var gamepadBusHex: String? = null
    private var gamepadName = ""
    private var backendMode = ActivationBackendMode.BUILT_IN_ADB
    private val gamepad get() = gamepadId >= 0
    private var local: LocalSession? = null
    private val input by lazy { getSystemService(InputManager::class.java) }
    private val deviceProfileStore by lazy { DeviceProfileRepository.get(this) }
    private val cursorOverlay by lazy { CursorOverlayManager(this, useAccessibilityOverlay = false) }
    private val hintsOverlay by lazy { InGameHintsOverlayManager(this, useAccessibilityOverlay = false) }
    private val touchDebugOverlay by lazy { TouchDebugOverlayManager(this, useAccessibilityOverlay = false) }
    private var mvpCalibrationOverlay: MvpLiveCalibrationOverlayManager? = null
    @Volatile private var calibrationEditing = false
    private var activeGameProfile: GameProfile = GameProfile.planet()
    private var activeServiceRef: IInputSession? = null
    private var activeRuntimeConfig: GameRuntimeConfig? = null
    private var activeDeviceProfile: io.petitpad.poc.input.profile.DeviceProfile? = null
    private val bindingManager = ControllerBindingManager(maxSlots = 1)
    private var calibratedRect: ContentRect? = null
    private var descriptor: String? = null
    @Volatile private var controllerDisconnected = false
    @Volatile private var controllerReconnectedId = -1

    private fun checkDeviceConnected(): Boolean {
        if (!bindingManager.isDeviceAllowed(gamepadId)) return false
        val device = input.getInputDevice(gamepadId) ?: return false
        if (gamepadVendor > 0 && device.vendorId != gamepadVendor) return false
        if (gamepadProduct > 0 && device.productId != gamepadProduct) return false
        if (!descriptor.isNullOrEmpty() && device.descriptor != descriptor) return false
        return ControllerMonitor.isUsableGamepad(device, deviceProfileStore)
    }

    private val devices = object : InputManager.InputDeviceListener {
        override fun onInputDeviceAdded(id: Int) {
            if (!gamepad || !controllerDisconnected) return
            val dev = input.getInputDevice(id) ?: return
            if (!ControllerMonitor.isUsableGamepad(dev, deviceProfileStore)) return
            val devDesc = dev.descriptor.orEmpty().ifBlank { "id_$id" }
            // Only accept reconnect from the EXACT bound descriptor — blocks same-model controller hijack!
            val restored = bindingManager.onDeviceAdded(devDesc, id, dev.vendorId, dev.productId, dev.name)
            if (restored != null) {
                controllerReconnectedId = id
            }
        }

        override fun onInputDeviceRemoved(id: Int) {
            if (bindingManager.onDeviceRemoved(id) != null) {
                controllerDisconnected = true
            }
        }

        override fun onInputDeviceChanged(id: Int) {
            if (id == gamepadId && !checkDeviceConnected()) {
                bindingManager.onDeviceRemoved(id)
                controllerDisconnected = true
            }
        }
    }

    private fun computeContentRect(): ContentRect {
        val wm = getSystemService(WindowManager::class.java)
        val display = getSystemService(DisplayManager::class.java)?.getDisplay(Display.DEFAULT_DISPLAY)
        val rotation = display?.rotation ?: 0
        val isLandscapeRotation = rotation == android.view.Surface.ROTATION_90 ||
            rotation == android.view.Surface.ROTATION_270
        if (wm != null) {
            val bounds = wm.maximumWindowMetrics.bounds
            var w = bounds.width()
            var h = bounds.height()
            // On some OEM ROMs (e.g. Flyme/MIUI), Service WindowMetrics can still report portrait bounds while display rotation is landscape.
            if (isLandscapeRotation && w < h) {
                val tmp = w
                w = h
                h = tmp
            }
            // Modern full-screen games (including Petit Planet) render edge-to-edge into cutout areas,
            // and user screenshot calibrations in PadEditor are relative to the full display bounds (0, 0, w, h).
            return ContentRect(0f, 0f, w.coerceAtLeast(1).toFloat(), h.coerceAtLeast(1).toFloat(), rotation)
        }
        @Suppress("DEPRECATION")
        val pt = android.graphics.Point().also { display?.getRealSize(it) }
        val w = if (isLandscapeRotation && pt.x < pt.y) pt.y else pt.x
        val h = if (isLandscapeRotation && pt.x < pt.y) pt.x else pt.y
        return ContentRect(0f, 0f, w.coerceAtLeast(1).toFloat(), h.coerceAtLeast(1).toFloat(), rotation)
    }

    private fun reportRelease(result: Int) {
        Log.i("PadInput", "release status=$result")
        if (result != 0) Handler(mainLooper).post {
            Toast.makeText(applicationContext, ReleaseStatus.message(result), Toast.LENGTH_LONG).show()
        }
    }

    private var launch: ResultReceiver? = null
    private var quick = false
    private var shown = false
    private var live = false
    private var touchMode = false
    private val keyboardDelegate = lazy {
        val profiles = ProfileRepository(this)
        KeyboardOverlay(
            this, ::submit, ::stopSelf, touchMode, live,
            if (quick) profiles.read(target) else profiles.read(), ::vector,
        )
    }
    private val keyboard by keyboardDelegate
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private data class Press(val code: Int, val down: Boolean, val repeat: Boolean, val x: Float = 0f, val y: Float = 0f)
    private val queue = Channel<Press>(128)
    private val sleep = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) = stopWithReason(SessionStopReason.USER_STOPPED, null)
    }

    override fun onCreate() {
        super.onCreate()
        val notifications = getSystemService(NotificationManager::class.java)
        notifications.createNotificationChannel(NotificationChannel("pad", "屏幕按键", NotificationManager.IMPORTANCE_LOW))
        val stop = PendingIntent.getService(
            this, 0, Intent(this, javaClass).setAction("stop"),
            PendingIntent.FLAG_IMMUTABLE,
        )
        startForeground(
            8,
            Notification.Builder(this, "pad")
                .setContentTitle("PetitPad · 输入映射")
                .setSmallIcon(R.drawable.ic_petitpad)
                .setContentText("点按结束并释放所有输入")
                .setContentIntent(stop)
                .setOngoing(true)
                .build(),
        )
        registerReceiver(sleep, IntentFilter(Intent.ACTION_SCREEN_OFF), RECEIVER_NOT_EXPORTED)
        probe.start()
        manager.stopped = {
            stopWithReason(SessionStopReason.TRANSPORT_DISCONNECTED, manager.detail.value)
        }
        manager.released = ::reportRelease
        manager.connected = { service -> onSessionConnected(service) }
    }

    private fun onSessionConnected(service: IInputSession) {
        val activation = ActivationRuntime.get(this)
        activation.updateRuntimeCapabilities(
            serviceConnected = CapabilityState.VERIFIED,
            keyOutput = CapabilityState.VERIFIED,
        )
        val uid = packageManager.getApplicationInfo(target, 0).uid
        val area = if (touchMode) keyboard.area() else floatArrayOf()
        scope.launch {
            val started = SystemClock.elapsedRealtime()
            val profile = runCatching { ProfileRepository(this@OverlayService).read(target) }
                .getOrElse { GameProfile.planet() }
            activeGameProfile = profile
            activeServiceRef = service
            val runtimeConfig = if (gamepad) {
                val baseCfg = GameRuntimeConfig.fromProfile(
                    profile = profile,
                    targetSpec = GamepadTargetSpec(
                        vendorId = gamepadVendor,
                        productId = gamepadProduct,
                        preferredBusHex = gamepadBusHex,
                        deviceName = gamepadName,
                    ),
                )
                val deviceProfile = input.getInputDevice(gamepadId)?.let { dev ->
                    val caps = DeviceCapabilityBuilder.fromInputDevice(dev)
                    DeviceAutoProfileMatcher.resolveEffectiveProfile(caps, deviceProfileStore).first
                }
                activeDeviceProfile = deviceProfile
                GameRuntimeInputBridge.applyDeviceCalibration(
                    baseConfig = baseCfg,
                    deviceProfile = deviceProfile,
                    normalizerAppliesAxisInvert = false,
                )
            } else null
            activeRuntimeConfig = runtimeConfig

            val mixed = try {
                withContext(Dispatchers.IO) {
                    service.open(owner, uid, target, area)
                    if (!gamepad) return@withContext false
                    val cfg = checkNotNull(runtimeConfig)
                    service.configureGamepad(cfg.toJson())
                    waitForGamepadReady(service)
                    check(checkDeviceConnected()) { "所选蓝牙手柄已断开，请重连后重试" }
                    cfg.usesTouchOutput
                }
            } catch (e: Exception) {
                if (isActive) {
                    val reason = if (e is UnsupportedOperationException) SessionStopReason.PERMISSION_REVOKED
                    else if (gamepad && !checkDeviceConnected()) SessionStopReason.CONTROLLER_DISCONNECTED
                    else SessionStopReason.TRANSPORT_DISCONNECTED
                    stopWithReason(reason, e.message ?: "无法打开输入服务，请检查授权和连接")
                }
                return@launch
            }

            Log.i("PadInput", "ready after ${SystemClock.elapsedRealtime() - started}ms gamepad=$gamepad")
            launch?.send(Activity.RESULT_OK, null)
            launch = null

            val test = target == GameProfile.TEST_PACKAGE && local == null
            suspend fun foreground() = (test && !gamepad) || withContext(Dispatchers.IO) {
                runCatching { service.foreground() }.getOrDefault(false)
            }

            val until = SystemClock.elapsedRealtime() + 8000
            while (!foreground()) {
                if (SystemClock.elapsedRealtime() > until) {
                    stopWithReason(SessionStopReason.GAME_BACKGROUNDED, "无法确认目标游戏在前台，输入已停止")
                    return@launch
                }
                delay(150)
            }

            try {
                if (gamepad) {
                    val cfg0 = checkNotNull(runtimeConfig)
                    startConfiguredSession(service, mixed, until)
                    activation.updateRuntimeCapabilities(
                        serviceConnected = CapabilityState.VERIFIED,
                        keyOutput = CapabilityState.VERIFIED,
                        touchOutput = if (mixed) CapabilityState.VERIFIED else CapabilityState.PENDING,
                        targetWindow = CapabilityState.VERIFIED,
                        mappingRunning = true,
                    )
                    Log.i("PadInput", "active after ${SystemClock.elapsedRealtime() - started}ms mixed=$mixed")

                    mvpCalibrationOverlay?.destroy()
                    mvpCalibrationOverlay = MvpLiveCalibrationOverlayManager(
                        context = this@OverlayService,
                        useAccessibilityOverlay = false,
                        rectProvider = { calibratedRect ?: computeContentRect() },
                        profileProvider = { activeGameProfile },
                        onEditModeChanged = { editing ->
                            calibrationEditing = true
                            try {
                                withContext(Dispatchers.IO) { service.setGamepadPaused(editing) }
                            } finally {
                                if (!editing) calibrationEditing = false
                            }
                        },
                        applyLive = { updatedProfile ->
                            val merged = GameRuntimeInputBridge.applyDeviceCalibration(
                                baseConfig = GameRuntimeConfig.fromProfile(updatedProfile, cfg0.targetSpec),
                                deviceProfile = activeDeviceProfile,
                                normalizerAppliesAxisInvert = false,
                            )
                            val applied = withContext(Dispatchers.IO) { service.updateGamepadConfig(merged.toJson()) }
                            if (applied) {
                                activeGameProfile = updatedProfile
                                activeRuntimeConfig = merged
                            }
                            applied
                        },
                    )

                    var cursorVisible = false
                    var bgMissCount = 0
                    val padLayout = ControllerDeviceRegistry.resolve(gamepadVendor, gamepadProduct, gamepadName).layout
                    fun syncAdbHints(fg: Boolean, menu: Boolean) {
                        val cfg = activeRuntimeConfig ?: cfg0
                        hintsOverlay.update(
                            InGameHintModelBuilder.build(
                                enabled = cfg.tuning.showInGameHints && !cfg.tuning.mvpDirectMode,
                                foregroundActive = fg && !calibrationEditing,
                                layout = padLayout,
                                buildMode = false,
                                buildToolGroup = 0,
                                menuMode = menu,
                                pcSchemeEnabled = cfg.tuning.pcSchemeEnabled,
                            ),
                        )
                        val debugRect = calibratedRect ?: computeContentRect()
                        if (fg && !calibrationEditing && cfg.tuning.showTouchDebugOverlay) {
                            val guides = listOf(
                                "RT工具" to "use_tool",
                                "A交互" to "interact",
                                "X背包" to "bag",
                                "LB冲刺" to "sprint",
                                "Y建设" to "planet_build",
                            ).mapNotNull { (lbl, actionId) ->
                                val out = PetitPlanetGameRuleSet.resolveOutput(
                                    actionId = actionId,
                                    customBindings = cfg.bindings,
                                    fullTouch = cfg.tuning.mvpDirectMode || cfg.tuning.pcFullTouch,
                                    hybridTouch = cfg.tuning.mvpDirectMode || cfg.tuning.pcHybridTouch,
                                )
                                if (out is ResolvedActionOutput.Touch) {
                                    val pt = ScreenCoordMapper.resolveAdaptiveHudPoint(out.target.u, out.target.v, debugRect)
                                    lbl to Point(pt.x, pt.y)
                                } else null
                            }
                            touchDebugOverlay.configure(
                                show = true,
                                rect = debugRect,
                                leftCenterU = cfg.leftCenterU,
                                leftCenterV = cfg.leftCenterV,
                                leftRadiusFraction = cfg.leftRadiusFraction,
                                guidePoints = guides,
                            )
                        } else {
                            touchDebugOverlay.hide()
                        }
                    }
                    syncAdbHints(fg = true, menu = false)
                    while (isActive) {
                        delay(if (cursorVisible) 32 else 180)
                        val cfg = activeRuntimeConfig ?: cfg0
                        // Handle Bluetooth controller disconnect gracefully WITHOUT invalidating ADB/Shizuku (Issue #5)!
                        if (controllerDisconnected || !checkDeviceConnected()) {
                            cursorVisible = false
                            cursorOverlay.hide()
                            hintsOverlay.hide()
                            touchDebugOverlay.hide()
                            mvpCalibrationOverlay?.hideAll()
                            handleControllerReconnectLoop(service, uid, area, cfg, mixed)
                            if (!isActive) return@launch
                            bgMissCount = 0
                            syncAdbHints(fg = true, menu = false)
                            continue
                        }
                        // Dynamically hot-update ContentRect on rotation/resize instead of killing the session!
                        val currentRect = computeContentRect()
                        if (calibratedRect != currentRect && currentRect.width > 100f && currentRect.height > 100f) {
                            calibratedRect = currentRect
                            withContext(Dispatchers.IO) {
                                runCatching {
                                    service.updateGamepadRect(
                                        currentRect.left,
                                        currentRect.top,
                                        currentRect.width,
                                        currentRect.height,
                                        currentRect.rotation,
                                    )
                                }
                            }
                            syncAdbHints(fg = true, menu = cursorVisible)
                        }
                        if (cfg.tuning.mvpDirectMode || cfg.tuning.showTouchDebugOverlay) {
                            val telemetry = withContext(Dispatchers.IO) {
                                runCatching { service.runtimeTelemetry() }.getOrDefault("")
                            }
                            if (telemetry.isNotBlank() && !calibrationEditing) {
                                mvpCalibrationOverlay?.showPill(telemetry)
                            }
                        }
                        val cursorState = withContext(Dispatchers.IO) {
                            runCatching { service.menuCursorState() }.getOrNull()
                        }
                        if (cursorState != null && cursorState.size >= 3) {
                            val show = cursorState[0] >= 0.5f
                            cursorVisible = show
                            cursorOverlay.update(show, cursorState[1], cursorState[2])
                            syncAdbHints(fg = true, menu = show)
                        }
                        if (calibrationEditing) {
                            bgMissCount = 0
                            continue
                        }
                        if (!foreground()) {
                            val error = withContext(Dispatchers.IO) { runCatching { service.gamepadError() }.getOrDefault("") }
                            if (error.isNotEmpty()) {
                                cursorVisible = false
                                cursorOverlay.hide()
                                hintsOverlay.hide()
                                touchDebugOverlay.hide()
                                mvpCalibrationOverlay?.hideAll()
                                val r = if ("手柄" in error) SessionStopReason.CONTROLLER_DISCONNECTED
                                else SessionStopReason.INPUT_REJECTED
                                stopWithReason(r, error)
                                return@launch
                            }
                            // Tolerate brief transient focus blips (~2.2s grace) before ending background session
                            bgMissCount++
                            if (bgMissCount >= 12) {
                                cursorVisible = false
                                cursorOverlay.hide()
                                hintsOverlay.hide()
                                touchDebugOverlay.hide()
                                mvpCalibrationOverlay?.hideAll()
                                break
                            }
                        } else {
                            bgMissCount = 0
                        }
                    }
                } else {
                    keyboard.show()
                    shown = true
                    activation.updateRuntimeCapabilities(
                        targetWindow = CapabilityState.VERIFIED,
                        touchOutput = if (touchMode) CapabilityState.VERIFIED else CapabilityState.PENDING,
                        mappingRunning = true,
                    )
                    while (isActive && Settings.canDrawOverlays(this@OverlayService) && foreground()) delay(250)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (error: Exception) {
                stopWithReason(SessionStopReason.INTERNAL_ERROR, error.message ?: "无法开启输入映射")
                return@launch
            }
            stopWithReason(SessionStopReason.GAME_BACKGROUNDED, null)
        }

        scope.launch(Dispatchers.IO) {
            for (press in queue) {
                if (!isActive) break
                val ok = (!live || target != GameProfile.TEST_PACKAGE || TargetLifetime.focused) && runCatching {
                    if (press.code == 0) service.vector(press.x, press.y, press.down)
                    else service.key(press.code, press.down, press.repeat)
                }.getOrDefault(false)
                if (!ok) {
                    withContext(Dispatchers.Main) {
                        stopWithReason(SessionStopReason.INPUT_REJECTED, "事件未送达，已停止输入")
                    }
                    break
                }
            }
        }
    }

    private suspend fun waitForGamepadReady(service: IInputSession) {
        val deadline = SystemClock.elapsedRealtime() + 5500
        while (!service.gamepadReady()) {
            val reason = service.gamepadError()
            check(reason.isEmpty()) { reason }
            check(SystemClock.elapsedRealtime() < deadline) { "等待手柄就绪超时，请重新连接蓝牙手柄" }
            delay(40)
        }
    }

    private suspend fun startConfiguredSession(service: IInputSession, mixed: Boolean, deadlineMs: Long) {
        while (true) {
            check(checkDeviceConnected()) { "手柄已断开，请重连后重试" }
            val rect = computeContentRect()
            val landscapeOk = !mixed || rect.width > rect.height
            if (landscapeOk && withContext(Dispatchers.IO) {
                    service.startConfiguredGamepad(rect.left, rect.top, rect.width, rect.height, rect.rotation)
                }
            ) {
                calibratedRect = if (mixed) rect else null
                break
            }
            val fg = withContext(Dispatchers.IO) { runCatching { service.foreground() }.getOrDefault(false) }
            check(SystemClock.elapsedRealtime() < deadlineMs && fg) {
                "无法确认游戏横屏全屏窗口，请关闭分屏或改用纯键盘模式"
            }
            delay(120)
        }
    }

    /**
     * When Bluetooth controller drops mid-game:
     * 1. Immediately release ALL held keys/sticks/touches (zero stuck inputs).
     * 2. Keep valid ADB/Shizuku permission service status untouched (Issue #5).
     * 3. Wait up to 20s while the game remains foreground for the controller to reconnect
     *    (supporting new Android deviceId after Bluetooth reconnect!).
     */
    private suspend fun handleControllerReconnectLoop(
        service: IInputSession,
        uid: Int,
        area: FloatArray,
        cfg: GameRuntimeConfig,
        mixed: Boolean,
    ) {
        controllerDisconnected = true
        val activation = ActivationRuntime.get(this)
        activation.updateRuntimeCapabilities(mappingRunning = false)
        DiagnosticsLogBuffer.record("Controller", "蓝牙手柄断开，已立即释放输入并等待重连")
        withContext(Dispatchers.IO) {
            val status = runCatching { service.releaseAll() }.getOrDefault(ReleaseStatus.LINK_LOST)
            reportRelease(status)
        }
        Toast.makeText(this, "手柄已断开，已释放全部按键；20秒内重连手柄将自动恢复", Toast.LENGTH_SHORT).show()
        controllerReconnectedId = -1

        val waitUntil = SystemClock.elapsedRealtime() + 20_000L
        while (currentCoroutineContext().isActive && SystemClock.elapsedRealtime() < waitUntil) {
            val fg = withContext(Dispatchers.IO) { runCatching { service.foreground() }.getOrDefault(false) }
            if (!fg) {
                stopWithReason(SessionStopReason.GAME_BACKGROUNDED, "游戏已切后台，手柄映射已结束")
                return
            }
            val newId = controllerReconnectedId
            if (newId >= 0) {
                val dev = input.getInputDevice(newId)
                if (dev != null && ControllerMonitor.isUsableGamepad(dev, deviceProfileStore)) {
                    gamepadId = newId
                    descriptor = dev.descriptor
                    gamepadName = dev.name
                    controllerDisconnected = false
                    controllerReconnectedId = -1
                    val updatedCfg = cfg.copy(
                        targetSpec = cfg.targetSpec.copy(
                            vendorId = dev.vendorId,
                            productId = dev.productId,
                            deviceName = dev.name,
                        ),
                    )
                    val resumed = runCatching {
                        withContext(Dispatchers.IO) {
                            service.open(owner, uid, target, area)
                            service.configureGamepad(updatedCfg.toJson())
                            waitForGamepadReady(service)
                        }
                        startConfiguredSession(service, mixed, SystemClock.elapsedRealtime() + 4000L)
                        true
                    }.getOrDefault(false)
                    if (resumed) {
                        activation.updateRuntimeCapabilities(mappingRunning = true)
                        DiagnosticsLogBuffer.record("Controller", "手柄重连成功，已安全恢复映射 (newId=$newId)")
                        Toast.makeText(this, "手柄已重新连接，映射已恢复", Toast.LENGTH_SHORT).show()
                        return
                    }
                }
            }
            delay(250)
        }
        stopWithReason(SessionStopReason.CONTROLLER_DISCONNECTED, "手柄已断开连接，已安全停止映射（权限服务仍保持有效）")
    }

    private fun vector(x: Float, y: Float, active: Boolean) {
        if (queue.trySend(Press(0, active, false, x, y)).isFailure) {
            stopWithReason(SessionStopReason.INTERNAL_ERROR, "输入队列繁忙")
        }
    }

    private fun submit(code: Int, down: Boolean, repeat: Boolean) {
        if (queue.trySend(Press(code, down, repeat)).isFailure) {
            stopWithReason(SessionStopReason.INTERNAL_ERROR, "输入队列繁忙")
        }
    }

    private fun stopWithReason(reason: SessionStopReason, message: String?) {
        val activation = ActivationRuntime.get(this)
        activation.updateRuntimeCapabilities(mappingRunning = false)
        if (!message.isNullOrBlank()) {
            Log.w("PadInput", "[$reason] $message")
            DiagnosticsLogBuffer.record("OverlayService", "[$reason] $message")
        }
        // Strictly separate controller disconnect from permission/transport failures (Issue #5)!
        when (reason) {
            SessionStopReason.PERMISSION_REVOKED -> activation.onPermissionRevoked(message ?: "输入权限已失效")
            SessionStopReason.TRANSPORT_DISCONNECTED -> activation.onServiceDisconnected(message ?: "权限服务连接已断开")
            SessionStopReason.CONTROLLER_DISCONNECTED,
            SessionStopReason.CONTROLLER_CHANGED,
            SessionStopReason.GAME_BACKGROUNDED,
            SessionStopReason.WINDOW_CHANGED,
            SessionStopReason.USER_STOPPED,
            SessionStopReason.INPUT_REJECTED,
            SessionStopReason.INTERNAL_ERROR -> Unit
        }
        if (!message.isNullOrBlank()) {
            Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
        }
        stopSelf()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == "stop") {
            stopWithReason(SessionStopReason.USER_STOPPED, null)
        } else if (startId == 1) {
            launch = intent?.getParcelableExtra("launch", ResultReceiver::class.java)
            target = intent?.getStringExtra("package") ?: GameProfile.TEST_PACKAGE
            gamepadId = intent?.getIntExtra("gamepadId", -1) ?: -1
            gamepadVendor = intent?.getIntExtra("gamepadVendor", 0) ?: 0
            gamepadProduct = intent?.getIntExtra("gamepadProduct", 0) ?: 0
            gamepadBusHex = intent?.getStringExtra("gamepadBus")?.takeIf { it.isNotBlank() }
            gamepadName = intent?.getStringExtra("gamepadName").orEmpty()
            controllerDisconnected = false
            controllerReconnectedId = -1

            if (gamepad) {
                val dev = input.getInputDevice(gamepadId)
                descriptor = dev?.descriptor
                if (gamepadVendor == 0 && dev != null) gamepadVendor = dev.vendorId
                if (gamepadProduct == 0 && dev != null) gamepadProduct = dev.productId
                if (gamepadName.isEmpty() && dev != null) gamepadName = dev.name
                bindingManager.clear()
                val bindDesc = descriptor.orEmpty().ifBlank { "id_$gamepadId" }
                bindingManager.bind(bindDesc, gamepadId, gamepadVendor, gamepadProduct, gamepadName)
                input.registerInputDeviceListener(devices, Handler(mainLooper))
            }

            quick = intent?.getBooleanExtra("quick", false) == true
            touchMode = intent?.getBooleanExtra("touch", false) == true
            live = touchMode && intent?.getBooleanExtra("live", false) == true

            // Strictly follow explicit backendMode instead of inferring from port == 0 (Issue #2)!
            val modeName = intent?.getStringExtra("backendMode")
            backendMode = runCatching { modeName?.let(ActivationBackendMode::valueOf) }.getOrNull()
                ?: if ((intent?.getIntExtra("localPort", 0) ?: 0) > 0) ActivationBackendMode.BUILT_IN_ADB
                else ActivationBackendMode.EXTERNAL_SHIZUKU

            if (backendMode == ActivationBackendMode.EXTERNAL_SHIZUKU) {
                manager.connect()
            } else {
                val port = intent?.getIntExtra("localPort", 0) ?: 0
                scope.launch {
                    try {
                        val session = connectBuiltInWithRediscovery(port)
                        local = session
                        manager.connected?.invoke(session)
                    } catch (e: Exception) {
                        if (isActive) {
                            val stopReason = if (e is UnsupportedOperationException) SessionStopReason.PERMISSION_REVOKED
                            else SessionStopReason.TRANSPORT_DISCONNECTED
                            val msg = if (e is UnsupportedOperationException) {
                                e.message ?: "当前系统不支持定向输入"
                            } else {
                                "内置无线调试连接失败，请在首页点击重新连接或重新验证端口"
                            }
                            stopWithReason(stopReason, msg)
                        }
                    }
                }
            }
        } else {
            intent?.getParcelableExtra("launch", ResultReceiver::class.java)?.send(Activity.RESULT_CANCELED, null)
        }
        return START_NOT_STICKY
    }

    private suspend fun connectBuiltInWithRediscovery(initialPort: Int): LocalSession {
        if (initialPort in 1024..65535) {
            try {
                return LocalSession.connect(this@OverlayService, initialPort)
            } catch (failure: Exception) {
                currentCoroutineContext().ensureActive()
                if (failure is UnsupportedOperationException) throw failure
            }
        }
        val found = discoverPort(this@OverlayService, pairing = false, exclude = initialPort.takeIf { it > 0 })
            ?: error("未能自动发现本机无线调试端口")
        return LocalSession.connect(this@OverlayService, found).also {
            LocalAdb.prefs(this@OverlayService).edit().putInt("port", found).apply()
        }
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        if (gamepad) {
            val rect = computeContentRect()
            calibratedRect = rect
            val svc = activeServiceRef
            if (svc != null) {
                scope.launch(Dispatchers.IO) {
                    runCatching { svc.updateGamepadRect(rect.left, rect.top, rect.width, rect.height, rect.rotation) }
                }
            }
            return
        }
        if (calibratedRect != null || (!quick || shown || touchMode)) {
            stopWithReason(SessionStopReason.WINDOW_CHANGED, "屏幕方向已变化，已安全释放输入")
        }
    }

    override fun onTaskRemoved(rootIntent: Intent?) = stopWithReason(SessionStopReason.USER_STOPPED, null)

    override fun onDestroy() {
        ActivationRuntime.get(this).updateRuntimeCapabilities(mappingRunning = false)
        launch?.send(Activity.RESULT_CANCELED, null)
        launch = null
        runCatching { unregisterReceiver(sleep) }
        cursorOverlay.destroy()
        hintsOverlay.destroy()
        touchDebugOverlay.destroy()
        mvpCalibrationOverlay?.destroy()
        mvpCalibrationOverlay = null
        activeServiceRef = null
        if (gamepad) runCatching { input.unregisterInputDeviceListener(devices) }
        if (keyboardDelegate.isInitialized()) keyboard.close()
        queue.close()
        scope.cancel()
        manager.stopped = null
        local?.let { session ->
            kotlin.concurrent.thread(name = "PetitPad-close") {
                try {
                    reportRelease(session.releaseAll())
                } catch (_: Exception) {
                    reportRelease(ReleaseStatus.LINK_LOST)
                } finally {
                    session.close()
                }
            }
        }
        local = null
        manager.disconnect()
        probe.stop()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?) = null
}
