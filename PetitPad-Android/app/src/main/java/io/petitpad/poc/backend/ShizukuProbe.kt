package io.petitpad.poc.backend

import android.content.Context
import android.content.pm.PackageManager
import android.os.Handler
import android.os.Looper
import android.os.RemoteException
import android.util.Log
import androidx.compose.runtime.mutableStateOf
import moe.shizuku.server.IShizukuService
import rikka.shizuku.Shizuku

data class ShizukuStatus(
    val installed: Boolean = false,
    val running: Boolean = false,
    val authorized: Boolean = false,
    val uid: Int? = null,
    val version: Int? = null,
    val injectEvents: Boolean? = null,
    val monitorInput: Boolean? = null,
    val detail: String = "",
)

class ShizukuProbe(private val context: Context) {
    val status = mutableStateOf(ShizukuStatus())
    private val handler = Handler(Looper.getMainLooper())
    private val binderReceived = Shizuku.OnBinderReceivedListener { refresh() }
    private val binderDead = Shizuku.OnBinderDeadListener {
        Log.i("PetitPad", "Shizuku binder disconnected")
        refresh()
    }
    private val permissionResult = Shizuku.OnRequestPermissionResultListener { code, result ->
        if (code == REQUEST) {
            Log.i("PetitPad", "Shizuku permission result=$result")
            refresh()
        }
    }

    fun start() {
        Shizuku.addBinderReceivedListenerSticky(binderReceived, handler)
        Shizuku.addBinderDeadListener(binderDead, handler)
        Shizuku.addRequestPermissionResultListener(permissionResult, handler)
        refresh()
    }

    fun stop() {
        Shizuku.removeBinderReceivedListener(binderReceived)
        Shizuku.removeBinderDeadListener(binderDead)
        Shizuku.removeRequestPermissionResultListener(permissionResult)
    }

    fun refresh() {
        val installed = try {
            context.packageManager.getPackageInfo("moe.shizuku.privileged.api", PackageManager.PackageInfoFlags.of(0))
            true
        } catch (_: PackageManager.NameNotFoundException) {
            false
        }
        val base = ShizukuStatus(installed = installed, running = Shizuku.pingBinder())
        status.value = if (!base.running) base else try {
            if (Shizuku.isPreV11()) {
                base.copy(detail = "需要 Shizuku v11 或更新版本")
            } else if (!authorizedNow()) {
                base.copy(detail = "请授予 PetitPad 访问权限")
            } else {
                base.copy(
                    authorized = true, uid = Shizuku.getUid(), version = Shizuku.getVersion(),
                    injectEvents = Shizuku.checkRemotePermission("android.permission.INJECT_EVENTS") ==
                        PackageManager.PERMISSION_GRANTED,
                    monitorInput = Shizuku.checkRemotePermission("android.permission.MONITOR_INPUT") ==
                        PackageManager.PERMISSION_GRANTED,
                )
            }
        } catch (error: RemoteException) {
            Log.w("PetitPad", "Shizuku authorization query failed", error)
            base.copy(running = Shizuku.pingBinder(), detail = "授权查询失败 · ${error.javaClass.simpleName}")
        } catch (error: RuntimeException) {
            Log.w("PetitPad", "Shizuku Binder probe failed", error)
            base.copy(running = Shizuku.pingBinder(), detail = "Binder 查询失败 · ${error.javaClass.simpleName}")
        }
    }

    private fun authorizedNow(): Boolean {
        // The SDK helper caches a granted result. Query the published AIDL to detect revocation.
        val server = IShizukuService.Stub.asInterface(Shizuku.getBinder()) ?: return false
        return server.checkSelfPermission()
    }

    fun requestPermission() {
        refresh()
        if (!status.value.running || status.value.authorized) return
        try {
            if (Shizuku.isPreV11()) return
            if (Shizuku.shouldShowRequestPermissionRationale()) {
                status.value = status.value.copy(detail = "请在 Shizuku 的授权应用页面检查授权")
            } else {
                Shizuku.requestPermission(REQUEST)
            }
        } catch (error: RuntimeException) {
            Log.w("PetitPad", "Shizuku permission request failed", error)
            refresh()
            status.value = status.value.copy(detail = "授权请求失败 · ${error.javaClass.simpleName}")
        }
    }

    private companion object { const val REQUEST = 102 }
}
