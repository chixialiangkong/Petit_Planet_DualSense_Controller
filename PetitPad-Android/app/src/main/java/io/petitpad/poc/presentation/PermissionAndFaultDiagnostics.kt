package io.petitpad.poc.presentation

import io.petitpad.poc.activation.ActivationBackendMode
import io.petitpad.poc.activation.ActivationState
import io.petitpad.poc.touch.ActiveEngineKind
import io.petitpad.poc.touch.EnginePreference

enum class PermissionCheckStatus(val label: String) {
    GRANTED("已就绪"),
    MISSING_REQUIRED("必需 · 待开启"),
    MISSING_OPTIONAL("可选 · 建议开启"),
    UNAVAILABLE("当前系统不支持"),
}

enum class RepairActionKind {
    NONE,
    OPEN_ACCESSIBILITY,
    OPEN_OVERLAY,
    OPEN_USAGE_ACCESS,
    OPEN_NOTIFICATIONS,
    OPEN_WIFI,
    OPEN_DEV_SETTINGS,
    OPEN_WIZARD,
    OPEN_BLUETOOTH,
    OPEN_CONTROLLER_TEST,
    RECOVER_SERVICE,
    SWITCH_TO_WIRELESS_ADB,
}

data class PermissionCheckItem(
    val id: String,
    val title: String,
    val status: PermissionCheckStatus,
    val detail: String,
    val actionKind: RepairActionKind = RepairActionKind.NONE,
    val actionLabel: String = "",
)

enum class FaultSeverity(val label: String) {
    CRITICAL("阻塞问题"),
    WARNING("建议优化"),
    INFO("提示"),
}

data class FaultDiagnosisItem(
    val id: String,
    val severity: FaultSeverity,
    val title: String,
    val cause: String,
    val solution: String,
    val actionKind: RepairActionKind = RepairActionKind.NONE,
    val actionLabel: String = "",
)

data class SystemHealthInput(
    val apiLevel: Int,
    val enginePreference: EnginePreference,
    val selectedEngine: ActiveEngineKind,
    val activationBackend: ActivationBackendMode,
    val activationState: ActivationState,
    val activationReady: Boolean,
    val accessibilityConnected: Boolean,
    val accessibilityGestureCapable: Boolean,
    val overlayPermissionGranted: Boolean,
    val usageAccessGranted: Boolean,
    val notificationsEnabled: Boolean,
    val wifiConnected: Boolean,
    val developerOptionsEnabled: Boolean?,
    val wirelessDebuggingEnabled: Boolean?,
    val hasAdbCredentials: Boolean,
    val shizukuRunning: Boolean,
    val shizukuAuthorized: Boolean,
    val connectedControllerCount: Int,
    val verifiedControllerInput: Boolean,
    val suspectedKeyboardGamepadCount: Int,
    val profileWarning: String = "",
    val lastActivationError: String = "",
    val cancelledAccessibilityBatches: Long = 0L,
)

data class SystemHealthReport(
    val readinessScore: Int,
    val headline: String,
    val summary: String,
    val allRequiredReady: Boolean,
    val permissions: List<PermissionCheckItem>,
    val faults: List<FaultDiagnosisItem>,
)

/**
 * Pure-Kotlin permission matrix & root-cause fault diagnostic evaluator (100% JVM testable).
 * Tailors required vs optional checks strictly to the active engine (Accessibility vs Wireless ADB
 * vs External Shizuku) and surfaces actionable one-tap repair recommendations.
 */
object SystemHealthEvaluator {

