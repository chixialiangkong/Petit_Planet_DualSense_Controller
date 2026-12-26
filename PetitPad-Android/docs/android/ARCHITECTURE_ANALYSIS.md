# PetitPad Android 现有架构分析与正式版改造决策

> 分析时间：2026-12-21  
> 基线版本：`PetitPad-Android` v0.4.2 (`versionCode = 12`, `applicationId = io.petitpad.poc`)  
> 修改范围：仅改动 `PetitPad-Android` 工程与 `docs/android/` 文档，不改动 Windows 版 `PetitPad/`。

---

## 1. 工程与构建基线（修改前）

| 维度 | 修改前基线实测值 | 说明与差距 |
|---|---|---|
| 语言与 UI | Kotlin + Jetpack Compose (BOM `2025.02.00`, Material 3) | 仅强制暗色主题，未随系统深浅色切换；无独立 5 步向导、手柄可视化测试页和诊断页 |
| Gradle / AGP / JDK | Gradle `9.8.2` · AGP `9.4.1` · Kotlin Compose `2.2.10` · JDK `21.0.13.1` | 命令行 `./gradlew.bat` 正常运行 |
| SDK 版本 | `compileSdk = 37`, `minSdk = 33`, `targetSdk = 35` | 保持 `minSdk = 33` 不降低现有版本支持范围；另评估 Android 11～16 差异 |
| 模块 | `:app`（主应用）、`:receiver`（独立输入测试靶场 `io.petitpad.receiver`） | 保留 `:receiver` 不破坏 |
| 原生库 / 三方依赖 | `libadb-android-3.1.1.aar`, `spake2-android-2.2.1.aar`, `conscrypt-android-2.5.3.aar`, `bcprov-jdk15to18-1.81.jar`, `dev.rikka.shizuku:api/provider:13.1.5` | 含 `arm64-v8a` / `armeabi-v7a` / `x86` / `x86_64` 原生 `.so`（Conscrypt、SPAKE2、androidx.graphics.path） |
| 权限与组件 | `SYSTEM_ALERT_WINDOW`, `FOREGROUND_SERVICE`, `FOREGROUND_SERVICE_SPECIAL_USE`, `INTERNET`, `POST_NOTIFICATIONS` | `MainActivity`、`ShizukuProvider`、`PadProbeService` 为 exported；`OverlayService`、`LocalSetupActivity`、`PairingReply`、`PadEditor`、`GameProfileEditor`、`KeyboardEditor` 均为 `exported="false"` |
| Debug vs Release 差异 | 无 `buildTypes.release` 压缩/混淆配置、无 `proguard-rules.pro`、无正式签名配置 | `assembleRelease` 仅产出未混淆且未签名包 `app-release-unsigned.apk` |
| 修改前构建基线 | `:app:testDebugUnitTest` + `:app:assembleDebug` + `:app:lintDebug` -> EXIT 0 (1m 12s)；`:app:assembleRelease` -> EXIT 0 (1m 48s) | 38 项 JVM 测试全通，Lint 0 错误 |

---

## 2. 现有真实调用链追踪

### 2.1 权限激活与本机 ADB 调用链

1. **入口**：`MainActivity.QuickStart()` -> `LocalSetupActivity`。
2. **配对**：
   - `PairingReply.request(context)` 发送高优先级通知（`RemoteInput` 快捷回复，180s 超时）。
   - 用户在系统「无线调试 → 使用配对码配对设备」弹窗期间回复 6 位配对码（或 `端口 配对码`）。
   - `PairingReply.onReceive()` 调用 `discoverPort(context, pairing = true)` 通过 `NsdManager` 发现 `_adb-tls-pairing._tcp`，再通过 `LocalAdb.create().pair("127.0.0.1", port, code)` 完成 SPAKE2 + TLS 1.3 本机配对。
   - **凭证存储**：`LocalAdb.create()` 在 `AndroidKeyStore` 生成 2048 位 RSA 密钥对（alias = `petitpad.local.v2`），无硬编码密钥。
3. **连接与独立服务启动**：
   - `discoverPort(context, pairing = false)` 发现 `_adb-tls-connect._tcp`，确认解析地址匹配本机 `NetworkInterface`，始终只连接 `127.0.0.1`。
   - `LocalSession.connect(context, port)` 通过 ADB `exec:` 启动：
     `CLASSPATH='<apk>' /system/bin/app_process / io.petitpad.poc.local.LocalInputMain`
   - `LocalInputMain.main()` 校验 `Process.myUid() == 2000`，初始化 `ActivityThread.systemMain()`，创建 `ShizukuUserService(context)`，检查 `INJECT_EVENTS` 与 `InputManagerBridge.verify()`，输出 `PP1 READY 2000 true true`。
   - 内置 6 秒心跳守护线程（`PetitPad-watch`），超时或流断开即调用 `service.releaseAll()` 并退出进程。
