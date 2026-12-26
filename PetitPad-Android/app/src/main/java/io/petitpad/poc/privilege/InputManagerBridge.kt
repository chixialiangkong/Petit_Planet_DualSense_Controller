package io.petitpad.poc.privilege

import android.os.IBinder
import android.os.SystemClock
import android.view.InputEvent
import android.view.MotionEvent
import java.lang.reflect.InvocationTargetException
import java.lang.reflect.Method

/**
 * Loaded only inside the UID 2000 shell process.
 * Follows scrcpy InputManager.java & JoynCon InputInjector.kt best practices:
 * - Resolves platform IInputManager$Stub reflectively (no ROM-specific transaction IDs)
 * - Explicitly sets displayId on every MotionEvent via InputEvent.setDisplayId(int)
 * - Uses non-blocking INJECT_INPUT_EVENT_MODE_ASYNC (0) for high-frequency touch streams
 * - Keeps strict target-foreground gating before any fallback to injectInputEvent
 */
internal class InputManagerBridge {
    private val binder = Class.forName("android.os.ServiceManager")
        .getMethod("getService", String::class.java).invoke(null, "input") as? IBinder
        ?: error("系统 input 服务不可用")
    private val api = Class.forName("android.hardware.input.IInputManager")
    private val manager = Class.forName(api.name + "\$Stub")
        .getMethod("asInterface", IBinder::class.java).invoke(null, binder)
    private val inject = api.getMethod("injectInputEvent", InputEvent::class.java, Integer.TYPE)

    private val targeted: Method? by lazy {
        runCatching {
            api.getMethod("injectInputEventToTarget", InputEvent::class.java, Integer.TYPE, Integer.TYPE)
        }.getOrNull()
    }

    private val setDisplayIdMethod: Method? by lazy {
        runCatching { InputEvent::class.java.getMethod("setDisplayId", Integer.TYPE) }.getOrNull()
    }

    fun applyDisplayId(event: InputEvent, displayId: Int = 0) {
        val method = setDisplayIdMethod ?: return
        runCatching { method.invoke(event, displayId) }
    }

    fun send(event: InputEvent, uid: Int): Boolean {
        require(uid >= 10000)
        applyDisplayId(event, 0)
        val t = targeted
        if (t != null) {
            return t.invoke(manager, event, MODE_WAIT_FOR_RESULT, uid) == true
        }
        return inject.invoke(manager, event, MODE_WAIT_FOR_RESULT) == true
    }

    @Volatile private var targetedTouchFailures: Int = 0
    @Volatile private var skipTargetedTouchUntilMs: Long = 0L

    fun resetTouchFallback() {
        targetedTouchFailures = 0
        skipTargetedTouchUntilMs = 0L
    }

    /**
     * Low-latency async MotionEvent injection for gamepad-to-touch mapping.
     * 1) Always sets displayId = 0 (or target displayId) per scrcpy InputManager.java.
     * 2) Prefers targeted async injection to targetUid.
     * 3) On OEM ROMs (e.g. Flyme Game Mode / gesture insets) where UID-targeted touch is rejected
     *    while the target game is confirmed foreground, safely falls back to async injectInputEvent
     *    and caches the fallback briefly after consecutive rejections to halve per-frame Binder IPC.
     */
    fun sendTouch(
        event: MotionEvent,
        uid: Int,
        targetPackage: String,
        displayId: Int = 0,
        foregroundVerified: Boolean = false,
    ): Boolean {
        require(uid >= 10000)
        applyDisplayId(event, displayId)
        val t = targeted
        val nowMs = SystemClock.uptimeMillis()
        if (t != null && nowMs >= skipTargetedTouchUntilMs) {
            try {
                if (t.invoke(manager, event, MODE_ASYNC, uid) == true) {
                    targetedTouchFailures = 0
                    skipTargetedTouchUntilMs = 0L
                    return true
                }
            } catch (e: InvocationTargetException) {
                if (e.cause !is IllegalArgumentException) throw e
            }
            targetedTouchFailures++
        }
        // Only fall back to non-targeted async injection when target game is confirmed foreground.
        // Callers that already verified target foreground within <=80ms pass foregroundVerified=true
        // to avoid spawning dumpsys on high-frequency MotionEvent frames.
        if (!foregroundVerified && !foreground(targetPackage)) return false
        val ok = inject.invoke(manager, event, MODE_ASYNC) == true
        if (ok && t != null && targetedTouchFailures >= TARGETED_TOUCH_FAILURE_THRESHOLD) {
            skipTargetedTouchUntilMs = nowMs + TARGETED_TOUCH_RETRY_COOLDOWN_MS
        }
        return ok
    }

