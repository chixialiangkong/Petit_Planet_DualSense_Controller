package io.petitpad.poc.activation

import android.content.Context
import android.os.Build

enum class OnboardingSetupTrack(val title: String, val subtitle: String) {
    ACCESSIBILITY_FAST_TRACK(
        title = "无障碍极速激活（推荐）",
        subtitle = "Android 14+ 免无线调试、免电脑，开启无障碍服务即可直接手柄全触控游玩",
    ),
    WIRELESS_ADB(
        title = "内置无线调试（全版本通用）",
        subtitle = "5 步本机配对，支持 Android 14 及以上，兼具系统级按键与低延迟触控能力",
    ),
    EXTERNAL_SHIZUKU(
        title = "外部 Shizuku（高级用户）",
        subtitle = "复用已安装的 Shizuku 服务，适合已有 Shizuku 环境的进阶玩家",
    ),
}

data class FirstRunGuideState(
    val apiLevel: Int,
    val onboardingCompleted: Boolean,
    val accessibilityReady: Boolean,
    val wirelessAdbReady: Boolean,
    val controllerConnected: Boolean,
) {
    val recommendedTrack: OnboardingSetupTrack
        get() = if (apiLevel >= 34) OnboardingSetupTrack.ACCESSIBILITY_FAST_TRACK
        else OnboardingSetupTrack.WIRELESS_ADB

    val anyEngineReady: Boolean
        get() = accessibilityReady || wirelessAdbReady

    val shouldShowWelcomeCard: Boolean
        get() = !onboardingCompleted && !anyEngineReady

    val completedStepsCount: Int
        get() = (if (anyEngineReady) 1 else 0) + (if (controllerConnected) 1 else 0)
}

object OnboardingPreferences {
    private const val PREFS = "petitpad_onboarding"
    private const val KEY_COMPLETED = "completed_v1"

    fun isCompleted(context: Context): Boolean =
        context.applicationContext
            .getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getBoolean(KEY_COMPLETED, false)

    fun markCompleted(context: Context) {
        context.applicationContext
            .getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(KEY_COMPLETED, true)
            .apply()
    }

    fun reset(context: Context) {
        context.applicationContext
            .getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(KEY_COMPLETED, false)
            .apply()
    }

    fun currentGuideState(
        context: Context,
        accessibilityReady: Boolean,
        wirelessAdbReady: Boolean,
        controllerConnected: Boolean,
    ): FirstRunGuideState = FirstRunGuideState(
        apiLevel = Build.VERSION.SDK_INT,
        onboardingCompleted = isCompleted(context),
        accessibilityReady = accessibilityReady,
        wirelessAdbReady = wirelessAdbReady,
        controllerConnected = controllerConnected,
    )
}