4. **外部 Shizuku 路径（保留兼容）**：
   - `ShizukuProbe` 监听 Binder/授权；`ShizukuManager` 绑定 `ShizukuUserService`（non-daemon UserService，AIDL `destroy` 事务码 `16777114`）。

### 2.2 后台输入捕获与映射输出调用链

1. **前台测试捕获**：`MainActivity` 拦截 `Window.Callback.dispatchKeyEvent` 和 `dispatchGenericMotionEvent` -> `ControllerMonitor`（仅用于前台 UI 显示，失焦自动清零）。
2. **游戏后台捕获（Android 13 可行路径）**：
   - `OverlayService` 打开 `LocalSession`（或 `ShizukuManager`）-> `service.open(owner, targetUid, targetPackage, area)` -> `service.prepareGamepad(codes)` -> `ShizukuUserService` 在 UID 2000 进程中启动 `DualSenseReader`。
   - `DualSenseReader` 执行 `/system/bin/getevent -i` 匹配设备节点，再用 `/system/bin/getevent -v15 -l /dev/input/eventN` 持续读取 `EV_KEY` / `EV_ABS` 事件，经 `DualSenseKeys` 转换为键码或触点码，再由 `ShizukuUserService.padKey()` 串行注入。
   - **实测证据**：已有真机记录（魅族 18 Pro，Android 13 / Flyme 10.5.0.1A）证实 UID 2000 shell 可在游戏前台持续读取蓝牙 DualSense 按键与双摇杆；同机无障碍服务未收到后台按键。
3. **触控与键盘注入**：
   - `InputManagerBridge` 通过 `ServiceManager.getService("input")` -> `IInputManager$Stub.asInterface()` 解析 `injectInputEvent` 与定向接口 `injectInputEventToTarget(InputEvent, mode, targetUid)`。
   - 键盘状态由 `KeyStateManager` 串行管理，释放支持目标有效期内最多 3 次重试并返回位掩码 `ReleaseStatus`。
   - 触控状态由 `PointerStateManager` + `MotionEventBackend` + `PadGesture` 管理，统一维护 `downTime`、pointer ID/index 和 `ACTION_CANCEL` 清理。

---

## 3. 现存关键缺陷与正式版改造目标

| 编号 | 现有问题 | 正式版改造决策 |
|---|---|---|
| G1 | **缺少统一激活状态机与恢复管理**：`MainActivity` 与 `LocalSetupActivity` 仅靠 `SharedPreferences` 布尔值与端口判断，无 18 状态模型、无会话代际防乱序、无指数退避恢复、无区分“首次成功弹窗”与“自动恢复” | 新增 `io.petitpad.poc.activation`：`ActivationState`、`ActivationBackend`、`AdbActivationBackend`、`ActivationManager`（`StateFlow` + 一次性 `SharedFlow` 事件）、`RecoveryManager` |
| G2 | **缺少 5 步首次激活向导与两次真实成功动效**：现有 `LocalSetupActivity` 为单页调试风界面，无分步进度、机型教程、两次 400ms 勾选成功弹窗 | 新增 `ActivationWizardActivity` 与 `SuccessFeedbackDialog`；完善 `PairingReply` 通知文案（完全符合产品规范）与成功通知回流；`LocalSetupActivity` 保留并转发 |
| G3 | **mDNS 发现可增强防误连**：现有 `LocalDiscovery` 仅检查本机网卡地址，未校验端口在本机回环是否确实处于监听占用状态 | 借鉴 Shizuku `AdbMdns` 的本机端口占用校验（`ServerSocket.bind("127.0.0.1", port)` 失败代表确由本机进程监听）+ 去重 + 网络切换重发现 |
| G4 | **手柄支持局限于蓝牙 DualSense (054C:0CE6)**：不支持 USB、DualShock 4、Xbox One/Series、Switch Pro、Switch 2 Pro、PXN-P50S 及标准 HID | 新增 `ControllerDeviceRegistry`（按 VID/PID + 输入源 + 轴范围识别，含布局与轴映射规则）与 `GamepadEvdevIdentity`（支持 BT `0005` + USB `0003`，过滤 Touchpad/Motion Sensors 子节点） |
| G5 | **映射引擎缺少精细摇杆数学与高阶特性**：左摇杆仅 8 向数字阈值（WASD）、右摇杆仅固定步长 8 向滑动、无 `dt` 相对视角、无扳机可配迟滞、无组合键/长按/建造模式切换 | 新增 `io.petitpad.poc.mapping`：`StickMath`（径向死区 `0 <= d < 1` + 线性/非线性曲线）、`RightStickCameraProcessor`（`dt` 相对滑动 + 独立 XY 灵敏度 + 反转 Y + 边界平滑重定位）、`TriggerProcessor`（模拟/数字 + 独立按压/释放阈值）、`ActionMappingEngine`（单击/按住/长按/组合键/星布谷地建造模式） |
| G6 | **多点触控与屏幕适配**：缺少独立 `PointerAllocator` 防过早复用、缺少 `MOVE` 合并与 60/90/120Hz 调度及延迟统计；触点按整屏换算未扣除内容区偏移 | 升级 `TouchEngine`（`PointerAllocator`、`TouchEventDispatcher`、`LatencyStats`）与 `ScreenCoordMapper`（基于 `ContentRect(left, top, width, height)` 的 `u=(x-left)/width`、`v=(y-top)/height`） |
| G7 | **配置迁移与备份**：`ProfileRepository` 仅支持 `schema=1`，无升级前自动备份、无损坏恢复 | 升级支持 `schema=2`（完全兼容读取 `schema=1`），迁移前自动写备份文件，支持从备份恢复或用户确认恢复默认 |
| G8 | **UI / 测试页 / 诊断页 / Release 加固**：首页无状态卡片；手柄页无摇杆画布/死区/频率/多点测试；无诊断页与脱敏日志导出；无 R8 规则与可选签名配置 | 改造 `MainActivity` 首页（状态卡片 + 深浅色适配），新增 `ControllerTestActivity`、`DiagnosticsActivity`，补齐 `proguard-rules.pro` 与 `buildTypes.release` 安全配置 |

