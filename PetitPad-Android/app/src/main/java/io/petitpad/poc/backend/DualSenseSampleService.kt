package io.petitpad.poc.backend

import android.os.Bundle
import android.os.Process
import android.os.SystemClock
import io.petitpad.poc.touch.LeftStickMapping
import java.io.IOException
import java.util.Timer
import java.util.TimerTask
import kotlin.concurrent.thread
import kotlin.system.exitProcess

/** Runs in Shizuku's shell UserService process. */
class DualSenseSampleService : IDualSenseSample.Stub() {
    private val timer = Timer("DualSenseDeadline", true)
    private val touchTimer = Timer("DualSenseTouch", true)
    private var capture = Capture("尚未运行", false, trackGameWindow = false)

    @Synchronized
    override fun start(trackGameWindow: Boolean) {
        if (capture.snapshot().getBoolean("active")) return
        val run = Capture("定位蓝牙 DualSense", true, trackGameWindow)
        capture = run
        if (Process.myUid() != 2000) {
            run.finish("此实验需要 Shizuku ADB shell UID 2000")
            return
        }
        val deadline = object : TimerTask() {
            override fun run() = run.finish("60 秒采样结束")
        }
        timer.schedule(deadline, 60_000)
        val windowCheck = if (trackGameWindow) object : TimerTask() {
            override fun run() {
                run.checkGameWindow()
            }
        } else null
        if (windowCheck != null) timer.schedule(windowCheck, 0, 250)
        val touchTick = if (trackGameWindow) object : TimerTask() {
            override fun run() = run.tickTouch()
        } else null
        if (touchTick != null) touchTimer.schedule(touchTick, 0, 35)
        thread(name = "DualSenseSample", isDaemon = true) {
            try {
                sample(run)
            } catch (error: IOException) {
                run.finish("读取失败 · ${error.javaClass.simpleName}")
            } finally {
                deadline.cancel()
                windowCheck?.cancel()
                touchTick?.cancel()
                run.finish("系统事件读取已结束")
            }
        }
    }

    @Synchronized
    override fun snapshot(): Bundle = capture.snapshot()

    @Synchronized
    override fun stop() = capture.finish("采样已停止")

    @Synchronized
    override fun leftStick(x: Int, y: Int, pressed: Boolean) {
        capture.setTouchTarget(x, y, pressed)
    }

    override fun destroy() {
        stop()
        timer.cancel()
        touchTimer.cancel()
        exitProcess(0)
    }

    private fun sample(run: Capture) {
        // Inspect device metadata, then verify the identity again on the descriptor that emits samples.
        val discovery = run.launch("-i") ?: return
        val node = discovery.inputStream.bufferedReader().use(DualSenseIdentity::discover)
        discovery.destroy()
        if (node == null) {
            run.finish("未找到可读的蓝牙 DualSense")
            return
        }
        val source = run.launch("-v15", "-lt", node) ?: return
        val live = DualSenseIdentity()
        var verified = false
        source.inputStream.bufferedReader().useLines { lines ->
            for (line in lines) {
                if (!verified) {
                    live.put(line)
                    if (live.matches() && live.node == node) {
                        verified = true
                        run.opened()
                    } else if (line.startsWith("[") || line.trimStart().startsWith("name:")) {
                        run.finish("设备身份复核失败")
                        return
                    }
                    continue
                }
                val match = EVENT.find(line) ?: continue
                val (type, code, value) = match.destructured
                if ((type == "KEY" && code in BUTTONS) || (type == "ABS" && code in AXES)) {
                    run.record(type, code, value)
                }
            }
        }
        run.finish(if (verified) "手柄事件流已关闭" else "无法打开手柄事件流")
    }

    private class Capture(private var detail: String, private var active: Boolean, trackGameWindow: Boolean) {
        private var worker: java.lang.Process? = null
        private var opened = false
        private val keys = linkedSetOf<String>()
        private val axes = linkedMapOf<String, IntRange>()
        private var keyCount = 0
        private var axisCount = 0
        private var leftX = 128
        private var leftY = 128
        private var last = ""
        private var gameFocused = false
        private var checkedAt = 0L
        private val contact = if (trackGameWindow) ShellLeftStickContact() else null
        private var requested: ShellLeftStickContact.Position? = null

