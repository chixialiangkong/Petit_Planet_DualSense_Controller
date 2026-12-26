package io.petitpad.poc.activation

import android.app.NotificationManager
import android.content.Context
import android.content.pm.PackageManager
import android.provider.Settings
import io.petitpad.poc.local.LocalAdb
import io.petitpad.poc.local.LocalSession
import io.petitpad.poc.local.PairingReply
import io.petitpad.poc.local.discoverPort
import io.petitpad.poc.local.isWifiConnected
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import moe.shizuku.server.IShizukuService
import rikka.shizuku.Shizuku

data class EnvironmentStatus(
    val developerOptionsEnabled: Boolean?,
    val wirelessDebuggingEnabled: Boolean?,
    val wifiConnected: Boolean,
    val notificationsEnabled: Boolean,
    val hasCredentials: Boolean,
    val savedPort: Int?,
    val shizukuInstalled: Boolean,
    val shizukuRunning: Boolean,
    val shizukuAuthorized: Boolean,
    val shizukuUid: Int?,
    val shizukuInjectEvents: Boolean?,
)

sealed interface PairingResult {
    data class Success(val port: Int) : PairingResult
    data class Failure(val reason: String, val codeInvalidOrExpired: Boolean = false) : PairingResult
}

sealed interface ServiceVerificationResult {
    data class Verified(
        val port: Int,
        val uid: Int,
        val permissionGranted: Boolean,
        val inputReady: Boolean,
        val touchReady: Boolean,
        val serviceConnected: Boolean = true,
        val keyOutputStatus: CapabilityState = if (inputReady) CapabilityState.VERIFIED else CapabilityState.PENDING,
        val touchOutputStatus: CapabilityState = if (touchReady) CapabilityState.VERIFIED else CapabilityState.PENDING,
    ) : ServiceVerificationResult

    data class Failure(
        val reason: String,
        val credentialsInvalid: Boolean = false,
        val permissionDenied: Boolean = false,
        val portChanged: Boolean = false,
    ) : ServiceVerificationResult
}

interface ActivationBackend {
    suspend fun inspectEnvironment(): EnvironmentStatus
    suspend fun discoverPairingPort(timeoutMs: Long = 4500L): Int?
    suspend fun pair(port: Int, code: String): PairingResult
    suspend fun discoverConnectionPort(exclude: Int? = null, timeoutMs: Long = 4500L): Int?
    suspend fun startAndVerifyBuiltIn(port: Int): ServiceVerificationResult
    suspend fun verifyExternalShizuku(): ServiceVerificationResult
    suspend fun saveVerifiedPort(port: Int)
    suspend fun markPaired(paired: Boolean)
    suspend fun clearCredentials()
    fun requestPairingNotification()
    fun requestPairingNotification(sessionId: Long) = requestPairingNotification()
    fun clearPairingNotifications()
    fun invalidatePairingSessions() = clearPairingNotifications()
    fun loadSelectedBackend(): ActivationBackendMode = ActivationBackendMode.BUILT_IN_ADB
    fun saveSelectedBackend(mode: ActivationBackendMode) = Unit
}

internal class AdbActivationBackend(private val appContext: Context) : ActivationBackend {

    override fun loadSelectedBackend(): ActivationBackendMode {
        val raw = LocalAdb.prefs(appContext).getString(KEY_BACKEND, null)
        return runCatching { raw?.let(ActivationBackendMode::valueOf) }.getOrNull()
            ?: ActivationBackendMode.BUILT_IN_ADB
    }

    override fun saveSelectedBackend(mode: ActivationBackendMode) {
        LocalAdb.prefs(appContext).edit().putString(KEY_BACKEND, mode.name).apply()
    }