    // API 36 validates every touched window for UID-targeted injection, including the
    // physical finger on the overlay. Check foreground ownership for live touch instead.
    private val activityTasks by lazy {
        val type = Class.forName("android.app.ActivityTaskManager")
        val instance = type.getMethod("getInstance").invoke(null)
        val method = type.getMethod("getTasks", Integer.TYPE)
        return@lazy { -> (method.invoke(instance, 1) as List<*>).firstOrNull() as? android.app.ActivityManager.RunningTaskInfo }
    }

    fun foreground(target: String): Boolean {
        val topPkg = activityTasks()?.topActivity?.packageName
        if (topPkg == target) return true
        if (!topPkg.isNullOrBlank()) return false
        val dumpsysPkg = queryDumpsysFocusedPackage()
        return dumpsysPkg == target
    }

    private fun queryDumpsysFocusedPackage(): String? = runCatching {
        val proc = ProcessBuilder("/system/bin/dumpsys", "window", "windows")
            .redirectErrorStream(true)
            .start()
        val out = proc.inputStream.bufferedReader().use { reader ->
            buildString {
                reader.lineSequence().forEach { line ->
                    if ("mCurrentFocus=" in line || "mFocusedApp=" in line) {
                        appendLine(line)
                    }
                }
            }
        }
        proc.destroy()
        io.petitpad.poc.backend.UsageStatsHelper.parseDumpsysFocusedPackage(out)
    }.getOrNull()

    // TaskInfo hides these fields in the SDK. Missing geometry disables mixed input only.
    private val windowInfo by lazy {
        val task = Class.forName("android.app.TaskInfo")
        val config = task.getField("configuration")
        val display = task.getField("displayId")
        val window = android.content.res.Configuration::class.java.getField("windowConfiguration")
        val mode = window.type.getMethod("getWindowingMode")
        val bounds = window.type.getMethod("getBounds")
        val rotation = window.type.getMethod("getRotation")
        val compat = task.fields.firstOrNull { it.name == "appCompatTaskInfo" }
        val flags = (compat?.type ?: task).fields.filter { it.name in setOf(
            "topActivityInSizeCompat", "isTopActivityInSizeCompat", "isTopActivityLetterboxed") }
        return@lazy { current: android.app.ActivityManager.RunningTaskInfo, width: Int, height: Int ->
            val wc = window.get(config.get(current))
            val area = bounds.invoke(wc) as android.graphics.Rect
            val boxed = flags.any { it.getBoolean(compat?.get(current) ?: current) }
            PadWindow.check(current.taskId, display.getInt(current), mode.invoke(wc) as Int,
                rotation.invoke(wc) as Int, boxed, area.left, area.top, area.right, area.bottom, width, height)
        }
    }

    fun padWindow(target: String, width: Int, height: Int): PadWindow? {
        val task = activityTasks() ?: return null
        if (task.topActivity?.packageName != target) return null
        return windowInfo(task, width, height)
    }

    fun liveTouch(event: MotionEvent, uid: Int, target: String): Boolean {
        val task = activityTasks() ?: return false
        if (task.topActivity?.packageName != target || (target == "io.petitpad.receiver" &&
            task.topActivity?.className != "$target.TouchTestActivity")) return false
        check(uid >= 10000)
        applyDisplayId(event, 0)
        return inject.invoke(manager, event, MODE_ASYNC) == true
    }

    fun verify() {
        check(binder.pingBinder() && binder.interfaceDescriptor == api.name && api.isInstance(manager))
        check(inject.returnType == java.lang.Boolean.TYPE)
        targeted?.let { check(it.returnType == java.lang.Boolean.TYPE) { "定向输入接口签名不兼容" } }
    }

    companion object {
        const val MODE_ASYNC = 0
        const val MODE_WAIT_FOR_RESULT = 1
        private const val TARGETED_TOUCH_FAILURE_THRESHOLD = 3
        private const val TARGETED_TOUCH_RETRY_COOLDOWN_MS = 5_000L
    }
}
