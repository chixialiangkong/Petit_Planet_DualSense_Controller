# Petit Planet Android 正式版改造变更记录（CHANGELOG）

> 最新版本：`1.0.0-rc6 (versionCode 18)`（2026-12-23）  
> 历史版本：`1.0.0-rc5 (versionCode 17)` → `1.0.0-rc4 (versionCode 16)` → `1.0.0-rc3 (versionCode 15)` → `1.0.0-rc2 (versionCode 14)` → `1.0.0-rc1 (versionCode 13)` → `0.4.2 (versionCode 12)`  
> 范围：仅改动 `PetitPad-Android` 工程与 `docs/android/` 文档，未改动 Windows 版 `PetitPad/` 与 `:receiver` 模块源码。

---

## 0. `1.0.0-rc6 (versionCode 18)` — 双引擎触控架构（Android 14+ 无障碍引擎 + 无线调试 ADB 引擎）、锚点屏幕适配、菜单虚拟光标与手柄震动

- **引擎一 · Android 14+ 无障碍引擎（推荐默认）**：
  - 新增 `touch/AccessibilityGestureScheduler.kt`：单流多点触控手势调度器（严禁并发重叠 `dispatchGesture()`），将左摇杆、右摇杆、工具、交互、菜单光标合并为统一时间片 `GestureDescription`，通过 `continueStroke()` 保证段间起点终点精确衔接，并带代际令牌防取消/过时回调污染。
  - 升级 `backend/PadProbeService.kt` 与 `res/xml/probe_accessibility.xml`：支持前台游戏窗口识别（`TYPE_WINDOW_STATE_CHANGED | TYPE_WINDOWS_CHANGED` + `FLAG_RETRIEVE_INTERACTIVE_WINDOWS`，不读取应用隐私内容 `canRetrieveWindowContent="false"`）、按键去重监听（`onKeyEvent` 过滤 `repeatCount > 0`）、API 34+ 摇杆监听（`setMotionEventSources(SOURCE_JOYSTICK)` + `onMotionEvent`）、息屏与手柄断连自动释放重连，与无线调试引擎共享同一套 `GameMappingRuntime`。
- **双引擎统一管理与严格互斥切换**：
  - 新增 `touch/TouchEngineManager.kt`：支持 `自动选择（默认）/ 无障碍模式（推荐）/ 无线调试模式（兼容）`，按真实系统版本、权限、服务与输入能力综合决策，执行 7 步安全切换并保证两个引擎绝不同时输出触控。
- **手机与平板锚点屏幕适配**：
  - 升级 `profile/ScreenCoordMapper.kt`：新增 9 锚点（`TOP_LEFT`～`BOTTOM_RIGHT`）+ 高度/短边/等比缩放策略、`ScreenLayoutProfile`（标准手机/全面屏手机/超长屏手机/平板/自定义）、圆形左摇杆半径保护、动态右摇杆安全滑动区与校准偏移。
- **菜单虚拟光标与手柄震动反馈**：
  - 新增 `mapping/MenuCursorController.kt` 并接入 `GameMappingRuntime`：`R3` 开关菜单虚拟光标（进入自动释放移动与镜头触点），左摇杆移动光标、`A` 点击、`B` 退出、右摇杆列表滑动。
  - 新增 `controller/ControllerHaptics.kt`：基于 `InputDevice.vibratorManager` 仅驱动实体手柄马达（绝不冒用手机震动），支持开关、强度与节流防抖。
- **UI 与品牌展示**：对外展示名称统一更新为 `Petit Planet`（保留 `io.petitpad.poc` 包名兼容覆盖安装），首页新增双引擎切换、Android 14+ 免无线调试一键开启无障碍流程、实时屏幕布局/分辨率/比例与暂停/恢复映射控制。
- **测试覆盖**：新增 `DualEngineAndScreenAdaptationTest.kt`，覆盖双引擎互斥、单流手势轨迹连续性回归、13 种手机与平板分辨率、R3 菜单虚拟光标与手柄震动节流。