        @Synchronized
        fun setTouchTarget(x: Int, y: Int, pressed: Boolean) {
            if (!active || contact == null) return
            val center = LeftStickMapping.center()
            val dx = x - center.x
            val dy = y - center.y
            requested = if (pressed && dx * dx + dy * dy <= 150 * 150) {
                ShellLeftStickContact.Position(x, y)
            } else null
        }

        fun tickTouch() {
            val device = contact ?: return
            val point = synchronized(this) {
                requested.takeIf { active && gameFocused && SystemClock.elapsedRealtime() - checkedAt in 0..750 }
            }
            if (!device.update(point)) finish("系统触控命令出错，验证已停止")
        }

        fun checkGameWindow() {
            val checked = try {
                val command = ProcessBuilder("/system/bin/dumpsys", "-t", "1", "window", "displays").start()
                val match = command.inputStream.bufferedReader().useLines(GameDisplayCheck::calibratedGameInFocus)
                command.destroy()
                match
            } catch (error: IOException) {
                android.util.Log.w("PetitPad", "Could not query the active game display", error)
                false
            }
            synchronized(this) {
                if (!active) return
                gameFocused = checked
                checkedAt = SystemClock.elapsedRealtime()
            }
        }

        @Synchronized
        fun launch(vararg arguments: String): java.lang.Process? {
            if (!active) return null
            return ProcessBuilder("/system/bin/getevent", *arguments).redirectErrorStream(true).start()
                .also { worker = it }
        }

        @Synchronized
        fun opened() {
            if (!active) return
            opened = true
            detail = "已打开蓝牙 DualSense，正在采样"
        }

        @Synchronized
        fun record(type: String, code: String, value: String) {
            if (!active) return
            if (type == "KEY") {
                if (value !in KEY_STATES) return
                last = "$code $value"
                keys += code
                keyCount++
            } else {
                val sample = value.toUIntOrNull(16)?.toInt() ?: return
                if (code == "ABS_X") leftX = sample
                if (code == "ABS_Y") leftY = sample
                val previous = axes[code] ?: (sample..sample)
                axes[code] = minOf(sample, previous.first)..maxOf(sample, previous.last)
                last = "$code $sample"
                axisCount++
            }
        }

        @Synchronized
        fun finish(reason: String) {
            if (!active) return
            active = false
            detail = reason
            worker?.destroy()
            worker = null
            contact?.close()
        }

        @Synchronized
        fun snapshot(): Bundle = Bundle().apply {
            putBoolean("active", active)
            putBoolean("opened", opened)
            putInt("uid", Process.myUid())
            putInt("keys", keyCount)
            putInt("motions", axisCount)
            putInt("leftX", leftX)
            putInt("leftY", leftY)
            putString("keyCodes", keys.joinToString())
            putString("axes", axes.entries.joinToString { (axis, range) -> "$axis ${range.first}..${range.last}" })
            putString("last", last)
            putString("detail", detail)
            putBoolean("calibratedGameFocused", gameFocused)
            putLong("windowCheckedAt", checkedAt)
        }
    }

    private companion object {
        val EVENT = Regex("\\bEV_(KEY|ABS)\\s+(\\w+)\\s+(\\w+)")
        val KEY_STATES = setOf("UP", "DOWN", "REPEAT")
        val AXES = setOf("ABS_X", "ABS_Y", "ABS_RX", "ABS_RY", "ABS_Z", "ABS_RZ", "ABS_HAT0X", "ABS_HAT0Y")
        val BUTTONS = setOf(
            "BTN_GAMEPAD", "BTN_SOUTH", "BTN_EAST", "BTN_WEST", "BTN_NORTH",
            "BTN_TL", "BTN_TR", "BTN_TL2", "BTN_TR2", "BTN_THUMBL", "BTN_THUMBR",
            "BTN_SELECT", "BTN_START", "BTN_MODE",
        )
    }
}