    override suspend fun inspectEnvironment(): EnvironmentStatus = withContext(Dispatchers.IO) {
        val devEnabled = runCatching {
            Settings.Global.getInt(appContext.contentResolver, Settings.Global.DEVELOPMENT_SETTINGS_ENABLED, 0) == 1
        }.getOrNull()

        val wirelessEnabled = runCatching {
            val raw = Settings.Global.getInt(appContext.contentResolver, "adb_wifi_enabled")
            raw == 1
        }.getOrNull()

        val wifi = isWifiConnected(appContext)
        val notifEnabled = appContext.getSystemService(NotificationManager::class.java)
            ?.areNotificationsEnabled() ?: false
        val hasCreds = LocalAdb.isPaired(appContext) && LocalAdb.hasKeyPair()
        val savedPort = LocalAdb.port(appContext).takeIf { it in 1024..65535 }

        val shizukuInstalled = runCatching {
            appContext.packageManager.getPackageInfo("moe.shizuku.privileged.api", PackageManager.PackageInfoFlags.of(0))
            true
        }.getOrDefault(false)
        val shizukuRunning = runCatching { Shizuku.pingBinder() }.getOrDefault(false)
        var shizukuAuthorized = false
        var shizukuUid: Int? = null
        var shizukuInject: Boolean? = null
        if (shizukuRunning && runCatching { !Shizuku.isPreV11() }.getOrDefault(false)) {
            shizukuAuthorized = runCatching {
                IShizukuService.Stub.asInterface(Shizuku.getBinder())?.checkSelfPermission() == true
            }.getOrDefault(false)
            if (shizukuAuthorized) {
                shizukuUid = runCatching { Shizuku.getUid() }.getOrNull()
                shizukuInject = runCatching {
                    Shizuku.checkRemotePermission("android.permission.INJECT_EVENTS") ==
                        PackageManager.PERMISSION_GRANTED
                }.getOrNull()
            }
        }

        EnvironmentStatus(
            developerOptionsEnabled = devEnabled,
            wirelessDebuggingEnabled = wirelessEnabled,
            wifiConnected = wifi,
            notificationsEnabled = notifEnabled,
            hasCredentials = hasCreds,
            savedPort = savedPort,
            shizukuInstalled = shizukuInstalled,
            shizukuRunning = shizukuRunning,
            shizukuAuthorized = shizukuAuthorized,
            shizukuUid = shizukuUid,
            shizukuInjectEvents = shizukuInject,
        )
    }

    override suspend fun discoverPairingPort(timeoutMs: Long): Int? =
        discoverPort(appContext, pairing = true, timeoutMs = timeoutMs)

    override suspend fun pair(port: Int, code: String): PairingResult = withContext(Dispatchers.IO) {
        if (port !in 1024..65535) {
            return@withContext PairingResult.Failure("配对端口无效，请输入 1024–65535 范围内的端口。")
        }
        val cleanCode = io.petitpad.poc.local.LocalPorts.pairingCode(code)
            ?: return@withContext PairingResult.Failure("请输入六位数字配对码（保留前导零）。", codeInvalidOrExpired = true)
        val ok = runCatching {
            LocalAdb.create().pair(LocalAdb.HOST, port, cleanCode)
        }.onFailure {
            android.util.Log.w("PadActivation", "Local ADB pair error: ${it.javaClass.simpleName}")
        }.getOrDefault(false)
        if (ok) {
            LocalAdb.prefs(appContext).edit().putBoolean("paired", true).apply()
            PairingResult.Success(port)
        } else {
            PairingResult.Failure("配对失败：配对码可能错误或已过期，请重新打开系统配对弹窗并重试。", codeInvalidOrExpired = true)
        }
    }

    override suspend fun discoverConnectionPort(exclude: Int?, timeoutMs: Long): Int? =
        discoverPort(appContext, pairing = false, exclude = exclude, timeoutMs = timeoutMs)