    fun evaluate(input: SystemHealthInput): SystemHealthReport {
        val permissions = mutableListOf<PermissionCheckItem>()
        val faults = mutableListOf<FaultDiagnosisItem>()
        val wantsA11y = input.enginePreference == EnginePreference.ACCESSIBILITY ||
            (input.enginePreference == EnginePreference.AUTO && input.apiLevel >= 34)
        val usingAdbOrShizuku = input.selectedEngine == ActiveEngineKind.WIRELESS_ADB || !wantsA11y

        // 1. Accessibility Service & Gesture Capability
        val a11yStatus = when {
            input.apiLevel < 34 -> PermissionCheckStatus.UNAVAILABLE
            input.accessibilityConnected && input.accessibilityGestureCapable -> PermissionCheckStatus.GRANTED
            wantsA11y -> PermissionCheckStatus.MISSING_REQUIRED
            else -> PermissionCheckStatus.MISSING_OPTIONAL
        }
        permissions.add(
            PermissionCheckItem(
                id = "accessibility",
                title = "无障碍服务与手势注入",
                status = a11yStatus,
                detail = when {
                    input.apiLevel < 34 -> "Android ${input.apiLevel} 需使用无线调试引擎采集摇杆"
                    input.accessibilityConnected && input.accessibilityGestureCapable -> "已连接且支持连续多指触控手势"
                    input.accessibilityConnected -> "服务已连接但未授予手势能力，请重新开关权限"
                    else -> "Android 14+ 推荐开启，可免无线调试直接运行全触控手柄映射"
                },
                actionKind = if (a11yStatus == PermissionCheckStatus.MISSING_REQUIRED || a11yStatus == PermissionCheckStatus.MISSING_OPTIONAL) {
                    RepairActionKind.OPEN_ACCESSIBILITY
                } else RepairActionKind.NONE,
                actionLabel = if (a11yStatus == PermissionCheckStatus.MISSING_REQUIRED || a11yStatus == PermissionCheckStatus.MISSING_OPTIONAL) {
                    "前往开启"
                } else "",
            ),
        )

        // 2. Wireless ADB / Shizuku Privileged Channel
        val privStatus = when {
            input.activationReady -> PermissionCheckStatus.GRANTED
            usingAdbOrShizuku -> PermissionCheckStatus.MISSING_REQUIRED
            else -> PermissionCheckStatus.MISSING_OPTIONAL
        }
        permissions.add(
            PermissionCheckItem(
                id = "privileged_channel",
                title = "特权输入通道（${input.activationBackend.title}）",
                status = privStatus,
                detail = when {
                    input.activationReady -> "${input.activationBackend.title} 已验证就绪"
                    input.activationState == ActivationState.DISCONNECTED -> "连接已断开，可一键恢复"
                    input.activationState == ActivationState.PERMISSION_REVOKED -> "系统授权已被撤销，需要重新配对"
                    input.activationBackend == ActivationBackendMode.EXTERNAL_SHIZUKU && !input.shizukuRunning -> "外部 Shizuku 尚未启动"
                    input.activationBackend == ActivationBackendMode.EXTERNAL_SHIZUKU && !input.shizukuAuthorized -> "尚未授予 PetitPad Shizuku 权限"
                    else -> if (usingAdbOrShizuku) "当前引擎需先完成激活向导" else "作为备选引擎，当前使用无障碍可免开"
                },
                actionKind = when {
                    privStatus == PermissionCheckStatus.GRANTED -> RepairActionKind.NONE
                    input.activationState == ActivationState.DISCONNECTED -> RepairActionKind.RECOVER_SERVICE
                    else -> RepairActionKind.OPEN_WIZARD
                },
                actionLabel = when {
                    privStatus == PermissionCheckStatus.GRANTED -> ""
                    input.activationState == ActivationState.DISCONNECTED -> "重新连接"
                    else -> "去激活"
                },
            ),
        )

        // 3. System Overlay Permission (required for ADB in-game cursor/hints & screen keyboard; optional for A11y)
        val overlayStatus = when {
            input.overlayPermissionGranted -> PermissionCheckStatus.GRANTED
            usingAdbOrShizuku -> PermissionCheckStatus.MISSING_OPTIONAL
            else -> PermissionCheckStatus.MISSING_OPTIONAL
        }
        permissions.add(
            PermissionCheckItem(
                id = "overlay",
                title = "悬浮窗显示权限",
                status = overlayStatus,
                detail = if (input.overlayPermissionGranted) {
                    "已允许显示游戏内操作提示、R3 菜单光标与屏幕键盘"
                } else {
                    "开启后可在无线调试模式下显示游戏内操作提示与虚拟光标（无障碍引擎免此权限）"
                },
                actionKind = if (input.overlayPermissionGranted) RepairActionKind.NONE else RepairActionKind.OPEN_OVERLAY,
                actionLabel = if (input.overlayPermissionGranted) "" else "前往授权",
            ),
        )

        // 4. Usage Stats Permission (improves reliable foreground-leave touch release)
        permissions.add(
            PermissionCheckItem(
                id = "usage_stats",
                title = "使用情况访问权限（防后台卡键）",
                status = if (input.usageAccessGranted) PermissionCheckStatus.GRANTED else PermissionCheckStatus.MISSING_OPTIONAL,
                detail = if (input.usageAccessGranted) {
                    "已开启，切出游戏或弹出系统界面时可更稳健地释放触点"
                } else {
                    "建议开启，用于在部分国产 ROM 上更准确检测切出游戏并自动松开按键"
                },
                actionKind = if (input.usageAccessGranted) RepairActionKind.NONE else RepairActionKind.OPEN_USAGE_ACCESS,
                actionLabel = if (input.usageAccessGranted) "" else "前往授权",
            ),
        )

        // 5. Notification Permission (for wireless pairing inline reply + foreground service visibility)
        permissions.add(
            PermissionCheckItem(
                id = "notifications",
                title = "通知权限（配对快捷输入与状态提示）",
                status = if (input.notificationsEnabled) PermissionCheckStatus.GRANTED else PermissionCheckStatus.MISSING_OPTIONAL,
                detail = if (input.notificationsEnabled) {
                    "已开启，无线调试配对支持下拉通知栏直接输入六位配对码"
                } else {
                    "未开启；配对时需改用应用内手动输入配对码"
                },
                actionKind = if (input.notificationsEnabled) RepairActionKind.NONE else RepairActionKind.OPEN_NOTIFICATIONS,
                actionLabel = if (input.notificationsEnabled) "" else "开启通知",
            ),
        )

        // 6. Controller Connection & Verification
        val padStatus = when {
            input.connectedControllerCount > 0 && input.verifiedControllerInput -> PermissionCheckStatus.GRANTED
            input.connectedControllerCount > 0 -> PermissionCheckStatus.MISSING_OPTIONAL
            else -> PermissionCheckStatus.MISSING_REQUIRED
        }
        permissions.add(
            PermissionCheckItem(
                id = "controller",
                title = "实体手柄连接与输入验证",
                status = padStatus,
                detail = when {
                    input.connectedControllerCount > 0 && input.verifiedControllerInput ->
                        "已识别 ${input.connectedControllerCount} 只手柄且已收到按键/摇杆输入"
                    input.connectedControllerCount > 0 ->
                        "已识别 ${input.connectedControllerCount} 只手柄，请按任意键或推摇杆确认响应"
                    else -> "尚未检测到蓝牙或 USB 游戏手柄"
                },
                actionKind = when {
                    input.connectedControllerCount == 0 -> RepairActionKind.OPEN_BLUETOOTH
                    !input.verifiedControllerInput -> RepairActionKind.OPEN_CONTROLLER_TEST
                    else -> RepairActionKind.NONE
                },
                actionLabel = when {
                    input.connectedControllerCount == 0 -> "连接蓝牙"
                    !input.verifiedControllerInput -> "测试手柄"
                    else -> ""
                },
            ),
        )

        // ---- Root-cause Fault Diagnosis Rules ----
        if (input.enginePreference == EnginePreference.ACCESSIBILITY && input.apiLevel < 34) {
            faults.add(
                FaultDiagnosisItem(
                    id = "a11y_api_too_low",
                    severity = FaultSeverity.CRITICAL,
                    title = "当前系统不支持无障碍摇杆采集",
                    cause = "Android 13（API 33）系统未开放无障碍摇杆事件回调，仅 Android 14+ 支持。",
                    solution = "请切换为「内置无线调试」引擎（免电脑），即可在 Android 13 正常使用完整双摇杆映射。",
                    actionKind = RepairActionKind.SWITCH_TO_WIRELESS_ADB,
                    actionLabel = "切至无线调试",
                ),
            )
        }

        if (wantsA11y && input.apiLevel >= 34 && !input.accessibilityConnected) {
            faults.add(
                FaultDiagnosisItem(
                    id = "a11y_not_enabled",
                    severity = FaultSeverity.CRITICAL,
                    title = "无障碍服务尚未启用",
                    cause = "当前首选无障碍引擎，但系统设置中未打开「Petit Planet」无障碍开关。",
                    solution = "前往系统无障碍设置开启 Petit Planet；若国产系统拦截受限设置，请在应用信息右上角先点「允许受限设置」。",
                    actionKind = RepairActionKind.OPEN_ACCESSIBILITY,
                    actionLabel = "打开无障碍设置",
                ),
            )
        } else if (input.accessibilityConnected && !input.accessibilityGestureCapable) {
            faults.add(
                FaultDiagnosisItem(
                    id = "a11y_no_gesture",
                    severity = FaultSeverity.CRITICAL,
                    title = "无障碍服务缺少手势执行权限",
                    cause = "服务已连接但系统未下发 CAPABILITY_CAN_PERFORM_GESTURES 能力。",
                    solution = "请关闭再重新开启 Petit Planet 无障碍服务，或重启应用后重试。",
                    actionKind = RepairActionKind.OPEN_ACCESSIBILITY,
                    actionLabel = "重新开关服务",
                ),
            )
        }

        if (usingAdbOrShizuku && !input.activationReady) {
            when {
                input.activationBackend == ActivationBackendMode.BUILT_IN_ADB && !input.wifiConnected -> {
                    faults.add(
                        FaultDiagnosisItem(
                            id = "wifi_disconnected",
                            severity = FaultSeverity.CRITICAL,
                            title = "未连接 Wi-Fi，无线调试无法工作",
                            cause = "Android 无线调试要求设备保持连接 Wi-Fi 网络。",
                            solution = "先连接可用 Wi-Fi，再打开激活向导完成连接。",
                            actionKind = RepairActionKind.OPEN_WIFI,
                            actionLabel = "连接 Wi-Fi",
                        ),
                    )
                }
                input.activationState == ActivationState.PERMISSION_REVOKED -> {
                    faults.add(
                        FaultDiagnosisItem(
                            id = "adb_revoked",
                            severity = FaultSeverity.CRITICAL,
                            title = "无线调试授权已失效",
                            cause = "系统重置了无线调试密钥或您移除了已配对设备。",
                            solution = "打开激活向导重新执行一次本机 6 位配对码配对即可恢复。",
                            actionKind = RepairActionKind.OPEN_WIZARD,
                            actionLabel = "重新配对",
                        ),
                    )
                }
                input.activationState == ActivationState.DISCONNECTED -> {
                    faults.add(
                        FaultDiagnosisItem(
                            id = "adb_disconnected",
                            severity = FaultSeverity.CRITICAL,
                            title = "映射服务连接已断开",
                            cause = "切换 Wi-Fi、息屏冻结或系统重启会导致无线调试端口变动。",
                            solution = "点「重新连接」自动重新发现端口并恢复服务。",
                            actionKind = RepairActionKind.RECOVER_SERVICE,
                            actionLabel = "立即重连",
                        ),
                    )
                }
                input.activationBackend == ActivationBackendMode.EXTERNAL_SHIZUKU && !input.shizukuRunning -> {
                    faults.add(
                        FaultDiagnosisItem(
                            id = "shizuku_not_running",
                            severity = FaultSeverity.CRITICAL,
                            title = "外部 Shizuku 服务未运行",
                            cause = "您选择了外部 Shizuku 通道，但 Shizuku 后台服务未启动。",
                            solution = "启动 Shizuku 服务，或打开激活向导切换为「内置无线调试」免装 Shizuku。",
                            actionKind = RepairActionKind.OPEN_WIZARD,
                            actionLabel = "打开激活向导",
                        ),
                    )
                }
                else -> {
                    faults.add(
                        FaultDiagnosisItem(
                            id = "channel_not_activated",
                            severity = FaultSeverity.CRITICAL,
                            title = "特权输入通道尚未激活",
                            cause = input.lastActivationError.ifBlank { "首次使用前需要完成本机无线调试激活或切换至 Android 14+ 无障碍引擎。" },
                            solution = "跟随激活向导完成配置即可立即开始游戏。",
                            actionKind = RepairActionKind.OPEN_WIZARD,
                            actionLabel = "打开激活向导",
                        ),
                    )
                }
            }
        }

        if (input.connectedControllerCount == 0) {
            faults.add(
                FaultDiagnosisItem(
                    id = "no_controller",
                    severity = FaultSeverity.WARNING,
                    title = "未检测到实体手柄",
                    cause = "当前系统输入列表中没有已连接的蓝牙或 USB 游戏手柄。",
                    solution = "请先在系统蓝牙设置中配对手柄（或插入 USB-C/OTG 手柄），系统会自动识别型号并匹配默认配置。",
                    actionKind = RepairActionKind.OPEN_BLUETOOTH,
                    actionLabel = "连接蓝牙手柄",
                ),
            )
        } else if (!input.verifiedControllerInput) {
            faults.add(
                FaultDiagnosisItem(
                    id = "controller_unverified",
                    severity = FaultSeverity.INFO,
                    title = "手柄已识别，建议做一次按键与中心校准",
                    cause = "尚未收到该手柄的按键或摇杆实时输入事件。",
                    solution = "进入「手柄与校准」测试双摇杆、扳机行程并保存专属配置，可有效消除漂移与误触发。",
                    actionKind = RepairActionKind.OPEN_CONTROLLER_TEST,
                    actionLabel = "测试与校准",
                ),
            )
        }

        if (input.suspectedKeyboardGamepadCount > 0) {
            faults.add(
                FaultDiagnosisItem(
                    id = "suspected_kb_gamepad",
                    severity = FaultSeverity.WARNING,
                    title = "检测到 ${input.suspectedKeyboardGamepadCount} 个疑似键盘模式手柄",
                    cause = "部分第三方手柄处于键盘/多媒体模式（而非标准 HID/XInput），为防误拦截普通键盘，系统默认不自动映射。",
                    solution = "优先将手柄切换至 XInput / Switch / Android 标准模式；或在「手柄与校准」页面手动确认并学习按键。",
                    actionKind = RepairActionKind.OPEN_CONTROLLER_TEST,
                    actionLabel = "前往确认学习",
                ),
            )
        }

        if (!input.usageAccessGranted) {
            faults.add(
                FaultDiagnosisItem(
                    id = "usage_access_missing",
                    severity = FaultSeverity.INFO,
                    title = "未授予使用情况访问权限",
                    cause = "缺少该权限时仅依靠无障碍窗口事件判断前台应用，部分系统弹窗或分屏场景可能延迟感知。",
                    solution = "建议授予使用情况访问权限，切出游戏时能更可靠地自动松开所有触点。",
                    actionKind = RepairActionKind.OPEN_USAGE_ACCESS,
                    actionLabel = "前往授权",
                ),
            )
        }

        if (usingAdbOrShizuku && !input.overlayPermissionGranted) {
            faults.add(
                FaultDiagnosisItem(
                    id = "overlay_missing_for_adb",
                    severity = FaultSeverity.WARNING,
                    title = "无线调试模式下未授予悬浮窗权限",
                    cause = "缺少悬浮窗权限将导致无线调试模式下的游戏内操作提示条与 R3 菜单虚拟光标无法显示。",
                    solution = "点击前往开启「显示在其他应用的上层」权限。",
                    actionKind = RepairActionKind.OPEN_OVERLAY,
                    actionLabel = "开启悬浮窗",
                ),
            )
        }

        if (input.cancelledAccessibilityBatches >= 5L) {
            faults.add(
                FaultDiagnosisItem(
                    id = "high_gesture_cancel",
                    severity = FaultSeverity.WARNING,
                    title = "检测到多次无障碍手势被系统打断（${input.cancelledAccessibilityBatches} 次）",
                    cause = "边用手柄边触碰屏幕、或开启了系统侧边全面屏手势/悬浮球会导致并发手势冲突。",
                    solution = "建议游玩时避免与左摇杆同时触屏，或在游戏助手内开启防误触；如需极致多指并发可切换内置无线调试引擎。",
                    actionKind = RepairActionKind.OPEN_WIZARD,
                    actionLabel = "查看引擎方案",
                ),
            )
        }

        if (input.profileWarning.isNotEmpty()) {
            faults.add(
                FaultDiagnosisItem(
                    id = "profile_warning",
                    severity = FaultSeverity.WARNING,
                    title = "游戏配置存在异常提示",
                    cause = input.profileWarning,
                    solution = "可在首页或游戏配置页核对并重新保存配置。",
                    actionKind = RepairActionKind.NONE,
                ),
            )
        }

        val sortedFaults = faults.sortedBy { it.severity.ordinal }
        val missingRequired = permissions.count { it.status == PermissionCheckStatus.MISSING_REQUIRED }
        val missingOptional = permissions.count { it.status == PermissionCheckStatus.MISSING_OPTIONAL }
        val criticalFaults = sortedFaults.count { it.severity == FaultSeverity.CRITICAL }
        val score = (100 - missingRequired * 26 - missingOptional * 6 - criticalFaults * 8).coerceIn(0, 100)
        val allRequiredReady = missingRequired == 0 && criticalFaults == 0

        val headline = when {
            allRequiredReady && sortedFaults.isEmpty() -> "全部就绪 · 可直接启动游戏"
            allRequiredReady -> "核心就绪 · 有 ${sortedFaults.size} 项体验优化建议"
            else -> "发现 $criticalFaults 项阻塞问题 · 需修复后使用"
        }
        val summary = when {
            allRequiredReady -> "当前引擎（${input.selectedEngine.title}）权限与链路正常，连接手柄即可畅玩。"
            else -> "按下方诊断条目逐项一键修复，无需电脑即可恢复正常映射。"
        }

        return SystemHealthReport(
            readinessScore = score,
            headline = headline,
            summary = summary,
            allRequiredReady = allRequiredReady,
            permissions = permissions,
            faults = sortedFaults,
        )
    }
}
