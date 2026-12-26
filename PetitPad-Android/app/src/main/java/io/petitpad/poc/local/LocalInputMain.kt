package io.petitpad.poc.local

import android.content.Context
import android.os.*
import android.os.Process
import android.util.Base64
import io.petitpad.poc.privilege.ShizukuUserService
import java.io.*
import kotlin.concurrent.thread
import kotlin.system.exitProcess

/** One authenticated stream. No listening socket, exported binder or free-form commands. */
object LocalInputMain {
    @Volatile private var heartbeat = 0L

    @JvmStatic fun main(args: Array<String>) {
        check(Process.myUid() == 2000)
        @Suppress("DEPRECATION")
        Looper.prepareMainLooper()
        val activity = Class.forName("android.app.ActivityThread")
        val system = activity.getMethod("systemMain").invoke(null)
        val context = activity.getMethod("getSystemContext").invoke(system) as Context
        val service = ShizukuUserService(context)
        val info = service.inspect()
        if (!info.getBoolean("input")) {
            val failure = if (info.getBoolean("permission")) "NO_TARGET" else "NO_PERMISSION"
            PrintWriter(FileOutputStream(FileDescriptor.out), true).println("PP1 $failure")
            exitProcess(1)
        }
        val owner = Binder()
        val reader = FileInputStream(FileDescriptor.`in`).bufferedReader()
        val output = PrintWriter(FileOutputStream(FileDescriptor.out), true)
        fun respond(value: Any) = output.println("PP1 $value")
        heartbeat = SystemClock.elapsedRealtime()
        thread(isDaemon = true, name = "PetitPad-watch") {
            while (SystemClock.elapsedRealtime() - heartbeat < 6000) Thread.sleep(500)
            service.releaseAll()
            exitProcess(0)
        }
        try {
            respond(listOf("READY", info.getInt("uid"), info.getBoolean("permission"), info.getBoolean("input")).joinToString(" "))
            while (true) {
                val line = reader.readLine() ?: break
                if (line.length > 32768 || line == "end") break
                heartbeat = SystemClock.elapsedRealtime()
                val a = line.split(' ')
                when (a[0]) {
                    "open" -> {
                        val uid = a[1].toInt()
                        require(uid >= 10000 && a[2].matches(Regex("[A-Za-z0-9_.]+")))
                        val area = a.drop(3).map { it.toFloat().also { f -> require(f.isFinite()) } }
                        service.open(owner, uid, a[2], area.toFloatArray())
                        respond(true)
                    }
                    "foreground" -> respond(service.foreground())
                    "prepare" -> { service.prepareGamepad(a.drop(1).map(String::toInt).toIntArray()); respond(true) }
                    "cfg" -> {
                        val json = String(Base64.decode(a[1], Base64.DEFAULT), Charsets.UTF_8)
                        service.configureGamepad(json)
                        respond(true)
                    }
                    "ready" -> respond(service.gamepadReady())
                    "pad" -> respond(service.startGamepad(a[1].toInt(), a[2].toInt()))
                    "padrect" -> respond(
                        service.startConfiguredGamepad(
                            a[1].toFloat(), a[2].toFloat(), a[3].toFloat(), a[4].toFloat(), a[5].toInt(),
                        ),
                    )
                    "error" -> respond(service.gamepadError().ifEmpty { "-" })
                    "cursor" -> {
                        val c = service.menuCursorState()
                        respond("${c[0]} ${c[1]} ${c[2]}")
                    }
                    "rect" -> respond(
                        service.updateGamepadRect(
                            a[1].toFloat(), a[2].toFloat(), a[3].toFloat(), a[4].toFloat(), a[5].toInt(),
                        ),
                    )
                    "reconfig" -> {
                        val json = String(Base64.decode(a[1], Base64.DEFAULT), Charsets.UTF_8)
                        respond(service.updateGamepadConfig(json))
                    }
                    "telemetry" -> respond(service.runtimeTelemetry().ifEmpty { "-" })
                    "pause" -> respond(service.setGamepadPaused(a[1].toBooleanStrict()))
                    "key" -> respond(service.key(a[1].toInt(), a[2].toBooleanStrict(), a[3].toBooleanStrict()))
                    "vector" -> respond(service.vector(a[1].toFloat(), a[2].toFloat(), a[3].toBooleanStrict()))
                    "release" -> respond(service.releaseAll())
                    else -> break
                }
            }
        } finally { service.releaseAll() }
        exitProcess(0)
    }
}
