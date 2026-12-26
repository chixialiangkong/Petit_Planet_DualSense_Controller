package io.petitpad.poc.activation

import android.content.Context
import java.util.concurrent.atomic.AtomicLong
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

data class RecoveryPolicy(
    val maxAttempts: Int = 3,
    val baseDelayMs: Long = 1_000L,
    val maxDelayMs: Long = 8_000L,
) {
    fun delayForAttempt(attemptIndex: Int): Long {
        val factor = 1L shl attemptIndex.coerceIn(0, 10)
        return (baseDelayMs * factor).coerceAtMost(maxDelayMs)
    }
}

/**
 * Unified activation state machine managing checks, mDNS discovery, pairing sessions,
 * credential reuse, explicit capability verification, disconnect handling, and exponential-backoff recovery.
 */
class ActivationManager(
    private val backend: ActivationBackend,
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.Default),
    private val dispatcher: CoroutineDispatcher = Dispatchers.Default,
    private val recoveryPolicy: RecoveryPolicy = RecoveryPolicy(),
) {
    private val _state = MutableStateFlow(
        ActivationSnapshot(
            backend = backend.loadSelectedBackend(),
            maxRecoveryAttempts = recoveryPolicy.maxAttempts,
        ),
    )
    val state: StateFlow<ActivationSnapshot> = _state.asStateFlow()

    private val _events = MutableSharedFlow<ActivationEvent>(replay = 0, extraBufferCapacity = 8)
    val events: SharedFlow<ActivationEvent> = _events.asSharedFlow()

    private val sessionGen = AtomicLong(0L)
    private val pairingSessionSeq = AtomicLong(0L)
    private val activePairingSessionId = AtomicLong(0L)
    private var activeJob: Job? = null
    private val lock = Any()
    @Volatile
    private var pendingPairingSuccessAck: Boolean = false
    @Volatile
    private var hasCompletedInitialAutoCheck: Boolean = false

    fun currentPairingSessionId(): Long = activePairingSessionId.get()

    fun consumePendingPairingSuccess(): Boolean {
        synchronized(lock) {
            if (!pendingPairingSuccessAck) return false
            pendingPairingSuccessAck = false
            return true
        }
    }

    /**
     * Cold-launch check: automatically tries silent verification and stale-port rediscovery once
     * if credentials already exist, without replaying first-time success modals.
     */
    fun checkOrAutoRecoverOnLaunch(): Boolean {
        val current = _state.value
        val shouldAutoVerify = !hasCompletedInitialAutoCheck &&
            current.state in setOf(ActivationState.INACTIVE, ActivationState.DISCONNECTED)
        if (shouldAutoVerify) hasCompletedInitialAutoCheck = true
        return checkStatus(autoVerifyIfReady = shouldAutoVerify)
    }

    private fun isCurrent(gen: Long): Boolean = sessionGen.get() == gen

    private fun launchSingleFlight(
        allowPreempt: Boolean = false,
        block: suspend (gen: Long) -> Unit,
    ): Boolean {
        synchronized(lock) {
            if (activeJob?.isActive == true) {
                if (!allowPreempt) return false
                activeJob?.cancel()
            }
            val gen = sessionGen.incrementAndGet()
            _state.update { it.copy(isBusy = true) }
            activeJob = scope.launch(dispatcher) {
                try {
                    block(gen)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (isCurrent(gen)) {
                        _state.update {
                            it.copy(
                                state = ActivationState.FAILED,
                                lastError = e.message ?: "操作异常，请重试。",
                                detail = e.message ?: "操作异常，请重试。",
                                isBusy = false,
                            )
                        }
                    }
                } finally {
                    if (isCurrent(gen)) {
                        _state.update { it.copy(isBusy = false) }
                    }
                }
            }
            return true
        }
    }

    /**
     * Explicitly switch activation channel while preserving persisted pairing credentials on disk.
     * Clears connectionPort and runtime verification state so channels can never bleed into each other.
     */
    fun selectBackend(mode: ActivationBackendMode) {
        synchronized(lock) {
            activeJob?.cancel()
            sessionGen.incrementAndGet()
            activePairingSessionId.set(0L)
            pendingPairingSuccessAck = false
            hasCompletedInitialAutoCheck = false
        }
        backend.invalidatePairingSessions()
        backend.saveSelectedBackend(mode)
        _state.update {
            it.copy(
                backend = mode,
                state = ActivationState.INACTIVE,
                pairingPort = null,
                connectionPort = null,
                serviceUid = null,
                permissionVerified = false,
                inputVerified = false,
                touchVerified = false,
                serviceConnectionStatus = CapabilityState.PENDING,
                keyOutputStatus = CapabilityState.PENDING,
                touchOutputStatus = CapabilityState.PENDING,
                targetWindowStatus = CapabilityState.PENDING,
                mappingRunning = false,
                lastError = "",
                detail = "已切换至${mode.title}",
                isBusy = false,
            )
        }
    }

    /**
     * Re-check environment without emitting any success popup.
     * Preserves in-flight pairing/verification and WAITING_FOR_PAIRING when returning from Settings.
     * When EXTERNAL_SHIZUKU is selected, connectionPort is strictly kept null so built-in ADB is never used.
     */
    fun checkStatus(autoVerifyIfReady: Boolean = false): Boolean {
        val prevState = _state.value.state
        if (prevState in setOf(
                ActivationState.PAIRING,
                ActivationState.STARTING_SERVICE,
                ActivationState.VERIFYING_PERMISSION,
                ActivationState.RECOVERING,
            ) && _state.value.isBusy
        ) {
            return false
        }
        val wasWaitingForPairing = prevState == ActivationState.WAITING_FOR_PAIRING
        val prevPairingPort = _state.value.pairingPort
        val prevSnapshot = _state.value
        val wasActive = prevState == ActivationState.ACTIVE && prevSnapshot.isReady

        return launchSingleFlight(allowPreempt = true) { gen ->
            if (!isCurrent(gen)) return@launchSingleFlight
            val currentBackend = _state.value.backend
            _state.update { it.copy(state = ActivationState.CHECKING, detail = "正在检测系统环境与服务状态…", lastError = "") }

            val env = backend.inspectEnvironment()
            if (!isCurrent(gen)) return@launchSingleFlight

            val base = _state.value.copy(
                developerOptionsEnabled = env.developerOptionsEnabled,
                wirelessDebuggingEnabled = env.wirelessDebuggingEnabled,
                wifiConnected = env.wifiConnected,
                notificationsEnabled = env.notificationsEnabled,
                hasCredentials = env.hasCredentials,
                // Strictly isolate connectionPort to BUILT_IN_ADB mode only (Issue #2).
                connectionPort = if (currentBackend == ActivationBackendMode.BUILT_IN_ADB) {
                    env.savedPort ?: _state.value.connectionPort
                } else {
                    null
                },
                shizukuInstalled = env.shizukuInstalled,
                shizukuRunning = env.shizukuRunning,
                shizukuAuthorized = env.shizukuAuthorized,
            )

            if (currentBackend == ActivationBackendMode.EXTERNAL_SHIZUKU) {
                val next = when {
                    !env.shizukuInstalled || !env.shizukuRunning -> base.copy(
                        state = ActivationState.INACTIVE,
                        connectionPort = null,
                        serviceUid = null,
                        permissionVerified = false,
                        inputVerified = false,
                        touchVerified = false,
                        serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                        keyOutputStatus = CapabilityState.PENDING,
                        touchOutputStatus = CapabilityState.PENDING,
                        targetWindowStatus = CapabilityState.PENDING,
                        detail = if (!env.shizukuInstalled) "未检测到 Shizuku，请先安装或切回内置无线调试" else "Shizuku 尚未启动，请先在 Shizuku 中启动服务",
                    )
                    !env.shizukuAuthorized -> base.copy(
                        state = ActivationState.PERMISSION_REQUIRED,
                        connectionPort = null,
                        serviceUid = null,
                        permissionVerified = false,
                        inputVerified = false,
                        touchVerified = false,
                        serviceConnectionStatus = CapabilityState.PENDING,
                        keyOutputStatus = CapabilityState.PENDING,
                        touchOutputStatus = CapabilityState.PENDING,
                        targetWindowStatus = CapabilityState.PENDING,
                        detail = "请授予 PetitPad 访问 Shizuku 的权限",
                    )
                    env.shizukuUid == 2000 && env.shizukuInjectEvents == true -> base.copy(
                        state = ActivationState.ACTIVE,
                        connectionPort = null,
                        serviceUid = 2000,
                        permissionVerified = true,
                        // Do NOT fabricate input/touch verification before UserService actually inspects IInputManager (Issue #7).
                        inputVerified = prevSnapshot.keyOutputStatus == CapabilityState.VERIFIED,
                        touchVerified = prevSnapshot.touchOutputStatus == CapabilityState.VERIFIED,
                        serviceConnectionStatus = prevSnapshot.serviceConnectionStatus,
                        keyOutputStatus = prevSnapshot.keyOutputStatus,
                        touchOutputStatus = prevSnapshot.touchOutputStatus,
                        targetWindowStatus = prevSnapshot.targetWindowStatus,
                        detail = "Shizuku 已授权，启动游戏时将绑定并校验输入服务",
                    )
                    else -> base.copy(
                        state = ActivationState.PERMISSION_REVOKED,
                        connectionPort = null,
                        permissionVerified = false,
                        inputVerified = false,
                        touchVerified = false,
                        serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                        keyOutputStatus = CapabilityState.UNAVAILABLE,
                        touchOutputStatus = CapabilityState.UNAVAILABLE,
                        targetWindowStatus = CapabilityState.PENDING,
                        detail = "Shizuku 权限不足或未以无线调试方式启动",
                    )
                }
                _state.value = next
                return@launchSingleFlight
            }

            // Built-in ADB mode
            if (env.developerOptionsEnabled == false) {
                _state.value = base.copy(
                    state = ActivationState.DEVELOPER_OPTIONS_REQUIRED,
                    permissionVerified = false,
                    inputVerified = false,
                    touchVerified = false,
                    serviceConnectionStatus = CapabilityState.PENDING,
                    keyOutputStatus = CapabilityState.PENDING,
                    touchOutputStatus = CapabilityState.PENDING,
                    targetWindowStatus = CapabilityState.PENDING,
                    detail = "请先在系统设置中开启开发者选项",
                )
                return@launchSingleFlight
            }
            if (!env.wifiConnected || env.wirelessDebuggingEnabled == false) {
                _state.value = base.copy(
                    state = ActivationState.WIRELESS_DEBUGGING_REQUIRED,
                    permissionVerified = false,
                    inputVerified = false,
                    touchVerified = false,
                    serviceConnectionStatus = CapabilityState.PENDING,
                    keyOutputStatus = CapabilityState.PENDING,
                    touchOutputStatus = CapabilityState.PENDING,
                    targetWindowStatus = CapabilityState.PENDING,
                    detail = if (!env.wifiConnected) "请先连接 Wi-Fi 再开启无线调试" else "请先在开发者选项中开启无线调试",
                )
                return@launchSingleFlight
            }
            if (!env.hasCredentials) {
                if (wasWaitingForPairing && activePairingSessionId.get() != 0L) {
                    _state.value = base.copy(
                        state = ActivationState.WAITING_FOR_PAIRING,
                        pairingPort = prevPairingPort,
                        permissionVerified = false,
                        inputVerified = false,
                        touchVerified = false,
                        detail = "请在系统“使用配对码配对设备”弹窗打开时，通过通知栏或下方输入六位配对码。",
                    )
                } else {
                    _state.value = base.copy(
                        state = ActivationState.INACTIVE,
                        permissionVerified = false,
                        inputVerified = false,
                        touchVerified = false,
                        serviceConnectionStatus = CapabilityState.PENDING,
                        keyOutputStatus = CapabilityState.PENDING,
                        touchOutputStatus = CapabilityState.PENDING,
                        targetWindowStatus = CapabilityState.PENDING,
                        detail = "尚未完成无线调试配对",
                    )
                }
                return@launchSingleFlight
            }

            // Credentials exist; do NOT re-pair automatically.
            if (autoVerifyIfReady) {
                // Pass env.savedPort as cachedPort (NOT manualPort!), so stale cached ports trigger automatic rediscovery (Issue #4).
                verifyBuiltInInternal(
                    gen = gen,
                    base = base,
                    cachedPort = env.savedPort,
                    manualPort = null,
                    emitSuccessEvent = false,
                )
            } else {
                val nextState = if (wasActive) ActivationState.ACTIVE else ActivationState.PAIRED
                _state.value = base.copy(
                    state = nextState,
                    detail = if (nextState == ActivationState.ACTIVE) "映射服务已就绪" else "已完成本机配对，可直接启动手柄映射服务",
                )
            }
        }
    }

    /**
     * Handles Wi-Fi drops and network switches gracefully without crashing or leaving stale ports.
     */
    fun onWifiNetworkChanged(connected: Boolean) {
        val current = _state.value
        if (current.backend != ActivationBackendMode.BUILT_IN_ADB) return
        if (!connected) {
            synchronized(lock) {
                activeJob?.cancel()
                sessionGen.incrementAndGet()
            }
            _state.update {
                it.copy(
                    wifiConnected = false,
                    pairingPort = null,
                    permissionVerified = false,
                    inputVerified = false,
                    touchVerified = false,
                    serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                    targetWindowStatus = CapabilityState.PENDING,
                    mappingRunning = false,
                    state = ActivationState.WIRELESS_DEBUGGING_REQUIRED,
                    lastError = "Wi-Fi 已断开或网络发生变化，请重新连接 Wi-Fi。",
                    detail = "Wi-Fi 已断开，请连接 Wi-Fi 后继续",
                    isBusy = false,
                )
            }
        } else {
            _state.update {
                it.copy(
                    wifiConnected = true,
                    pairingPort = null,
                    lastError = if (it.state == ActivationState.WIRELESS_DEBUGGING_REQUIRED) "" else it.lastError,
                    detail = if (it.state == ActivationState.ACTIVE) "Wi-Fi 网络已切换，正在确认连接状态…" else it.detail,
                )
            }
            if (current.state == ActivationState.ACTIVE || current.state == ActivationState.DISCONNECTED) {
                recover()
            } else if (current.state == ActivationState.WIRELESS_DEBUGGING_REQUIRED) {
                checkStatus(autoVerifyIfReady = false)
            }
        }
    }

    /**
     * Begin pairing discovery with a fresh pairing session ID and send the RemoteInput notification.
     */
    fun startPairingDiscovery(): Boolean = launchSingleFlight(allowPreempt = false) { gen ->
        if (!isCurrent(gen)) return@launchSingleFlight
        val pairingSessionId = pairingSessionSeq.incrementAndGet()
        activePairingSessionId.set(pairingSessionId)
        _state.update {
            it.copy(
                state = ActivationState.DISCOVERING_PAIRING_SERVICE,
                detail = "正在发现本机无线调试配对服务…",
                lastError = "",
                pairingPort = null,
            )
        }
        backend.requestPairingNotification(pairingSessionId)
        val foundPort = backend.discoverPairingPort()
        if (!isCurrent(gen) || activePairingSessionId.get() != pairingSessionId) return@launchSingleFlight
        _state.update {
            it.copy(
                state = ActivationState.WAITING_FOR_PAIRING,
                pairingPort = foundPort,
                detail = if (foundPort != null) {
                    "已发现本机配对服务，请在通知栏或下方输入六位配对码。"
                } else {
                    "请在系统无线调试中点击“使用配对码配对设备”，然后输入六位配对码（若未自动发现可填写配对端口）。"
                },
            )
        }
    }

    /**
     * Submit a 6-digit pairing code (preserving leading zeroes) with optional manual port.
     * Emits ShowPairingSuccess ONLY if backend.pair returns PairingResult.Success for the active session.
     */
    fun submitPairingCode(code: String, manualPort: Int? = null): Boolean = launchSingleFlight(allowPreempt = false) { gen ->
        if (!isCurrent(gen)) return@launchSingleFlight
        val clean = io.petitpad.poc.local.LocalPorts.pairingCode(code)
        if (clean == null) {
            _state.update {
                it.copy(
                    state = ActivationState.WAITING_FOR_PAIRING,
                    lastError = "请输入六位数字配对码（保留前导零）。",
                    detail = "配对码格式无效",
                )
            }
            return@launchSingleFlight
        }
        val pairingSessionId = activePairingSessionId.get().takeIf { it != 0L }
            ?: pairingSessionSeq.incrementAndGet().also { activePairingSessionId.set(it) }
        var targetPort = manualPort ?: _state.value.pairingPort
        if (targetPort == null) {
            _state.update {
                it.copy(
                    state = ActivationState.DISCOVERING_PAIRING_SERVICE,
                    detail = "正在查找本机配对端口…",
                    lastError = "",
                )
            }
            targetPort = backend.discoverPairingPort()
            if (!isCurrent(gen) || activePairingSessionId.get() != pairingSessionId) return@launchSingleFlight
        }
        if (targetPort == null) {
            _state.update {
                it.copy(
                    state = ActivationState.WAITING_FOR_PAIRING,
                    lastError = "未发现本机配对端口，请确认“使用配对码配对设备”弹窗已打开，或手动输入配对端口。",
                    detail = "等待配对端口",
                )
            }
            return@launchSingleFlight
        }

        _state.update {
            it.copy(
                state = ActivationState.PAIRING,
                pairingPort = targetPort,
                detail = "正在进行本机安全配对…",
                lastError = "",
            )
        }
        val result = backend.pair(targetPort, clean)
        if (!isCurrent(gen) || activePairingSessionId.get() != pairingSessionId) return@launchSingleFlight
        when (result) {
            is PairingResult.Success -> {
                activePairingSessionId.set(0L)
                backend.clearPairingNotifications()
                _state.update {
                    it.copy(
                        state = ActivationState.PAIRED,
                        hasCredentials = true,
                        pairingPort = null,
                        lastError = "",
                        detail = "配对成功，可以启动手柄映射服务。",
                    )
                }
                _events.tryEmit(ActivationEvent.ShowPairingSuccess)
            }
            is PairingResult.Failure -> {
                _state.update {
                    it.copy(
                        state = ActivationState.WAITING_FOR_PAIRING,
                        pairingPort = if (result.codeInvalidOrExpired) null else targetPort,
                        lastError = result.reason,
                        detail = result.reason,
                    )
                }
                _events.tryEmit(ActivationEvent.ErrorNotice(result.reason))
            }
        }
    }

    /**
     * Called when RemoteInput notification BroadcastReceiver finishes a pairing attempt.
     * Strictly validates pairingSessionId so stale/post-reset callbacks can NEVER overwrite state (Issue #6).
     */
    fun onNotificationPairingResult(
        success: Boolean,
        reason: String = "",
        sessionId: Long? = null,
    ): Boolean {
        synchronized(lock) {
            val activeSession = activePairingSessionId.get()
            if (activeSession == 0L) return false
            if (sessionId != null && sessionId != activeSession) return false
            if (success) {
                activePairingSessionId.set(0L)
                pendingPairingSuccessAck = true
            }
            activeJob?.cancel()
            sessionGen.incrementAndGet()
        }
        if (success) {
            _state.update {
                it.copy(
                    state = ActivationState.PAIRED,
                    hasCredentials = true,
                    pairingPort = null,
                    lastError = "",
                    detail = "配对成功，可以启动手柄映射服务。",
                    isBusy = false,
                )
            }
            _events.tryEmit(ActivationEvent.ShowPairingSuccess)
        } else {
            val msg = reason.ifEmpty { "配对失败，请重试。" }
            _state.update {
                it.copy(
                    state = ActivationState.WAITING_FOR_PAIRING,
                    pairingPort = null,
                    lastError = msg,
                    detail = msg,
                    isBusy = false,
                )
            }
        }
        return true
    }

    /**
     * Discover connection port (or use cached/manual port), start service, and verify permission & capabilities.
     * Emits ShowActivationSuccess ONLY on genuine verification when user-initiated.
     */
    fun activateService(manualPort: Int? = null): Boolean = launchSingleFlight(allowPreempt = false) { gen ->
        if (!isCurrent(gen)) return@launchSingleFlight
        if (_state.value.backend == ActivationBackendMode.EXTERNAL_SHIZUKU) {
            _state.update {
                it.copy(
                    state = ActivationState.VERIFYING_PERMISSION,
                    connectionPort = null,
                    detail = "正在校验 Shizuku 授权状态…",
                    lastError = "",
                )
            }
            when (val res = backend.verifyExternalShizuku()) {
                is ServiceVerificationResult.Verified -> {
                    if (!isCurrent(gen)) return@launchSingleFlight
                    _state.update {
                        it.copy(
                            state = ActivationState.ACTIVE,
                            connectionPort = null,
                            serviceUid = res.uid,
                            permissionVerified = res.permissionGranted,
                            inputVerified = res.keyOutputStatus == CapabilityState.VERIFIED,
                            touchVerified = res.touchOutputStatus == CapabilityState.VERIFIED,
                            serviceConnectionStatus = if (res.serviceConnected) CapabilityState.VERIFIED else CapabilityState.PENDING,
                            keyOutputStatus = res.keyOutputStatus,
                            touchOutputStatus = res.touchOutputStatus,
                            targetWindowStatus = CapabilityState.PENDING,
                            detail = "Shizuku 已授权，输入与触控将在启动游戏时实时校验",
                            lastError = "",
                        )
                    }
                    _events.tryEmit(ActivationEvent.ShowActivationSuccess)
                }
                is ServiceVerificationResult.Failure -> {
                    if (!isCurrent(gen)) return@launchSingleFlight
                    _state.update {
                        it.copy(
                            state = if (res.permissionDenied) ActivationState.PERMISSION_REQUIRED else ActivationState.FAILED,
                            connectionPort = null,
                            permissionVerified = false,
                            inputVerified = false,
                            touchVerified = false,
                            serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                            keyOutputStatus = CapabilityState.UNAVAILABLE,
                            touchOutputStatus = CapabilityState.UNAVAILABLE,
                            lastError = res.reason,
                            detail = res.reason,
                        )
                    }
                }
            }
            return@launchSingleFlight
        }
        val cachedPort = if (manualPort == null) _state.value.connectionPort else null
        verifyBuiltInInternal(gen, _state.value, cachedPort = cachedPort, manualPort = manualPort, emitSuccessEvent = true)
    }

    /**
     * Finite exponential-backoff recovery after disconnect/reboot/Wi-Fi switch.
     * Never replays the first-time ActivationSucceeded animation!
     */
    fun recover(): Boolean = launchSingleFlight(allowPreempt = true) { gen ->
        if (!isCurrent(gen)) return@launchSingleFlight
        if (_state.value.backend == ActivationBackendMode.EXTERNAL_SHIZUKU) {
            _state.update {
                it.copy(
                    state = ActivationState.RECOVERING,
                    connectionPort = null,
                    recoveryAttempt = 1,
                    detail = "正在重新检查 Shizuku 服务…",
                )
            }
            val res = backend.verifyExternalShizuku()
            if (!isCurrent(gen)) return@launchSingleFlight
            when (res) {
                is ServiceVerificationResult.Verified -> _state.update {
                    it.copy(
                        state = ActivationState.ACTIVE,
                        connectionPort = null,
                        serviceUid = res.uid,
                        permissionVerified = true,
                        inputVerified = res.keyOutputStatus == CapabilityState.VERIFIED,
                        touchVerified = res.touchOutputStatus == CapabilityState.VERIFIED,
                        serviceConnectionStatus = if (res.serviceConnected) CapabilityState.VERIFIED else CapabilityState.PENDING,
                        keyOutputStatus = res.keyOutputStatus,
                        touchOutputStatus = res.touchOutputStatus,
                        recoveryAttempt = 0,
                        lastError = "",
                        detail = "Shizuku 授权已恢复",
                    )
                }
                is ServiceVerificationResult.Failure -> _state.update {
                    it.copy(
                        state = if (res.permissionDenied) ActivationState.PERMISSION_REVOKED else ActivationState.DISCONNECTED,
                        connectionPort = null,
                        permissionVerified = false,
                        inputVerified = false,
                        touchVerified = false,
                        serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                        lastError = res.reason,
                        detail = res.reason,
                    )
                }
            }
            return@launchSingleFlight
        }

        val env = backend.inspectEnvironment()
        if (!isCurrent(gen)) return@launchSingleFlight
        if (!env.hasCredentials) {
            _state.update {
                it.copy(
                    state = ActivationState.INACTIVE,
                    hasCredentials = false,
                    permissionVerified = false,
                    inputVerified = false,
                    touchVerified = false,
                    serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                    lastError = "未找到有效配对凭据，请重新完成配对。",
                    detail = "需要重新配对",
                )
            }
            return@launchSingleFlight
        }
        if (!env.wifiConnected) {
            _state.update {
                it.copy(
                    state = ActivationState.WIRELESS_DEBUGGING_REQUIRED,
                    wifiConnected = false,
                    permissionVerified = false,
                    inputVerified = false,
                    touchVerified = false,
                    serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                    lastError = "Wi-Fi 已断开，请重新连接 Wi-Fi 后重试。",
                    detail = "请连接 Wi-Fi",
                )
            }
            return@launchSingleFlight
        }

        var lastFailure: ServiceVerificationResult.Failure? = null
        var previousPort: Int? = env.savedPort
        for (attempt in 0 until recoveryPolicy.maxAttempts) {
            if (!isCurrent(gen)) return@launchSingleFlight
            _state.update {
                it.copy(
                    state = ActivationState.RECOVERING,
                    recoveryAttempt = attempt + 1,
                    detail = "正在尝试恢复连接（第 ${attempt + 1}/${recoveryPolicy.maxAttempts} 次）…",
                    lastError = "",
                )
            }
            val discovered = if (attempt == 0 && previousPort != null) {
                previousPort
            } else {
                backend.discoverConnectionPort(exclude = if (attempt > 0) previousPort else null)
                    ?: previousPort
            }
            if (!isCurrent(gen)) return@launchSingleFlight
            if (discovered != null) {
                when (val result = backend.startAndVerifyBuiltIn(discovered)) {
                    is ServiceVerificationResult.Verified -> {
                        if (!isCurrent(gen)) return@launchSingleFlight
                        backend.saveVerifiedPort(result.port)
                        _state.update {
                            it.copy(
                                state = ActivationState.ACTIVE,
                                connectionPort = result.port,
                                serviceUid = result.uid,
                                permissionVerified = result.permissionGranted,
                                inputVerified = result.keyOutputStatus == CapabilityState.VERIFIED,
                                touchVerified = result.touchOutputStatus == CapabilityState.VERIFIED,
                                serviceConnectionStatus = CapabilityState.VERIFIED,
                                keyOutputStatus = result.keyOutputStatus,
                                touchOutputStatus = result.touchOutputStatus,
                                targetWindowStatus = CapabilityState.PENDING,
                                recoveryAttempt = 0,
                                lastError = "",
                                detail = "映射服务已恢复就绪",
                            )
                        }
                        return@launchSingleFlight
                    }
                    is ServiceVerificationResult.Failure -> {
                        lastFailure = result
                        if (result.credentialsInvalid) {
                            backend.markPaired(false)
                            _state.update {
                                it.copy(
                                    state = ActivationState.PERMISSION_REVOKED,
                                    hasCredentials = false,
                                    permissionVerified = false,
                                    inputVerified = false,
                                    touchVerified = false,
                                    serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                                    lastError = result.reason,
                                    detail = result.reason,
                                )
                            }
                            return@launchSingleFlight
                        }
                        if (result.permissionDenied) {
                            _state.update {
                                it.copy(
                                    state = ActivationState.PERMISSION_REVOKED,
                                    permissionVerified = false,
                                    inputVerified = false,
                                    touchVerified = false,
                                    serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                                    lastError = result.reason,
                                    detail = result.reason,
                                )
                            }
                            return@launchSingleFlight
                        }
                        if (result.portChanged) previousPort = discovered
                    }
                }
            }
            if (attempt + 1 < recoveryPolicy.maxAttempts) {
                delay(recoveryPolicy.delayForAttempt(attempt))
            }
        }
        if (!isCurrent(gen)) return@launchSingleFlight
        val reason = lastFailure?.reason ?: "未能自动恢复连接，请检查无线调试是否开启后重试。"
        _state.update {
            it.copy(
                state = ActivationState.DISCONNECTED,
                permissionVerified = false,
                inputVerified = false,
                touchVerified = false,
                serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                lastError = reason,
                detail = reason,
            )
        }
    }

    private suspend fun verifyBuiltInInternal(
        gen: Long,
        base: ActivationSnapshot,
        cachedPort: Int?,
        manualPort: Int?,
        emitSuccessEvent: Boolean,
    ) {
        var port = manualPort ?: cachedPort
        if (port == null || port !in 1024..65535) {
            _state.value = base.copy(
                state = ActivationState.DISCOVERING_CONNECTION_SERVICE,
                detail = "正在发现本机无线调试连接服务…",
                lastError = "",
            )
            port = backend.discoverConnectionPort()
            if (!isCurrent(gen)) return
        }
        if (port == null) {
            _state.update {
                it.copy(
                    state = ActivationState.FAILED,
                    permissionVerified = false,
                    inputVerified = false,
                    touchVerified = false,
                    serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                    lastError = "未发现本机连接服务，请确认无线调试已开启，或手动输入连接端口。",
                    detail = "未找到连接端口",
                )
            }
            return
        }

        _state.update {
            it.copy(
                state = ActivationState.CONNECTING,
                connectionPort = port,
                detail = "正在连接本机调试服务…",
                lastError = "",
            )
        }
        _state.update {
            it.copy(
                state = ActivationState.STARTING_SERVICE,
                detail = "正在启动手柄映射服务…",
            )
        }
        _state.update {
            it.copy(
                state = ActivationState.VERIFYING_PERMISSION,
                detail = "正在校验服务权限与输入接口…",
            )
        }

        var result = backend.startAndVerifyBuiltIn(port)
        if (!isCurrent(gen)) return

        // When manualPort is null (cached or auto-discovered port failed), automatically rediscover a new port (Issue #4).
        if (result is ServiceVerificationResult.Failure &&
            !result.credentialsInvalid &&
            !result.permissionDenied &&
            manualPort == null
        ) {
            _state.update {
                it.copy(
                    state = ActivationState.DISCOVERING_CONNECTION_SERVICE,
                    detail = "连接端口可能已变化，正在重新发现…",
                )
            }
            val redetected = backend.discoverConnectionPort(exclude = port)
            if (!isCurrent(gen)) return
            if (redetected != null) {
                port = redetected
                _state.update {
                    it.copy(
                        state = ActivationState.VERIFYING_PERMISSION,
                        connectionPort = redetected,
                        detail = "正在通过新端口校验服务能力…",
                    )
                }
                result = backend.startAndVerifyBuiltIn(redetected)
                if (!isCurrent(gen)) return
            }
        }

        when (result) {
            is ServiceVerificationResult.Verified -> {
                backend.saveVerifiedPort(result.port)
                _state.update {
                    it.copy(
                        state = ActivationState.ACTIVE,
                        hasCredentials = true,
                        connectionPort = result.port,
                        serviceUid = result.uid,
                        permissionVerified = result.permissionGranted,
                        inputVerified = result.keyOutputStatus == CapabilityState.VERIFIED,
                        touchVerified = result.touchOutputStatus == CapabilityState.VERIFIED,
                        serviceConnectionStatus = CapabilityState.VERIFIED,
                        keyOutputStatus = result.keyOutputStatus,
                        touchOutputStatus = result.touchOutputStatus,
                        targetWindowStatus = CapabilityState.PENDING,
                        recoveryAttempt = 0,
                        lastError = "",
                        detail = "映射服务已就绪",
                    )
                }
                if (emitSuccessEvent) {
                    _events.tryEmit(ActivationEvent.ShowActivationSuccess)
                }
            }
            is ServiceVerificationResult.Failure -> {
                if (result.credentialsInvalid) {
                    backend.markPaired(false)
                }
                val nextState = when {
                    result.credentialsInvalid -> ActivationState.PERMISSION_REVOKED
                    result.permissionDenied -> ActivationState.PERMISSION_REQUIRED
                    else -> ActivationState.FAILED
                }
                _state.update {
                    it.copy(
                        state = nextState,
                        hasCredentials = if (result.credentialsInvalid) false else it.hasCredentials,
                        permissionVerified = false,
                        inputVerified = false,
                        touchVerified = false,
                        serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                        keyOutputStatus = CapabilityState.UNAVAILABLE,
                        touchOutputStatus = CapabilityState.UNAVAILABLE,
                        lastError = result.reason,
                        detail = result.reason,
                    )
                }
                _events.tryEmit(ActivationEvent.ErrorNotice(result.reason))
            }
        }
    }

    /**
     * Updates runtime-verified capabilities observed by OverlayService during an actual game session
     * without falsifying capabilities before real checks pass (Issue #7) and without clearing service
     * state when only a Bluetooth controller disconnects (Issue #5).
     */
    fun updateRuntimeCapabilities(
        serviceConnected: CapabilityState? = null,
        keyOutput: CapabilityState? = null,
        touchOutput: CapabilityState? = null,
        targetWindow: CapabilityState? = null,
        mappingRunning: Boolean? = null,
    ) {
        _state.update { cur ->
            val nextKey = keyOutput ?: cur.keyOutputStatus
            val nextTouch = touchOutput ?: cur.touchOutputStatus
            cur.copy(
                serviceConnectionStatus = serviceConnected ?: cur.serviceConnectionStatus,
                keyOutputStatus = nextKey,
                touchOutputStatus = nextTouch,
                targetWindowStatus = targetWindow ?: cur.targetWindowStatus,
                inputVerified = nextKey == CapabilityState.VERIFIED,
                touchVerified = nextTouch == CapabilityState.VERIFIED,
                mappingRunning = mappingRunning ?: cur.mappingRunning,
            )
        }
    }

    /**
     * Immediately exit ACTIVE on genuine permission-service transport disconnect.
     * MUST NOT be called for Bluetooth controller disconnection (Issue #5).
     */
    fun onServiceDisconnected(reason: String = "权限服务连接已断开") {
        synchronized(lock) {
            activeJob?.cancel()
            sessionGen.incrementAndGet()
        }
        _state.update {
            it.copy(
                state = ActivationState.DISCONNECTED,
                permissionVerified = false,
                inputVerified = false,
                touchVerified = false,
                serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                keyOutputStatus = CapabilityState.PENDING,
                touchOutputStatus = CapabilityState.PENDING,
                targetWindowStatus = CapabilityState.PENDING,
                mappingRunning = false,
                lastError = reason,
                detail = reason,
                isBusy = false,
            )
        }
    }

    /**
     * Immediately exit ACTIVE when authorization is revoked.
     */
    fun onPermissionRevoked(reason: String = "输入权限已失效或已被撤销，请重新授权。") {
        synchronized(lock) {
            activeJob?.cancel()
            sessionGen.incrementAndGet()
        }
        _state.update {
            it.copy(
                state = ActivationState.PERMISSION_REVOKED,
                permissionVerified = false,
                inputVerified = false,
                touchVerified = false,
                serviceConnectionStatus = CapabilityState.UNAVAILABLE,
                keyOutputStatus = CapabilityState.UNAVAILABLE,
                touchOutputStatus = CapabilityState.UNAVAILABLE,
                targetWindowStatus = CapabilityState.PENDING,
                mappingRunning = false,
                lastError = reason,
                detail = reason,
                isBusy = false,
            )
        }
    }

    fun resetCredentials(): Boolean = launchSingleFlight(allowPreempt = true) { gen ->
        synchronized(lock) {
            activePairingSessionId.set(0L)
            pendingPairingSuccessAck = false
        }
        backend.invalidatePairingSessions()
        backend.clearCredentials()
        if (!isCurrent(gen)) return@launchSingleFlight
        _state.update {
            it.copy(
                state = ActivationState.INACTIVE,
                hasCredentials = false,
                pairingPort = null,
                connectionPort = null,
                serviceUid = null,
                permissionVerified = false,
                inputVerified = false,
                touchVerified = false,
                serviceConnectionStatus = CapabilityState.PENDING,
                keyOutputStatus = CapabilityState.PENDING,
                touchOutputStatus = CapabilityState.PENDING,
                targetWindowStatus = CapabilityState.PENDING,
                mappingRunning = false,
                lastError = "",
                detail = "已清除本机配对凭据",
            )
        }
    }
}

object ActivationRuntime {
    @Volatile
    private var instance: ActivationManager? = null

    fun get(context: Context): ActivationManager {
        instance?.let { return it }
        return synchronized(this) {
            instance ?: ActivationManager(AdbActivationBackend(context.applicationContext)).also {
                instance = it
            }
        }
    }

    fun notifyExternalPairingSuccess(context: Context, sessionId: Long) {
        get(context).onNotificationPairingResult(success = true, sessionId = sessionId)
    }

    fun notifyExternalPairingFailure(reason: String, sessionId: Long) {
        instance?.onNotificationPairingResult(success = false, reason = reason, sessionId = sessionId)
    }
}