---

## 0.0 `1.0.0-rc5 (versionCode 17)` — 后台 evdev `EV_SYN` 同步 + `scrcpy` 级异步触控注入 + 统一 `TouchBackend`

- **触控注入链路加固（参考 `scrcpy/InputManager.java` 与 `JoynCon/InputInjector.kt`）**：
  - `InputManagerBridge` 为所有注入 `MotionEvent` 显式调用 `InputEvent.setDisplayId(0)`，触控流采用非阻塞 `INJECT_INPUT_EVENT_MODE_ASYNC (0)`，并在严格确认目标游戏处于前台的前提下为 UID 定向触控提供安全的 `injectInputEvent(..., ASYNC)` 回退，避免 Flyme 游戏模式或手势边缘导致会话被单帧误杀。
  - `ShizukuUserService.sendTouchFrame()` 全面切换至 `input.sendTouch(...)`。
- **后台 evdev 输入同步与能力前置检查（参考 `JoynCon` 与 Linux evdev）**：
  - `EvdevLineParser` 新增 `syncOnSynReport = true` 帧同步模式，在收到 `EV_SYN SYN_REPORT` 时将同帧 `ABS_X`+`ABS_Y` 合批为单次左/右摇杆事件，消除斜向移动半帧抖动，并在 `SYN_DROPPED` 时触发安全重同步与全清零。
  - `GamepadReader.stream()` 在读取 `/dev/input/eventN` 前显式检测设备存在性与可读性，遇权限/SELinux 拒绝返回明确提示（不修改 SELinux、不虚构成功）。
- **统一触控后端接口与最小验证工具**：
  - `TouchEngine.kt` 新增 `TouchBackend` 接口与 `DispatcherTouchBackend` 实现。
  - `ControllerTestActivity` 增加单点、连续拖动、双点并发、五点并发乱序释放自检按钮、延迟读数（Avg/P95/P99）及「清理全部触点」按钮。
- **测试与调研文档**：更新 `OPEN_SOURCE_RESEARCH.md` 补充 `easton57/JoynCon (b7b2df3c04)` 与 `MuntashirAkon/libadb-android (5c2acd4a0b)` 核查；总单元测试数达到 **82/82 通过**。

---

## 0.0 `1.0.0-rc4 (versionCode 16)` — 《星布谷地》全触控手游模式 + 真机 evdev 十六进制轴解析与横屏修复

- **新增全触控手游模式（`pcFullTouch`）**：
  - 针对安卓手游版《星布谷地》不响应键盘 `KeyEvent` 的真机反馈，升级 `PcPetitPlanetCatalog`、`MappingTuning`、`ProfileCodec` 与 `GameMappingRuntime`，支持 **100% 纯多点触控 `MotionEvent` 输出**：左摇杆 360° 虚拟摇杆拖拽（左下角默认 `0.16, 0.74`，半径 `0.13`）+ 右摇杆 60/90/120Hz 平滑视角滑动 + 全部核心/菜单/建造动作触控点输出，并自动应用用户在 `PadEditor` 截图标定的自定义按键坐标覆盖。
  - 首页《星布谷地》卡片新增一键切换三档模式：**全触控手游（推荐）** / **PC混合（键+触）** / **纯键盘模式**；`PadEditor` 新增 **「在截图上定位左摇杆中心」** 工具。
  - 解除实体手柄映射对 Android 16 的误限（屏幕触控悬浮窗仍保留 Android 16 限制，实体手柄多点触控在 Android 13–16 直接可用）。
