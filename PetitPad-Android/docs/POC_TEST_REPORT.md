# Phase 1 验证报告

记录日期为 2026-12-12。构建和单元测试在 Windows 工作站执行。真机使用魅族 18 Pro、Flyme 10.5.0.1A、Android 13（API 33），游戏版本为 1.0.0（2020，包名 `com.miHoYo.Planet`）。

## 工作站结果

| 项目 | 结果 |
| --- | --- |
| Gradle `assembleDebug` | PASS，AGP 9.4.1、Gradle 9.8.2、JDK 21、SDK 37 |
| Gradle `testDebugUnitTest` | PASS，5 项，0 失败。覆盖轴死区、非对称轴域、扳机归一化、单击与长按区分、双点释放与取消识别 |
| Gradle `lintDebug` | PASS，0 错误、3 警告。涉及 targetSdk 35、manifest 的 allowBackup 和仅由 Compose 创建的自定义 View 构造函数 |
| APK 签名与包元数据 | PASS，APK v2 调试签名，`io.petitpad.poc`，minSdk 33，targetSdk 35 |

首次运行缺少本机 SDK 路径，已配置 Android Studio 本地 SDK 路径。随后原 Google Maven 域出现 TLS 握手中断，使用 Google 的 `dl-ssl.google.com/android/maven2` 镜像地址通过临时 Gradle init 脚本完成依赖下载。工程仍使用标准 Google Maven 配置。APK SHA-256 为 `a28d6cb4ce98380d568d41d7a73ea0eb9419d704bf1b9b9f5802b9cf0ea87365`。

以上 APK 校验值对应 `0.1.0-poc`。新增 Shizuku 手柄采样的 `0.1.1-poc` 已通过构建、5 项单元测试、Lint 和 APK 签名校验，新 APK SHA-256 为 `59ed7ccf4aba538574292836b1929dd6df094a63f655e25532ed92ebd8a8621d`。

## Android 13 模拟器结果

环境为 Android Emulator、AOSP Automated Test Device x86_64、API 33、构建号 `TE1A.220922.034`。SDK Manager 准备 Emulator 时返回 `Connection reset`。从 Google 的备用下载域获取官方打包文件并核对 SDK 元数据中的 SHA-1 后，独立测试环境启动成功。通过 ADB 安装交付 APK，返回 `Success`，主 Activity 启动并显示 0 个已检测控制器。

普通 UI Automator dump 临时暂停其他无障碍服务，因此初次自动化点击无法证明手势能力。随后使用保留已启用无障碍服务的测试 instrumentation 获取控件位置，由靶区记录系统派发的实际事件。

| 用例 | 模拟器实测 |
| --- | --- |
| 单击 | PASS，`DOWN → UP`，80 ms |
| 滑动 | PASS，单触点路径位移与靶区一致，640 ms |
| 长按 | PASS，固定位置按住 850 ms |
| 双点移动与独立释放 | PASS，`DOWN(0) → POINTER_DOWN(1) → POINTER_UP(1) → UP(0)`，两点重叠期间均移动，ID 1 抬起后 ID 0 继续移动，总时长 1180 ms |
| Shizuku 安装、连接、授权和断开 | PASS，安装管理器 APK v13.6.0，经 ADB 启动，UID 2000、服务 API 13。授权从未获准变为已获准，管理器撤销后重启应用显示未获准。停止模拟器中的 Shizuku 服务进程后，界面显示 Binder 未连接，应用日志记录了断开回调 |
| Shizuku 远端权限 | PASS，`INJECT_EVENTS` 已授予，`MONITOR_INPUT` 未授予。此处 PASS 表示成功取得权限查询结果 |
| 后台目标窗口识别与到期 | PASS，切到 Shizuku 管理器时记录了目标窗口事件及 PetitPad Activity 已停止展示。30 秒结束，退出后台实验并保留窗口观察结果。模拟器无实体手柄，按键与摇杆计数为 0 |
| ADB Shell 单点交叉检查 | PASS，UID 2000 的 `adb shell input tap` 在 PetitPad 靶区产生 `DOWN(0) → UP(0)`。这是 ADB Shell 的派发结果，Shizuku Binder 的触控派发仍未测试 |

