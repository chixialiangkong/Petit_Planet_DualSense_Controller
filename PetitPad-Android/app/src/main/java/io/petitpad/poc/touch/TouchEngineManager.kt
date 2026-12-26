package io.petitpad.poc.touch

import android.content.Context
import android.os.Build
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

enum class EnginePreference(val title: String, val subtitle: String) {
    AUTO("自动选择", "优先使用无障碍引擎，无法使用时检查无线调试"),
    ACCESSIBILITY("无障碍模式（推荐）", "Android 14+ 无需开发者选项、无线调试或 Shizuku"),
    WIRELESS_ADB("无线调试模式（兼容）", "通过无线调试或 Shizuku 输出多指触控"),
}

enum class ActiveEngineKind(val title: String) {
    NONE("未运行"),
    ACCESSIBILITY("无障碍引擎"),
    WIRELESS_ADB("无线调试引擎"),
}

data class EngineCapabilitySnapshot(
    val apiLevel: Int,
    val accessibilityServiceConnected: Boolean,
    val accessibilityJoystickCapable: Boolean,
    val accessibilityGestureCapable: Boolean,
    val wirelessAdbReady: Boolean,
    val shizukuReady: Boolean,
    val targetGameForeground: Boolean = false,
) {
    val accessibilityUsable: Boolean
        get() = accessibilityServiceConnected && accessibilityGestureCapable &&
            (apiLevel >= 34 && accessibilityJoystickCapable)

    val wirelessOrShizukuUsable: Boolean
        get() = apiLevel >= 34 && (wirelessAdbReady || shizukuReady)
}

data class EngineResolution(
    val preference: EnginePreference,
    val selectedEngine: ActiveEngineKind,
    val readyToRun: Boolean,
    val guidance: String,
    val needsAccessibilityPermission: Boolean = false,
    val needsWirelessActivation: Boolean = false,
)

data class TouchEngineState(
    val preference: EnginePreference = EnginePreference.AUTO,
    val activeEngine: ActiveEngineKind = ActiveEngineKind.NONE,
    val mappingPaused: Boolean = false,
    val lastResolution: EngineResolution? = null,
    val switchCount: Int = 0,
    val lastError: String = "",
)

/**
 * Unified Dual-Engine Touch Manager (Section 4 & Section 7):
 * - Guarantees STRICT mutual exclusion: Accessibility Engine & Wireless ADB Engine NEVER output simultaneously.
 * - Selects engine based on REAL runtime capabilities (not solely Android API level).
 * - Executes safe 7-step teardown -> initialize -> verify -> resume during engine switches.
 */
