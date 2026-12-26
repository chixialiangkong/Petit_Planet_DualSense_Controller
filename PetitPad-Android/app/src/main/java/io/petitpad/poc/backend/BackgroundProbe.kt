package io.petitpad.poc.backend

import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import androidx.compose.runtime.mutableStateOf

data class BackgroundResult(
    val target: String = "",
    val observeAxes: Boolean = false,
    val deadline: Long = 0,
    val active: Boolean = false,
    val targetSeen: Boolean = false,
    val keys: Int = 0,
    val motions: Int = 0,
    val lastKey: String = "",
    val lastMotion: String = "",
    val outcome: String = "尚未运行",
)

object BackgroundProbe {
    private val handler = Handler(Looper.getMainLooper())
    val result = mutableStateOf(BackgroundResult())
    private var windowPackage: String? = null
    private var activityVisible = false
    private var durationMillis = 30_000L
    private val expire = Runnable { stop("${durationMillis / 1000} 秒实验结束") }

    val activeForTarget: Boolean
        get() = result.value.let {
            it.active && SystemClock.elapsedRealtime() < it.deadline &&
                !activityVisible && windowPackage == it.target
        }

    fun start(target: String, observeAxes: Boolean, duration: Long = 30_000) {
        handler.removeCallbacks(expire)
        durationMillis = duration
        windowPackage = null
        result.value = BackgroundResult(target = target, observeAxes = observeAxes,
            deadline = SystemClock.elapsedRealtime() + duration, active = true, outcome = "等待目标应用")
        handler.postDelayed(expire, duration)
        Log.i("PetitPad", "Background probe armed target=$target axes=$observeAxes")
        update()
    }

    fun stop(reason: String) {
        val current = result.value
        if (!current.active) return
        handler.removeCallbacks(expire)
        result.value = current.copy(active = false, outcome = reason)
        Log.i("PetitPad", "Background probe stopped targetSeen=${current.targetSeen} " +
            "keys=${current.keys} motions=${current.motions} reason=$reason")
        PadProbeService.current.value?.updateObservationSources()
    }

    fun visibility(visible: Boolean) {
        activityVisible = visible
        update()
    }

    fun observeWindow(packageName: String?) {
        if (!result.value.active) return
        windowPackage = packageName
        update()
    }

    fun recordKey(sample: String) {
        if (!activeForTarget) return
        val current = result.value
        if (current.keys == 0) Log.i("PetitPad", "First background key $sample")
        result.value = current.copy(keys = current.keys + 1, lastKey = sample)
    }

    fun recordMotion(sample: String) {
        if (!activeForTarget) return
        val current = result.value
        if (current.motions == 0) Log.i("PetitPad", "First background motion $sample")
        result.value = current.copy(motions = current.motions + 1, lastMotion = sample)
    }

    private fun update() {
        val current = result.value
        if (activeForTarget && !current.targetSeen) {
            result.value = current.copy(targetSeen = true, outcome = "已观察到目标窗口事件")
            Log.i("PetitPad", "Observed target window while activity stopped")
        }
        PadProbeService.current.value?.updateObservationSources()
    }
}