[Shizuku v13.6.0](https://github.com/RikkaApps/Shizuku/releases/tag/v13.6.0)

## 真机矩阵

| 项目 | 结果 | 验收证据 |
| --- | --- | --- |
| Android 13 安装启动 | PASS | ADB 安装返回 Success，`io.petitpad.poc/.MainActivity` 冷启动并打开诊断页 |
| DualSense 蓝牙识别 | PASS | 系统报告设备 `DualSense Wireless Controller`，VID/PID 为 `054C:0CE6`，输入设备 ID 为 14，内核总线为 `0x0005`（Bluetooth）。应用诊断页显示相同 VID/PID 和设备 ID |
| DualSense USB 识别及断连重连 | NOT TESTED | 本轮使用蓝牙连接。USB 和两种传输下的断连重连尚待单独测试 |
| 两套控制器 | NOT TESTED | 分 ID 查看各自状态和插拔记录 |
| 前台普通键与摇杆 | PASS | 用户按四枚面键、移动双摇杆并操作 L2/R2 后，Activity 显示累计 31 条键事件、301 条 joystick MotionEvent。最后一条键为 `KEYCODE_BUTTON_R2`、scan 313、UP。摇杆与扳机结束读数均为 0.00 |
| 前台各键与各轴的独立峰值 | NOT TESTED | 本轮读取聚合计数及结束快照。系统声明的轴可作为逐项记录的基线 |
| PS 和触摸板 | NOT TESTED | 分系统、固件、传输记录实际交付的事件。触摸板为后续研究字段 |
| Shizuku 安装、启动及授权 | PASS | 经用户确认安装 RikkaApps 官方 v13.6.0，ADB 启动，服务 API 13，UID 2000。官方授权对话框显示后由用户授权。真机撤销与断开仍待验证 |
| Shizuku 远端权限 | PASS | UID 2000，`INJECT_EVENTS` 已授予，`MONITOR_INPUT` 未授予 |
| 单击、滑动、长按 | PASS | 无障碍派发回调完成，PoC 靶区事件通过，分别为 80、640、850 ms |
| 两点、同时移动、独立释放 | PASS | 靶区收到 `DOWN(0) → POINTER_DOWN(1) → POINTER_UP(1) → UP(0)`。两点重叠期间均移动，ID 1 释放后 ID 0 继续移动，总时长 1180 ms |
| Shizuku 输入派发 | NOT TESTED | 当前 APK 通过 Shizuku 查询权限，触控从无障碍验证。若要验证 shell 链路，可人工对自有靶区执行官方 shell 命令并观察收件日志 |
| 游戏前台时通过无障碍收集后台手柄键 | 未收到 | 确认游戏目标窗口已观察到、PetitPad 已停止展示。用户操作后，30 秒结果为按键 0、摇杆 0。用户报告游戏没有响应 |
| 游戏前台时通过 ADB shell 读取蓝牙 DualSense | PASS | 第二轮保持相同游戏 Activity 在前台。UID 2000 的 ADB shell 用 `getevent -lt` 读取检测到的控制器节点，获得 `ABS_X` 1420、`ABS_Y` 315、`ABS_RX` 275、`ABS_RY` 312 条及 `BTN_GAMEPAD`、`BTN_EAST` 各 4 条。诊断进程按预设时限退出 |
| Android 13 由 PetitPad 经 Shizuku 读取后台按键与摇杆 | PASS | 游戏前台时，PetitPad 从 UID 2000 UserService 的 Binder 收到 8 条按键和 2565 条轴事件。按键为 `BTN_GAMEPAD` 与 `BTN_EAST`。四根摇杆轴 `ABS_X`、`ABS_Y`、`ABS_RX`、`ABS_RY` 的采样范围均为 0–255。60 秒到期后，采样进程和其 getevent 子进程均已退出 |
| Android 14+ 后台摇杆 | NOT TESTED | 目标窗口期间收到两根轴的独立变化，记录目标应用是否同时收到摇杆 |
| 星布谷地移动、镜头、跳跃、交互及多点 | NOT TESTED | 依赖后台轴方案和游戏坐标校准，未开始游戏映射 |

目标窗口依据无障碍窗口状态事件判定。系统弹窗或游戏未发出预期事件时，零事件需结合目标窗口信号判断。本次无障碍计数与 ADB 原始轴事件来自两轮独立采样。输入节点号会随设备连接变化。真机各项结论仅覆盖本轮 Flyme、蓝牙手柄和游戏版本。

授权故障排查中，原安装的 Shizuku v12.14.0 签名与 RikkaApps 发布的同版本 APK 不同，且授权弹窗未显示。停止本次启动的服务后，经用户明确确认，卸载原副本并从 GitHub Releases 安装已核验签名的官方 v13.6.0。

0.1.1 的首次 Shizuku 采样确认已打开设备，结束时事件计数为零。将诊断时长延至 60 秒并在同一次操作中切回游戏后完成复测。ADB 确认游戏在 06:02:49 已回到前台，PetitPad 于 06:02:51 收到首批轴样本并于 06:03:07 收到首个按键，于 06:03:51 正常结束。用户全程用蓝牙连接 DualSense。当前测试确认从手柄节点到 PetitPad 的后台采样链路，游戏内映射、持续采集、断连和重连仍待测试。

[RikkaApps v12.14.0](https://github.com/RikkaApps/Shizuku/releases/tag/v12.14.0) · [RikkaApps v13.6.0](https://github.com/RikkaApps/Shizuku/releases/tag/v13.6.0)

## 游戏左摇杆专项验证

在魅族 18 Pro 的 3200×1440 实际探索 HUD 上测得摇杆中心为 `(573, 1039)`。试验将该中心归一化，半径取 148 像素，死区为 17%。试验只维护一个触点，每条系统触控命令的超时为 350 ms。此 APK 仅在该校准尺寸、游戏焦点和无障碍窗口观察一致时启用左摇杆，试验最长 60 秒。

| 项目 | 结果 |
| --- | --- |
| 游戏触控坐标和行程 | PASS。用 Android 系统输入命令从 `(573, 1039)` 向下滑动 148 像素，观察到角色与固定地物的相对位置变化 |
| 无障碍续接版本 | 游戏内行走未通过。初版提交静止续接后，触控收到系统取消。修正版能维持按下并正常抬手，添加持续 MOVE 后轮盘仍能响应，但角色相对桌子的位置保持不变 |
| ADB shell 分阶段触控对照 | PASS。按下中心、移动到 `(573, 1187)`、保持约 2 秒后抬手，截图显示角色相对桌子和地面发生了位移 |
| Shizuku 触控版端到端手柄测试 | NOT TESTED。新版检测到游戏焦点、校准尺寸和左摇杆回中。用户暂时无法操作，本轮未验证由手柄推杆驱动角色移动和回中停步 |
| 构建与签名 | PASS。8 项单元测试无失败，Lint 0 错误、3 警告。0.1.2 APK 已安装并启动，SHA-256 为 `7c56b13f06af59775780c3556189bf988d86b8e61d930081582e18852cebcf3b` |

开发期间发现后台 Activity 的显示信息在这台手机上仍以竖屏报告，左摇杆试验改为从 shell 读取当前主屏焦点与实际显示尺寸，并保留无障碍窗口观察。分阶段触控使用设备提供的 `cmd input motionevent`。Shizuku App 采样和 ADB shell 触控对照的通过结果分别记录。

[AOSP 13 手势派发实现](https://raw.githubusercontent.com/aosp-mirror/platform_frameworks_base/android-13.0.0_r1/services/accessibility/java/com/android/server/accessibility/MotionEventInjector.java) · [AOSP 13 Android Shell 输入实现](https://raw.githubusercontent.com/aosp-mirror/platform_frameworks_base/android-13.0.0_r1/services/core/java/com/android/server/input/InputShellCommand.java)
