package io.petitpad.poc.backend

import android.app.AppOpsManager
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.Context
import android.os.Handler
import android.os.Process
import java.util.Locale

/**
 * Helper utilities for UsageStatsManager foreground polling and optional `dumpsys window` focus parsing.
 * Silently degrades to `null` when `PACKAGE_USAGE_STATS` is not granted.
 */
object UsageStatsHelper {
    fun hasUsageAccessPermission(context: Context): Boolean = runCatching {
        val appOps = context.getSystemService(AppOpsManager::class.java) ?: return false
        @Suppress("DEPRECATION")
        val mode = appOps.unsafeCheckOpNoThrow(
            AppOpsManager.OPSTR_GET_USAGE_STATS,
            Process.myUid(),
            context.packageName,
        )
        mode == AppOpsManager.MODE_ALLOWED
    }.getOrDefault(false)

    fun queryLatestForegroundPackage(context: Context, lookbackMs: Long = 10_000L): String? {
        if (!hasUsageAccessPermission(context)) return null
        return runCatching {
            val usm = context.getSystemService(UsageStatsManager::class.java) ?: return null
            val end = System.currentTimeMillis()
            val begin = (end - lookbackMs).coerceAtLeast(0L)
            val events = usm.queryEvents(begin, end) ?: return null
            val event = UsageEvents.Event()
            var latestPkg: String? = null
            var latestTs = -1L
            while (events.hasNextEvent()) {
                events.getNextEvent(event)
                val type = event.eventType
                @Suppress("DEPRECATION")
                val isForeground = type == UsageEvents.Event.ACTIVITY_RESUMED ||
                    type == UsageEvents.Event.MOVE_TO_FOREGROUND
                if (isForeground && event.timeStamp >= latestTs && !event.packageName.isNullOrBlank()) {
                    latestTs = event.timeStamp
                    latestPkg = event.packageName
                }
            }
            latestPkg
        }.getOrNull()
    }

    private val CURRENT_FOCUS_REGEX = Regex("mCurrentFocus=Window\\{[^}]*\\s([A-Za-z0-9_.]+)/[^}\\s]+\\}")
    private val FOCUSED_APP_REGEX = Regex("mFocusedApp=ActivityRecord\\{[^}]*\\s([A-Za-z0-9_.]+)/[^}\\s]+")

    fun parseDumpsysFocusedPackage(dumpsysOutput: String): String? {
        CURRENT_FOCUS_REGEX.find(dumpsysOutput)?.groupValues?.getOrNull(1)?.let { return it }
        FOCUSED_APP_REGEX.find(dumpsysOutput)?.groupValues?.getOrNull(1)?.let { return it }
        return null
    }
}

/**
 * Dual-source foreground game monitor (rc7 P0):
 * 1) Fast path: Accessibility window events (`TYPE_WINDOW_STATE_CHANGED` / `TYPE_WINDOWS_CHANGED`).
 * 2) Periodic fallback verification (default 1000ms): `UsageStatsManager.queryEvents()`
 *    (with optional `dumpsys window` focused-window supplement for Wireless ADB / Shizuku).
 * 3) Filters transient system packages (`com.android.systemui`, common IMEs) so volume bars,
 *    notification shade, or soft keyboards never cause false focus-loss dropouts.
 */
