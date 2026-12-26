package io.petitpad.poc.privilege

import android.content.ComponentName
import android.content.Context
import android.content.ServiceConnection
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.util.Log
import androidx.compose.runtime.mutableStateOf
import io.petitpad.poc.backend.ShizukuProbe
import rikka.shizuku.Shizuku

class ShizukuManager(context: Context, private val probe: ShizukuProbe, inspectOnly: Boolean = false) {
    private val args = Shizuku.UserServiceArgs(ComponentName(context, ShizukuUserService::class.java))
        .tag(if (inspectOnly) "pad_inspect" else "pad_input")
        .processNameSuffix(if (inspectOnly) "pad_inspect" else "pad_input").daemon(false).version(13)
    private val handler = Handler(Looper.getMainLooper())
    private var connection: Connection? = null
    var connected: ((IInputSession) -> Unit)? = null
    var released: ((Int) -> Unit)? = null
    var stopped: (() -> Unit)? = null
    private var remote: IInputSession? = null
    val detail = mutableStateOf("等待验证")
    val ready = mutableStateOf(false)
    private val dead = Shizuku.OnBinderDeadListener { disconnect("Shizuku 已断开，请重新启动后连接") }
    private val timeout = Runnable { disconnect("UserService 连接超时，请重试") }
    private val poll = object : Runnable {
        override fun run() {
            val reason = unavailable()
            if (reason != null) disconnect(reason)
            else if (remote?.asBinder()?.isBinderAlive == false) disconnect("UserService 已退出")
            else if (connection != null) handler.postDelayed(this, 1000)
        }
    }

    private fun unavailable(): String? {
        probe.refresh()
        val status = probe.status.value
        return when {
            !status.running -> "请先启动 Shizuku"
            !status.authorized -> status.detail.ifEmpty { "需要重新授权" }
            (status.version ?: 0) < 13 -> "需要 Shizuku 13 或更新版本"
            status.uid != 2000 -> "请使用 Shizuku ADB 模式"
            status.injectEvents != true -> "Shizuku 缺少 INJECT_EVENTS"
            else -> null
        }
    }

    fun connect() {
        if (connection != null) return
        unavailable()?.let { report(it); stopped?.invoke(); return }
        val pending = Connection()
        connection = pending
        report("正在连接输入服务")
        Shizuku.addBinderDeadListener(dead, handler)
        handler.postDelayed(timeout, 8000)
        handler.postDelayed(poll, 1000)
        try {
            Shizuku.bindUserService(args, pending)
        } catch (e: Exception) {
            disconnect("无法绑定 · ${e.javaClass.simpleName}")
        }
    }

    private inner class Connection : ServiceConnection, IBinder.DeathRecipient {
        override fun onServiceConnected(name: ComponentName, binder: IBinder) {
            if (connection !== this) return
            handler.removeCallbacks(timeout)
            try {
                binder.linkToDeath(this, 0)
                val session = IInputSession.Stub.asInterface(binder)
                remote = session
                val info = session.inspect()
                val uid = info.getInt("uid", -1)
                val failure = unavailable() ?: PermissionChecker.failure(uid, info.getBoolean("permission"),
                    info.getBoolean("input"), info.getString("error"))
                if (failure != null) return disconnect(failure)
                ready.value = true
                report("UserService UID $uid · PID ${info.getInt("pid")} · INJECT_EVENTS 已授予 · IInputManager 可用")
                connected?.invoke(session)
            } catch (e: Exception) {
                disconnect("验证失败 · ${e.message ?: e.javaClass.simpleName}")
            }
        }

        override fun binderDied() {
            handler.post { if (connection === this) disconnect("UserService 已断开，请重新连接") }
        }

        override fun onServiceDisconnected(name: ComponentName) = binderDied()
    }

    fun disconnect(reason: String = "已断开输入服务") {
        val old = connection ?: return
        connection = null
        ready.value = false
        handler.removeCallbacks(timeout)
        handler.removeCallbacks(poll)
        Shizuku.removeBinderDeadListener(dead)
        val session = remote
        remote = null
        runCatching { session?.asBinder()?.unlinkToDeath(old, 0) }
        if (session != null) {
            val result = runCatching { session.releaseAll() }
                .getOrDefault(io.petitpad.poc.input.ReleaseStatus.LINK_LOST)
            released?.invoke(result)
        }
        if (Shizuku.pingBinder()) runCatching { Shizuku.unbindUserService(args, old, true) }
            .onFailure { Log.w("PadInput", "unbind failed", it) }
        report(reason)
        stopped?.invoke()
    }

    private fun report(message: String) {
        detail.value = message
        Log.i("PadInput", message)
    }
}