class TouchEngineManager(
    initialPreference: EnginePreference = EnginePreference.AUTO,
    private val persistPreference: (EnginePreference) -> Unit = {},
) {
    private val _state = MutableStateFlow(TouchEngineState(preference = initialPreference))
    val state: StateFlow<TouchEngineState> = _state.asStateFlow()

    private val lock = Any()
    private var activeStopHook: (() -> Boolean)? = null

    fun resolve(
        capabilities: EngineCapabilitySnapshot,
        preference: EnginePreference = _state.value.preference,
    ): EngineResolution {
        if (capabilities.apiLevel < 34) {
            return EngineResolution(preference, ActiveEngineKind.NONE, false, "手柄映射需要 Android 14 或更高版本")
        }
        return when (preference) {
            EnginePreference.ACCESSIBILITY -> when {
                !capabilities.accessibilityServiceConnected -> EngineResolution(
                    preference = preference,
                    selectedEngine = ActiveEngineKind.ACCESSIBILITY,
                    readyToRun = false,
                    guidance = "请开启 Petit Planet 无障碍服务，无需开启开发者选项或无线调试。",
                    needsAccessibilityPermission = true,
                )
                !capabilities.accessibilityJoystickCapable -> EngineResolution(
                    preference, ActiveEngineKind.NONE, false,
                    "无障碍服务无法接收摇杆事件，请重新开启服务或切换无线调试。",
                    needsWirelessActivation = !capabilities.wirelessOrShizukuUsable,
                )
                !capabilities.accessibilityGestureCapable -> EngineResolution(
                    preference = preference,
                    selectedEngine = ActiveEngineKind.NONE,
                    readyToRun = false,
                    guidance = "当前无障碍服务缺少手势执行能力，请重新开启无障碍服务或切至无线调试模式。",
                    needsAccessibilityPermission = true,
                )
                else -> EngineResolution(
                    preference = preference,
                    selectedEngine = ActiveEngineKind.ACCESSIBILITY,
                    readyToRun = true,
                    guidance = "Android 14+ 无障碍引擎已就绪（按键、双摇杆与多点连续手势可用）。",
                )
            }

            EnginePreference.WIRELESS_ADB -> if (capabilities.wirelessOrShizukuUsable) {
                EngineResolution(
                    preference = preference,
                    selectedEngine = ActiveEngineKind.WIRELESS_ADB,
                    readyToRun = true,
                    guidance = "无线调试 / 权限服务引擎已就绪。",
                )
            } else {
                EngineResolution(
                    preference = preference,
                    selectedEngine = ActiveEngineKind.WIRELESS_ADB,
                    readyToRun = false,
                    guidance = "请先完成无线调试激活向导（或授权外部 Shizuku）。",
                    needsWirelessActivation = true,
                )
            }

            EnginePreference.AUTO -> when {
                capabilities.accessibilityUsable -> EngineResolution(
                    preference = preference,
                    selectedEngine = ActiveEngineKind.ACCESSIBILITY,
                    readyToRun = true,
                    guidance = "自动选择：已启用 Android 14+ 无障碍引擎。",
                )
                capabilities.wirelessOrShizukuUsable -> EngineResolution(
                    preference = preference,
                    selectedEngine = ActiveEngineKind.WIRELESS_ADB,
                    readyToRun = true,
                    guidance = "自动选择：已检测到无线调试服务就绪；也可开启无障碍服务免调试使用。",
                )
                capabilities.accessibilityServiceConnected -> EngineResolution(
                    preference, ActiveEngineKind.WIRELESS_ADB, false,
                    "无障碍服务缺少摇杆或手势能力，请重新开启服务或激活无线调试。",
                    needsWirelessActivation = true,
                )
                else -> EngineResolution(
                    preference = preference,
                    selectedEngine = ActiveEngineKind.ACCESSIBILITY,
                    readyToRun = false,
                    guidance = "Android 14+ 推荐直接开启无障碍服务，无需电脑或无线调试。",
                    needsAccessibilityPermission = true,
                )
            }
        }
    }

    fun setPreference(
        newPreference: EnginePreference,
        capabilities: EngineCapabilitySnapshot,
    ): EngineResolution = synchronized(lock) {
        persistPreference(newPreference)
        val resolution = resolve(capabilities, newPreference)
        val currentActive = _state.value.activeEngine
        // If an incompatible engine is currently running, strictly tear it down before switching!
        if (currentActive != ActiveEngineKind.NONE && currentActive != resolution.selectedEngine) {
            stopActiveEngineLocked()
        }
        _state.value = _state.value.copy(
            preference = newPreference,
            lastResolution = resolution,
            lastError = if (resolution.readyToRun) "" else resolution.guidance,
        )
        resolution
    }

    /**
     * Executes the strict 7-step mutual-exclusion engine activation / switch:
     * 1. Pause input
     * 2. Release all old contacts & clear stick/key state via [activeStopHook]
     * 3. Stop old engine output
     * 4. Verify new engine capability
     * 5. Initialize new engine via [startNewEngine]
     * 6. Verify startup result
     * 7. Resume mapping (only ONE engine active!)
     */
    fun activateEngine(
        target: ActiveEngineKind,
        capabilities: EngineCapabilitySnapshot,
        startNewEngine: () -> Boolean,
        stopNewEngine: () -> Boolean,
    ): Boolean = synchronized(lock) {
        if (target == ActiveEngineKind.NONE) {
            stopActiveEngineLocked()
            return true
        }
        // Step 1-4: Pause & cleanly release any currently active engine (prevents dual output!)
        _state.value = _state.value.copy(mappingPaused = true)
        stopActiveEngineLocked()

        // Step 5-6: Verify capabilities before starting
        val usable = when (target) {
            ActiveEngineKind.ACCESSIBILITY -> capabilities.accessibilityUsable
            ActiveEngineKind.WIRELESS_ADB -> capabilities.wirelessOrShizukuUsable
            ActiveEngineKind.NONE -> false
        }
        if (!usable) {
            _state.value = _state.value.copy(
                activeEngine = ActiveEngineKind.NONE,
                mappingPaused = false,
                lastError = "${target.title}当前未满足运行条件，请先完成授权或连接验证。",
            )
            return false
        }

        val started = runCatching { startNewEngine() }.getOrDefault(false)
        if (!started) {
            runCatching { stopNewEngine() }
            _state.value = _state.value.copy(
                activeEngine = ActiveEngineKind.NONE,
                mappingPaused = false,
                lastError = "${target.title}初始化失败，已保持安全停止状态。",
            )
            return false
        }

        activeStopHook = stopNewEngine
        _state.value = _state.value.copy(
            activeEngine = target,
            mappingPaused = false,
            switchCount = _state.value.switchCount + 1,
            lastError = "",
        )
        true
    }

    fun stopActiveEngine(reason: String = "") = synchronized(lock) {
        stopActiveEngineLocked()
        if (reason.isNotEmpty()) {
            _state.value = _state.value.copy(lastError = reason)
        }
    }

    fun setPaused(paused: Boolean) = synchronized(lock) {
        _state.value = _state.value.copy(mappingPaused = paused)
    }

    private fun stopActiveEngineLocked() {
        val hook = activeStopHook
        activeStopHook = null
        if (hook != null) {
            runCatching { hook() }
        }
        _state.value = _state.value.copy(activeEngine = ActiveEngineKind.NONE)
    }

}

object TouchEngineRuntime {
    @Volatile
    private var instance: TouchEngineManager? = null

    fun get(context: Context): TouchEngineManager {
        instance?.let { return it }
        return synchronized(this) {
            instance ?: run {
                val app = context.applicationContext
                val prefs = app.getSharedPreferences("petit_engine", Context.MODE_PRIVATE)
                val saved = runCatching {
                    prefs.getString("preference", null)?.let(EnginePreference::valueOf)
                }.getOrNull() ?: EnginePreference.AUTO
                TouchEngineManager(
                    initialPreference = saved,
                    persistPreference = { pref -> prefs.edit().putString("preference", pref.name).apply() },
                ).also { instance = it }
            }
        }
    }

    fun currentApiLevel(): Int = Build.VERSION.SDK_INT
}