class ForegroundGameMonitor(
    initialTargetPackage: String = "",
    val pollIntervalMs: Long = DEFAULT_POLL_INTERVAL_MS,
    private val transientPackages: Set<String> = DEFAULT_TRANSIENT_PACKAGES,
    private val queryUsageStatsForegroundPackage: () -> String? = { null },
    private val queryShellFocusedPackage: (() -> String?)? = null,
    private val onTargetStateChanged: (isTargetGame: Boolean, observedPackage: String?) -> Unit = { _, _ -> },
) {
    init {
        require(pollIntervalMs in 800L..1_200L) { "pollIntervalMs must be within 800..1200ms" }
    }

    @Volatile
    private var targetPackage: String = initialTargetPackage

    @Volatile
    private var targetActive: Boolean = false

    @Volatile
    private var lastObservedPackage: String? = null

    private var pollingActive = false
    private var pollHandler: Handler? = null

    private val pollRunnable = object : Runnable {
        override fun run() {
            if (!pollingActive) return
            pollFallback()
            if (pollingActive) {
                pollHandler?.postDelayed(this, pollIntervalMs)
            }
        }
    }

    fun isGameActive(): Boolean = targetActive

    fun currentTargetPackage(): String = targetPackage

    fun lastObservedPackage(): String? = lastObservedPackage

    fun isTransientPackage(packageName: String?): Boolean {
        if (packageName.isNullOrBlank()) return true
        if (packageName in transientPackages) return true
        val lower = packageName.lowercase(Locale.ROOT)
        return "inputmethod" in lower || lower.endsWith(".ime") || lower.contains(".ime.")
    }

    @Synchronized
    fun configure(targetPkg: String, initiallyActive: Boolean = false) {
        targetPackage = targetPkg
        targetActive = initiallyActive && targetPkg.isNotBlank()
        lastObservedPackage = if (targetActive) targetPkg else null
    }

    @Synchronized
    fun startPolling(handler: Handler) {
        stopPolling()
        pollHandler = handler
        pollingActive = true
        handler.postDelayed(pollRunnable, pollIntervalMs)
    }

    @Synchronized
    fun stopPolling() {
        pollingActive = false
        pollHandler?.removeCallbacks(pollRunnable)
        pollHandler = null
    }

    /**
     * Fast path fed by AccessibilityService `TYPE_WINDOW_STATE_CHANGED` / `TYPE_WINDOWS_CHANGED`.
     */
    fun onAccessibilityWindowChanged(
        packageName: String?,
        visibleAppPackages: Collection<String> = emptyList(),
    ): Boolean {
        val target = targetPackage
        if (target.isBlank()) return false

        if (!packageName.isNullOrBlank()) {
            if (isTransientPackage(packageName)) {
                return targetActive
            }
            lastObservedPackage = packageName
            val nowActive = packageName == target
            return updateActiveState(nowActive, packageName)
        }

        val nonTransientVisible = visibleAppPackages.filter { !isTransientPackage(it) }
        if (nonTransientVisible.isNotEmpty()) {
            val nowActive = target in nonTransientVisible
            val observed = if (nowActive) target else nonTransientVisible.firstOrNull()
            lastObservedPackage = observed
            return updateActiveState(nowActive, observed)
        }
        return targetActive
    }

    /**
     * Periodic fallback verification using `UsageStatsManager.queryEvents()` (and optional `dumpsys window`).
     * Silently skips if permission is not granted (providers return null).
     */
    fun pollFallback(): Boolean {
        val target = targetPackage
        if (target.isBlank()) return false

        val usagePkg = runCatching { queryUsageStatsForegroundPackage() }.getOrNull()
            ?.takeIf { !isTransientPackage(it) }
        val shellPkg = if (usagePkg == null) {
            runCatching { queryShellFocusedPackage?.invoke() }.getOrNull()
                ?.takeIf { !isTransientPackage(it) }
        } else null

        val observed = usagePkg ?: shellPkg ?: return targetActive
        lastObservedPackage = observed
        val nowActive = observed == target
        return updateActiveState(nowActive, observed)
    }

    /**
     * Immediately marks the game inactive (e.g., on screen-off or service teardown).
     */
    fun forceInactive(reasonPackage: String? = null) {
        updateActiveState(nowActive = false, observedPackage = reasonPackage)
    }

    private fun updateActiveState(nowActive: Boolean, observedPackage: String?): Boolean {
        val changed: Boolean
        synchronized(this) {
            changed = (targetActive != nowActive)
            targetActive = nowActive
        }
        if (changed) {
            onTargetStateChanged(nowActive, observedPackage)
        }
        return nowActive
    }

    companion object {
        const val DEFAULT_POLL_INTERVAL_MS = 1_000L

        val DEFAULT_TRANSIENT_PACKAGES: Set<String> = setOf(
            "com.android.systemui",
            "android",
            "com.google.android.inputmethod.latin",
            "com.sohu.inputmethod.sogou",
            "com.sohu.inputmethod.sogou.xiaomi",
            "com.sohu.inputmethod.sogou.oem",
            "com.baidu.input",
            "com.baidu.input_mi",
            "com.baidu.input_huawei",
            "com.baidu.input_meizu",
            "com.iflytek.inputmethod",
            "com.iflytek.inputmethod.miui",
            "com.tencent.wetype",
            "com.samsung.android.honeyboard",
            "com.meizu.flyme.input",
            "com.touchtype.swiftkey",
        )
    }
}