---

## 4. Android 11～16 系统差异与兼容边界评估

| Android 版本 | API | 无线调试 & 本地 ADB | 后台按键捕获 | 后台摇杆捕获 | 触控注入 (`IInputManager`) | 通知权限 & FGS |
|---|---|---|---|---|---|---|
| Android 11 | 30 | 引入无线调试与 mDNS | 无障碍可过滤按键（受 OEM 限制） | 无障碍不支持；Shell `getevent` 依赖 SELinux | `IInputManager.injectInputEvent` | 无需 `POST_NOTIFICATIONS` |
| Android 12 | 31–32 | 同上 | 同上 | 同上 | `injectInputEventToTarget` 演进 | `PendingIntent` 强制显式 `MUTABLE/IMMUTABLE` |
| **Android 13（优先目标）** | **33** | 支持，魅族 18 Pro/Flyme 实测可用 | 无障碍受 Flyme 限制；Shell `getevent` 实测可用 | **无 `setMotionEventSources`（API 34 才有）**；Shell `getevent` 实测可用 | 定向注入可用；实时叠加触控需注意系统校验 | 新增 `POST_NOTIFICATIONS` 运行时权限 |
| Android 14 | 34 | 支持，`NsdServiceInfo.hostAddresses` 新 API | 支持 | 无障碍新增 `setMotionEventSources(SOURCE_JOYSTICK)`（独占会截断游戏原生接收） | 引入 `InputManagerGlobal` | 新增 `FOREGROUND_SERVICE_SPECIAL_USE` |
| Android 15 | 35 | 支持 | 同上 | 同上 | 同上 | 严格限制后台启动与 FGS 类型声明 |
| Android 16 | 36 | 模拟器已验证本地配对与混合输入 | 同上 | 同上 | 模拟器已验证实时触控与混合输入 | 目标窗口 UID 校验更严格 |

> **关键原则**：当前工程 `minSdk = 33`，不降低现有范围；Android 13 严格不依赖 API 34 `setMotionEventSources`，所有 API 34+ 能力均做版本隔离与降级保护。

---

## 5. 五层目标架构与职责解耦设计（2026-12-25 演进）

在完成输入采集与标准化管线重构后，将 PetitPad Android 的核心引擎进一步整理为**单向依赖的五层解耦架构**，确保后续扩展更多手柄、触控后端、震动/扳机反馈或新游戏时互不牵连。

### 5.1 五层职责与“不关心”边界红线