- **修复真机 evdev 十六进制轴解析与 `-v15` 头校验**：
  - `GamepadEvdevIdentity` 同时解析 `getevent -i` 输出的命名轴（`ABS_*`）与十六进制轴编码（`0000`～`0039`），修复 Xbox（`0..65535`）与第三方手柄轴范围读取为空导致的归零错乱，同时严格过滤触控屏/触控板（`0035`/`0039`）。
  - `GamepadReader` 使用 `matchesExpectedHeader()` 校验 `getevent -v15 -l` 轻量头，修复非白名单标准 HID 手柄 5 秒超时问题。
- **修复后台 Service 横屏窗口尺寸滞后**：`OverlayService.computeContentRect()` 根据 `Display.rotation` 校正部分 ROM（如 Flyme/MIUI）后台服务返回竖屏宽高的问题。
- **测试扩充**：`PcPetitPlanetSchemeTest` 新增全触控手游零 `KeyEvent` 并发测试、自定义截图标点覆盖测试与真实 `getevent -i`/`-v15` 十六进制解析测试，总单测数提升至 **81/81 通过**。

---

## 0.1 `1.0.0-rc3 (versionCode 15)` — 完整集成 PC 版《星布谷地》30 项手柄映射方案（手机+手柄独立运行，无需电脑）

- **新增** `mapping/PcPetitPlanetScheme.kt`：完整移植 PC 版 PetitPad（`gamepad/bindings.py`）的《星布谷地》30+ 项核心/菜单/建造动作表（`PcPetitPlanetCatalog`）与 `PcChordResolver` 组合键防误触状态机（`350ms` 长短按互斥、修饰键先松手防误触、`RB+X` 优先于 `LB+X`、建造模式 3 组工具循环：`道路/印花`、`河流`、`山体`、`RB+LT` 撤销 `Ctrl+Z`、`RB+RT` 重做 `Ctrl+Shift+Z`）。
- **新增手机混合适配**：在 `PcPetitPlanetCatalog` 中为手机端《星布谷地》提供混合输出（右摇杆 60/90/120Hz 平滑视角滑动 + 使用工具/冲刺/背包/场景退出归一化触点 + 其余全套键盘与组合键），同时支持一键切换为纯键盘输出或回退自定义单键映射。
- **更新** `profile/GameProfile.kt` 与 `profile/ProfileRepository.kt`：`MappingTuning` 新增 `pcSchemeEnabled` 与 `pcHybridTouch` 字段，`GameProfile.planet()` 默认开启 PC 版 30 项完整方案（手机混合适配）；从 v1 旧配置迁移时保持 `pcSchemeEnabled = false`，不改变老用户原有单键配置。
- **更新** `mapping/GameMappingRuntime.kt`：端到端接入 `PcPetitPlanetCatalog` 与 `PcChordResolver`，支持 `needsTick` 按需驱动 350ms 长按定时器、多键组合（`Ctrl+Z` / `Ctrl+Shift+Z`）引用计数发键、建造模式长按 `←` 切换防重复触发与断连 `releaseAll()` 全清零。
- **更新** `MainActivity.kt` 与 `presentation/PadEditor.kt`：首页与键位编辑页新增「PC版《星布谷地》30项完整方案」开关与「手机混合适配 / 纯键盘模式」快捷切换，并修正 `PadEditor` 文案为多品牌蓝牙/USB 手柄。
- **更新** `app/proguard-rules.pro` 与 `app/build.gradle.kts`：保留 PC 方案核心符号，版本升级为 `1.0.0-rc3 (versionCode 15)`。
- **新增** `PcPetitPlanetSchemeTest.kt`：7 组全链路单元测试，总单元测试数提升至 **79/79 通过**。

---

## 1. 新增与修改模块清单（rc1 / rc2 基础）

