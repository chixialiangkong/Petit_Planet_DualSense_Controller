package io.petitpad.poc.backend

import android.content.ComponentName
import android.content.Context
import android.content.ServiceConnection
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.RemoteException
import android.util.Log
import androidx.compose.runtime.mutableStateOf
import io.petitpad.poc.touch.Point
import rikka.shizuku.Shizuku
import kotlin.math.roundToInt

class ShellSampleProbe(context: Context) : ServiceConnection {
    val active = mutableStateOf(false)
    val detail = mutableStateOf("")
    val reading = mutableStateOf<Bundle?>(null)

    private val handler = Handler(Looper.getMainLooper())
    private val args = Shizuku.UserServiceArgs(ComponentName(context, DualSenseSampleService::class.java))
        .processNameSuffix("pad_sample").version(4).daemon(false)
    private var service: IDualSenseSample? = null
    private var bound = false
    private var onReading: ((Bundle) -> Unit)? = null
    private var onFinished: ((String) -> Unit)? = null
    private val connectTimeout = Runnable { complete("等待 Shizuku UserService 超时") }
    private val poll = object : Runnable {
        override fun run() {
            val remote = service ?: return
            try {
                val value = remote.snapshot()
                val old = reading.value
                if (value.getInt("keys") > 0 && (old?.getInt("keys") ?: 0) == 0) {
                    Log.i("PetitPad", "Shell sample first buttons=${value.getString("keyCodes")}")
                }
                if (value.getInt("motions") > 0 && (old?.getInt("motions") ?: 0) == 0) {
                    Log.i("PetitPad", "Shell sample first axes=${value.getString("axes")}")
                }
                reading.value = value
                detail.value = value.getString("detail").orEmpty()
                if (value.getBoolean("active")) {
                    onReading?.invoke(value)
                    if (bound) handler.postDelayed(this, if (onReading == null) 350 else 35)
                } else {
                    Log.i("PetitPad", "Shell sample finished uid=${value.getInt("uid")} " +
                        "opened=${value.getBoolean("opened")} keys=${value.getInt("keys")} " +
                        "motions=${value.getInt("motions")} axes=${value.getString("axes")} " +
                        "buttons=${value.getString("keyCodes")}")
                    complete(detail.value)
                }
            } catch (error: RemoteException) {
                failed("读取 UserService 计数失败", error)
            }
        }
    }

    fun start() = start(null, null)

    fun start(onReading: ((Bundle) -> Unit)?, onFinished: ((String) -> Unit)?) {
        if (bound) return
        this.onReading = onReading
        this.onFinished = onFinished
        reading.value = null
        detail.value = "正在绑定 Shizuku UserService"
        active.value = true
        bound = true
        try {
            Shizuku.bindUserService(args, this)
            handler.postDelayed(connectTimeout, 8000)
        } catch (error: RuntimeException) {
            failed("无法绑定 Shizuku UserService", error)
        }
    }

    override fun onServiceConnected(name: ComponentName, binder: IBinder) {
        if (!bound) return
        handler.removeCallbacks(connectTimeout)
        val remote = IDualSenseSample.Stub.asInterface(binder)
        service = remote
        try {
            remote.start(onReading != null)
            Log.i("PetitPad", "Shell sample started through Shizuku UserService")
            handler.post(poll)
        } catch (error: RemoteException) {
            failed("无法启动手柄采样", error)
        }
    }

    override fun onServiceDisconnected(name: ComponentName) {
        if (bound) complete("Shizuku UserService 已断开")
    }

    fun stop() {
        try {
            service?.stop()
            service?.snapshot()?.let { reading.value = it }
            if (bound) complete("采样已停止")
        } catch (error: RemoteException) {
            failed("停止时 UserService 已断开", error)
        }
    }

    fun updateLeftStick(point: Point?) {
        try {
            service?.leftStick(point?.x?.roundToInt() ?: 0, point?.y?.roundToInt() ?: 0, point != null)
        } catch (error: RemoteException) {
            failed("更新触点时 UserService 已断开", error)
        }
    }

    private fun failed(message: String, error: Exception) {
        Log.w("PetitPad", message, error)
        complete("$message · ${error.javaClass.simpleName}")
    }

    private fun complete(message: String) {
        handler.removeCallbacks(connectTimeout)
        handler.removeCallbacks(poll)
        detail.value = message
        active.value = false
        service = null
        if (!bound) return
        bound = false
        val finished = onFinished
        onReading = null
        onFinished = null
        try {
            Shizuku.unbindUserService(args, this, true)
        } catch (error: RuntimeException) {
            Log.w("PetitPad", "UserService unbind failed", error)
        }
        finished?.invoke(message)
    }
}
