package io.petitpad.poc.local

import android.content.Context
import android.os.Bundle
import android.os.IBinder
import android.util.Base64
import io.github.muntashirakon.adb.AdbStream
import io.petitpad.poc.privilege.IInputSession
import java.io.Closeable
import kotlinx.coroutines.*

internal class LocalSession private constructor(
    private val adb: LocalAdb, stream: AdbStream
) : IInputSession.Stub(), Closeable {
    private val status = Bundle()
    private val reader = stream.openInputStream().bufferedReader()
    private val writer = stream.openOutputStream()

    private val transport = SessionTransport { adb.disconnect() }

    private fun request(message: String? = null): String {
        val timeout = when (message) {
            null -> 8000L
            "release" -> 1500L
            else -> 2500L
        }
        return transport.request(timeout) { exchange(message) }
    }

    private fun exchange(message: String?): String {
        if (message != null) writer.write((message + "\n").toByteArray())
        repeat(12) {
            val line = reader.readLine() ?: error("本机输入服务已退出")
            if (line.startsWith("PP1 ")) {
                if (line == "PP1 NO_PERMISSION") throw UnsupportedOperationException("系统未授权输入权限")
                if (line == "PP1 NO_TARGET") throw UnsupportedOperationException("系统缺少定向输入接口")
                return line.substring(4)
            }
        }
        error("本机输入服务未响应")
    }

    override fun inspect() = Bundle(status)
    override fun open(owner: IBinder, targetUid: Int, targetPackage: String, touchArea: FloatArray) {
        require(targetPackage.matches(Regex("[A-Za-z0-9_.]+")))
        val area = if (touchArea.isEmpty()) "" else touchArea.joinToString(" ", prefix = " ")
        check(request("open $targetUid $targetPackage$area") == "true")
    }
    override fun key(code: Int, down: Boolean, repeating: Boolean) = request("key $code $down $repeating") == "true"
    override fun vector(x: Float, y: Float, active: Boolean) = request("vector $x $y $active") == "true"
    override fun foreground() = request("foreground") == "true"
    override fun prepareGamepad(bindings: IntArray) {
        check(request(bindings.joinToString(" ", prefix = "prepare ")) == "true")
    }
    override fun configureGamepad(configJson: String) {
        val encoded = Base64.encodeToString(configJson.toByteArray(Charsets.UTF_8), Base64.NO_WRAP)
        check(request("cfg $encoded") == "true")
    }
    override fun gamepadReady() = request("ready") == "true"
    override fun startGamepad(width: Int, height: Int) = request("pad $width $height") == "true"
    override fun startConfiguredGamepad(left: Float, top: Float, width: Float, height: Float, rotation: Int) =
        request("padrect $left $top $width $height $rotation") == "true"
    override fun gamepadError() = request("error").let { if (it == "-") "" else it }
    override fun menuCursorState(): FloatArray {
        val parts = request("cursor").split(' ')
        return if (parts.size == 3) floatArrayOf(parts[0].toFloat(), parts[1].toFloat(), parts[2].toFloat())
        else floatArrayOf(0f, 0f, 0f)
    }
    override fun updateGamepadRect(left: Float, top: Float, width: Float, height: Float, rotation: Int) =
        request("rect $left $top $width $height $rotation") == "true"
    override fun updateGamepadConfig(configJson: String): Boolean {
        val encoded = Base64.encodeToString(configJson.toByteArray(Charsets.UTF_8), Base64.NO_WRAP)
        return request("reconfig $encoded") == "true"
    }
    override fun runtimeTelemetry() = request("telemetry").let { if (it == "-") "" else it }
    override fun setGamepadPaused(paused: Boolean) = request("pause $paused") == "true"
    override fun releaseAll() = request("release").toInt()
    override fun destroy() = close()
    override fun close() = transport.close()

    companion object {
        suspend fun connect(context: Context, port: Int): LocalSession {
            require(port in 1024..65535)
            val path = context.applicationInfo.sourceDir
            require(path.matches(Regex("/[A-Za-z0-9_./~=+-]+\\.apk")))
            val client = withContext(Dispatchers.IO) { LocalAdb.create() }
            var session: LocalSession? = null
            try {
                withTimeout(12000) {
                    runInterruptible(Dispatchers.IO) {
                        check(client.connect(LocalAdb.HOST, port))
                        val stream = client.openStream("exec:CLASSPATH='$path' /system/bin/app_process / io.petitpad.poc.local.LocalInputMain")
                        val result = LocalSession(client, stream)
                        session = result
                        val status = result.request().split(" ")
                        check(status.size == 4 && status[0] == "READY")
                        result.status.apply {
                            putInt("uid", status[1].toInt())
                            putBoolean("permission", status[2].toBooleanStrict())
                            putBoolean("input", status[3].toBooleanStrict())
                            check(getInt("uid") == 2000 && getBoolean("permission") && getBoolean("input"))
                        }
                    }
                }
                return checkNotNull(session)
            } catch (e: Throwable) {
                session?.close() ?: kotlin.concurrent.thread(isDaemon = true) { runCatching { client.disconnect() } }
                throw (e.cause as? UnsupportedOperationException ?: e)
            }
        }
    }
}