### 1.1 权限激活与内置 ADB（`io.petitpad.poc.activation` / `io.petitpad.poc.local`）
- **新增** `activation/ActivationState.kt`：18 状态枚举 `ActivationState`、`ActivationBackendMode`、`ActivationSnapshot` 与一次性 `ActivationEvent`。
- **新增** `activation/ActivationBackend.kt`：定义 `ActivationBackend` 与 `AdbActivationBackend`（环境检查、无线调试与 Wi-Fi 状态读取、mDNS 发现、SPAKE2 配对、`LocalSession` 权限与定向注入校验、外部 Shizuku 兼容检查、凭据管理）。
- **新增** `activation/ActivationManager.kt`：基于 Kotlin 协程 + `StateFlow` / `SharedFlow` 的统一状态机，支持单飞互斥、会话代际防乱序回调、凭据复用、有限次数指数退避恢复、断连/权限撤销立即退出 `ACTIVE`、`ActivationRuntime` 进程单例。
- **新增** `activation/SuccessFeedbackDialog.kt`：共享绿圆白勾约 400ms 动画与单次触觉反馈弹窗，严格区分「配对成功」与「激活成功」触发条件，遵循系统动画与深浅色设置。
- **新增** `activation/ActivationWizardActivity.kt`：5 步首次激活向导（带 5 步视觉圆点进度条、已完成自动勾选、机型适配教程、通知栏/应用内配对、上下文一键修复卡片、`ConnectivityManager.NetworkCallback` 实时 Wi-Fi 监听、`onNewIntent` 通知回流无缝衔接、第 5 步激活完成直达手柄测试与连接）。
- **更新** `local/LocalDiscovery.kt`：新增 `LocalEndpointValidator` 本机回环端口占用校验、服务名去重、超时释放与 `isWifiConnected()`。
- **更新** `local/LocalAdb.kt`：新增 `LocalPorts.pairingCode()` 严格 6 位保留前导零校验、`hasKeyPair()` 与 `clearCredentials()`（删除 Android Keystore 密钥对与偏好）。
- **更新** `local/PairingReply.kt`：按产品规范统一通知标题/正文/输入提示/按钮，使用 `CharArray` 即用即清、绝不记录配对码，成功后清理输入通知并推送回流通知，实时回告 `ActivationRuntime`。
- **更新** `local/LocalSetupActivity.kt`：保留旧入口兼容性，无感转发至 `ActivationWizardActivity`。

### 1.2 手柄适配与核心映射引擎（`io.petitpad.poc.controller` / `io.petitpad.poc.backend` / `io.petitpad.poc.mapping`）
- **新增** `controller/ControllerDeviceRegistry.kt`：多品牌 VID/PID 设备注册表（DualSense / DualSense Edge / DualShock 4 / Xbox One / Xbox Series / Xbox Elite 2 / Switch Pro / Switch 2 Pro / PXN-P50S / 标准 HID），区分布局族、轴偏好与伴生节点过滤。
- **新增** `controller/ControllerInputSource.kt`：统一 `GamepadButton`、`CaptureChannel`、`UnifiedGamepadSample` 与 `ControllerNormalizer`。
- **新增** `backend/GamepadEvdevIdentity.kt`：支持蓝牙 (`0005`) 与 USB (`0003`) 多品牌 evdev 发现与 `ABS_*` 轴范围解析，过滤 Touchpad/Motion Sensors 节点（保留 `DualSenseIdentity` 完整兼容）。
- **更新** `controller/ControllerMonitor.kt`：集成多品牌识别、连接方式识别与实时事件频率（Hz）统计。
- **新增** `mapping/StickAndTriggerMath.kt`：`LeftStickProcessor`（径向死区 `0 <= d < 1` + 线性/非线性曲线）、`RightStickCameraProcessor`（基于 `dt` 相对视角滑动 + 独立 XY 灵敏度 + 反转 Y + 边界平滑重定位）、`TriggerProcessor`（模拟/数字迟滞防抖）。
- **新增** `mapping/ActionMappingEngine.kt`：支持单击/按住/长按/组合键与《星布谷地》建造模式切换及全状态安全释放。