| 架构层 | 核心职责 | 严格边界（不关心红线） | 对应包与核心组件 |
|---|---|---|---|
| **1. Input Engine** | 设备识别、分级分类、热插拔、事件采集（含历史样本）、键码/轴/扳机/HAT 标准化、设备级校准持久化 | **不关心游戏是什么**：禁止引用具体游戏目录、游戏动作 ID 或屏幕坐标 | `io.petitpad.poc.input.model.*`、`input.capture.*`、`input.normalize.*`、`input.profile.*`、`input.diagnostic.*` |
| **2. Mapping Engine** | 标准按键/向量到语义动作的解析、长短按互斥、修饰键组合键、建造模式/工具组切换、菜单模式隔离 | **不关心屏幕坐标**：不引用 `ContentRect`、像素点、`ScreenCoordMapper` 或触控调度器，只输出抽象 `MappingCommand` | `io.petitpad.poc.mapping.SemanticActionModel`、`MappingSession`、`PcChordResolver`、`ActionMappingEngine`、`StickAndTriggerMath` |
| **3. Touch Engine** | 多指触控分配与串行调度、虚拟摇杆几何投影、相对视角滑动、虚拟菜单光标、锚点与内容区坐标换算 | **不关心手柄品牌**：不引用 `GamepadButton`、VID/PID、`ControllerProfile`、`InputDevice` 或 `KeyEvent`，只消费抽象向量/槽位指令与 `ContentRect` | `io.petitpad.poc.touch.TouchExecutionSession`、`TouchEventDispatcher`、`PointerAllocator`、`AccessibilityGestureScheduler`、`TouchEngineManager`、`profile.ScreenCoordMapper` |
| **4. Feedback Engine** | 实体手柄马达震动、事件分级触觉反馈、节流防抖、自适应扳机阻力反馈（支持硬件能力降级） | **不关心按键如何被识别**：不感知 `KeyEvent` / `scanCode` / 键位布局，仅响应语义 `FeedbackEvent` | `io.petitpad.poc.feedback.FeedbackEngine`、`DefaultFeedbackEngine`、`controller.HapticsManager`、`controller.ControllerHaptics` |
| **5. Game Profile** | 具体游戏（当前《星布谷地》）的动作定义、默认键位/组合键规则、建造模式覆盖、默认触控锚点与自定义校准读取、诊断动作预览 | **专注游戏规则**：集中定义具体游戏操作语义与屏幕目标映射，可插拔替换，不影响底层四大引擎 | `io.petitpad.poc.profile.GameRuleSet`、`PetitPlanetGameRuleSet`、`GameProfile`、`ProfileRepository`、`PadBindings`、`PadTouch`、`PlanetAnchorLayout` |

### 5.2 五层数据流向（无环单向装配）

```text
物理手柄 (KeyEvent / MotionEvent / InputDevice / Evdev)
   │
   ▼
[1. Input Engine]  (不关心游戏)
   │  产出 NormalizedInputEvent + NormalizedGamepadState
   ▼
[2. Mapping Engine] ◄── [5. Game Profile (动作与组合键规则)]
   │  (不关心屏幕坐标)
   │  产出纯语义 MappingCommand (HoldAction / TapAction / MoveVector / CameraVector / Menu* / Feedback)
   ├──► [4. Feedback Engine] (不关心按键识别) ──► 实体手柄马达 / 自适应扳机反馈
   ▼
[3. Touch Engine]   ◄── [5. Game Profile (屏幕触控目标与锚点)]
   │  (不关心手柄品牌)
   │  坐标换算 + 摇杆/视角/菜单光标 + PointerAllocator + 串行多点 Frame
   ▼
触控/系统输出后端 (AccessibilityGestureScheduler / ShizukuUserService) ──► 《星布谷地》
```

### 5.3 渐进解耦实施步骤（保持 100% 现有功能与配置兼容）

1. **阶段一 · Input Engine 零游戏依赖**：移除 `InputDiagnostics` 对 `PcPetitPlanetCatalog` 的直接引用，改为可注入的只读 `ActionPreviewProvider`，由 Game Profile 层（`PetitPlanetGameRuleSet`）在装配处注入。
2. **阶段二 · Game Profile 与 Feedback Engine 抽象**：
   - 新增 `profile/GameRuleSet.kt` 封装《星布谷地》动作目录、组合键规则、自定义截图标点覆盖与动作预览；保留 `PcPetitPlanetCatalog` 与 `ProfileRepository` 完全兼容。
   - 新增 `feedback/FeedbackEngine.kt` 定义 `FeedbackEvent`（含触觉动作反馈、模式切换反馈与预留自适应扳机阻力反馈）及 `DefaultFeedbackEngine`（委托 `HapticsManager`，对不支持扳机阻力的设备/API 诚实返回 `UNSUPPORTED`）。
3. **阶段三 · Mapping Engine 与 Touch Engine 内部解耦**：
   - 新增无坐标 `mapping/MappingSession.kt`（消费标准化输入 + 游戏规则，输出纯语义 `MappingCommand`）。
   - 新增无品牌 `touch/TouchExecutionSession.kt`（持有 `ContentRect`、左右摇杆处理器、菜单光标控制器与 `TouchEventDispatcher`，消费 `MappingCommand` 与屏幕触控目标）。
   - 现有 `GameMappingRuntime` 保留为统一外观编排器（Facade），内部组合 `MappingSession` + `TouchExecutionSession` + `FeedbackEngine` + `PetitPlanetGameRuleSet`，对外签名、JSON 线协议、游戏手感与现有 113 项测试全部保持 100% 兼容。
4. **阶段四 · 自动化边界守护**：补充单测分别独立验证五大引擎，并增加源码级 import 边界守护测试，防止后续改动重新引入跨层反向耦合。
