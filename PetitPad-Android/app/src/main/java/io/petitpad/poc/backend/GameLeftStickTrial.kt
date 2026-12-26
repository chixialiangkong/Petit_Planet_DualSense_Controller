package io.petitpad.poc.backend

import android.app.KeyguardManager
import android.content.Context
import android.os.Bundle
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import androidx.compose.runtime.mutableStateOf
import io.petitpad.poc.touch.LeftStickMapping

class GameLeftStickTrial(context: Context, private val reader: ShellSampleProbe) {
    val active = mutableStateOf(false)
    val status = mutableStateOf("")

    private val keyguard = context.getSystemService(KeyguardManager::class.java)
    private val power = context.getSystemService(PowerManager::class.java)
    private var gameSeen = false
    private var neutralSeen = false
    private var geometryReported = false

    fun start() {
        if (active.value || reader.active.value || BackgroundProbe.result.value.active) return
        if (PadProbeService.current.value == null) return
        gameSeen = false
        neutralSeen = false
        geometryReported = false
        active.value = true
        status.value = "等待切到星布谷地探索画面"
        BackgroundProbe.start(GameDisplayCheck.packageName, observeAxes = false, duration = 60_000)
        reader.start(::onReading, ::readerFinished)
    }

    fun stop(reason: String) {
        if (!active.value) return
        readerFinished(reason)
        reader.stop()
    }

    private fun readerFinished(reason: String) {
        if (!active.value) return
        active.value = false
        reader.updateLeftStick(null)
        BackgroundProbe.stop(reason)
        status.value = reason
        Log.i("PetitPad", "Left stick trial ended: $reason")
    }

    private fun onReading(sample: Bundle) {
        if (!active.value || !sample.getBoolean("opened")) return
        if (!BackgroundProbe.result.value.active) {
            stop(BackgroundProbe.result.value.outcome)
            return
        }
        if (!power.isInteractive || keyguard.isKeyguardLocked) {
            stop("已锁屏或熄屏")
            return
        }
        if (!BackgroundProbe.activeForTarget) {
            if (gameSeen) stop("已离开游戏窗口")
            return
        }
        val recent = SystemClock.elapsedRealtime() - sample.getLong("windowCheckedAt") in 0..750
        if (!recent || !sample.getBoolean("calibratedGameFocused")) {
            if (gameSeen) stop("游戏焦点或校准画面已变化")
            else if (!geometryReported) {
                geometryReported = true
                Log.i("PetitPad", "Left stick waiting for the focused 3200x1440 game display")
            }
            return
        }
        if (!gameSeen) {
            gameSeen = true
            status.value = "已进入游戏，先让左摇杆回中"
            Log.i("PetitPad", "Left stick trial active in game at 3200x1440")
        }
        val point = LeftStickMapping.project(sample.getInt("leftX", 128), sample.getInt("leftY", 128))
        if (!neutralSeen) {
            if (point != null) return
            neutralSeen = true
            status.value = "左摇杆映射已就绪"
            Log.i("PetitPad", "Left stick neutral confirmed")
        }
        reader.updateLeftStick(point)
    }

}