### 1.3 多点触控、屏幕坐标与安全迁移（`io.petitpad.poc.touch` / `io.petitpad.poc.profile`）
- **新增** `touch/TouchEngine.kt`：`PointerAllocator`（≥5 并发、防重复 DOWN / 非法 UP / 过早复用 ID）、`TouchEventDispatcher`（串行调度 + 安全 `MOVE` 合并 + `LatencyTracker` P95/P99 延迟统计）、`RefreshRateOption`（60/90/120Hz）、`MixedTouchMode`。
- **新增** `profile/ScreenCoordMapper.kt`：以实际游戏内容区域 `ContentRect(left, top, width, height)` 归一化/还原坐标，兼容多种屏幕比例、刘海/挖孔、导航栏与黑边。
- **更新** `profile/GameProfile.kt`、`profile/ProfileRepository.kt`：升级支持 `schema=2`（包含死区、灵敏度、曲线、扳机阈值、刷新率与建造模式覆盖），完全兼容读取 `schema=1`，升级前自动备份、原子写盘、幂等迁移，损坏时优先从备份恢复或交由用户确认恢复默认。

### 1.4 UI、测试页、诊断页与安全加固
- **新增** `presentation/PetitPadTheme.kt`：支持系统深色/浅色主题与系统动画偏好检测。
- **新增** `presentation/ControllerTestActivity.kt`：可视化双摇杆（含死区圆环）、实时按键/扳机/频率、后台捕获证据与多点触控验证画布。
- **新增** `presentation/DiagnosticsActivity.kt`：设备/权限/服务/手柄状态总览、厂商后台限制指引、停止服务/撤销授权引导/删除凭据及脱敏诊断日志导出。
- **更新** `MainActivity.kt`：首页新增「权限服务状态卡片」（隐藏底层端口/Binder 细节）、配置损坏恢复提示、手柄测试与诊断入口及深浅色主题。
- **更新** `overlay/OverlayService.kt`：服务断开与权限错误实时同步 `ActivationRuntime` 与 `DiagnosticsLogBuffer`。
- **更新** `privilege/ShizukuUserService.kt`：新增 Binder 调用方 UID 校验（仅放行本应用 UID 与 shell/root UID）。
- **更新** `AndroidManifest.xml`：注册新 Activity（全部 `exported="false"`），新增 `ACCESS_NETWORK_STATE`。
- **新增** `app/proguard-rules.pro` & **更新** `app/build.gradle.kts`：开启 Release R8 混淆与资源压缩（保护 `LocalInputMain`、AIDL、`ShizukuUserService`、`InputManagerBridge`、`libadb`/`spake2`/`conscrypt`/`bcprov`），支持环境变量驱动的正式签名配置（绝不硬编码密钥）。

### 1.5 单元测试与交付文档
- **新增** `ActivationManagerTest.kt`、`MappingEngineTest.kt`、`TouchAndMigrationTest.kt`。
- **新增** `docs/android/` 下全部 9 份正式技术与验收文档。

---

## 2. 已知问题与待真机验证项

1. **当前构建环境无连接真机**（`adb devices -l` 为空），真机验收清单 `T01–T27` 全部标注为待真机验证，未勾选任何真机项。
2. **Release 正式签名密钥未配置**：当前环境未设置 `PETITPAD_KEYSTORE_PATH` 等环境变量，因此 `:app:assembleRelease` 产出的是 R8 混淆校验通过的**未签名 Release APK**（`app-release-unsigned.apk`），不可直接作为可安装正式版分发；配置环境变量或本地 keystore 签名后即可产出可安装签名正式版。
3. **Android 13 后台摇杆边界**：Android 13 不具备 API 34 `setMotionEventSources`，后台捕获依赖 UID 2000 shell 输入节点；不同 OEM ROM 对 `/dev/input/event*` 的 SELinux 策略存在差异，需按机型实测。
4. **原生手柄重复输入**：无 `EVIOCGRAB` 独占时，部分原生支持手柄的游戏可能同时收到系统手柄事件与映射输出，需在《星布谷地》真机探索与建造场景实测确认。