    override suspend fun startAndVerifyBuiltIn(port: Int): ServiceVerificationResult = withContext(Dispatchers.IO) {
        try {
            val session = LocalSession.connect(appContext, port)
            val info = session.inspect()
            withContext(NonCancellable + Dispatchers.IO) { session.close() }
            val uid = info.getInt("uid", -1)
            val perm = info.getBoolean("permission", false)
            val input = info.getBoolean("input", false)
            if (uid == 2000 && perm && input) {
                LocalAdb.prefs(appContext).edit().putBoolean("paired", true).putInt("port", port).apply()
                // InputManagerBridge.verify() verified both injectInputEvent & injectInputEventToTarget.
                // Actual target game window / touch delivery remains PENDING until game enters foreground.
                ServiceVerificationResult.Verified(
                    port = port,
                    uid = uid,
                    permissionGranted = true,
                    inputReady = true,
                    touchReady = false,
                    serviceConnected = true,
                    keyOutputStatus = CapabilityState.VERIFIED,
                    touchOutputStatus = CapabilityState.PENDING,
                )
            } else {
                ServiceVerificationResult.Failure(
                    reason = "服务权限检查未通过（UID=$uid，权限=$perm，输入=$input）",
                    permissionDenied = !perm,
                )
            }
        } catch (e: UnsupportedOperationException) {
            ServiceVerificationResult.Failure(
                reason = e.message ?: "当前系统拒绝输入权限或缺少定向注入接口",
                permissionDenied = true,
            )
        } catch (e: Exception) {
            val cls = e.javaClass.simpleName
            val msg = e.message.orEmpty()
            val authFail = cls.contains("Unauthorised", ignoreCase = true) ||
                cls.contains("SSL", ignoreCase = true) ||
                msg.contains("unauthoris", ignoreCase = true) ||
                msg.contains("certificate", ignoreCase = true)
            val portFail = cls.contains("Connect", ignoreCase = true) ||
                msg.contains("ECONNREFUSED", ignoreCase = true) ||
                cls.contains("Timeout", ignoreCase = true)
            ServiceVerificationResult.Failure(
                reason = when {
                    authFail -> "本机配对凭据已失效或已被系统撤销，请重新配对。"
                    portFail -> "连接端口无响应，无线调试端口可能已变更或已关闭。"
                    else -> "无法连接到本机输入服务，请确认无线调试已开启并连接同一 Wi-Fi。"
                },
                credentialsInvalid = authFail,
                portChanged = portFail,
            )
        }
    }

    override suspend fun verifyExternalShizuku(): ServiceVerificationResult = withContext(Dispatchers.IO) {
        val env = inspectEnvironment()
        when {
            !env.shizukuInstalled -> ServiceVerificationResult.Failure("未检测到 Shizuku，请安装或切换为内置无线调试模式。")
            !env.shizukuRunning -> ServiceVerificationResult.Failure("Shizuku 服务未运行，请先启动 Shizuku。")
            !env.shizukuAuthorized -> ServiceVerificationResult.Failure("Shizuku 尚未授权给 PetitPad，请前往授权。", permissionDenied = true)
            env.shizukuUid != 2000 -> ServiceVerificationResult.Failure("当前 Shizuku 非 ADB 模式（UID=${env.shizukuUid}）。", permissionDenied = true)
            env.shizukuInjectEvents != true -> ServiceVerificationResult.Failure("Shizuku 缺少 INJECT_EVENTS 权限。", permissionDenied = true)
            else -> ServiceVerificationResult.Verified(
                port = 0,
                uid = 2000,
                permissionGranted = true,
                inputReady = false,
                touchReady = false,
                serviceConnected = false, // UserService has not been bound yet; becomes VERIFIED on real session bind
                keyOutputStatus = CapabilityState.PENDING,
                touchOutputStatus = CapabilityState.PENDING,
            )
        }
    }

    override suspend fun saveVerifiedPort(port: Int) {
        LocalAdb.prefs(appContext).edit().putBoolean("paired", true).putInt("port", port).apply()
    }

    override suspend fun markPaired(paired: Boolean) {
        LocalAdb.prefs(appContext).edit().putBoolean("paired", paired).apply()
    }

    override suspend fun clearCredentials() {
        val currentBackend = loadSelectedBackend()
        LocalAdb.clearCredentials(appContext)
        saveSelectedBackend(currentBackend)
    }

    override fun requestPairingNotification() {
        PairingReply.request(appContext, sessionId = 1L)
    }

    override fun requestPairingNotification(sessionId: Long) {
        PairingReply.request(appContext, sessionId = sessionId)
    }

    override fun clearPairingNotifications() {
        PairingReply.cancelAllNotifications(appContext)
    }

    override fun invalidatePairingSessions() {
        PairingReply.invalidateSessions(appContext)
    }

    private companion object {
        const val KEY_BACKEND = "selected_backend"
    }
}
