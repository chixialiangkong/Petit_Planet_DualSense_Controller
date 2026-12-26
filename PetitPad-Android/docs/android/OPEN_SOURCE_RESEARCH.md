# 开源项目源码调研报告（GitHub 实仓核查）

> 核查日期：2026-12-21  
> 调研方式：在独立临时目录（非主工程目录）浅克隆或稀疏拉取上游仓库并配合 GitHub API 核验默认分支、最近提交、许可证与核心源码文件。未向主工程直接复制任何未经许可检查的源码。

---

## 1. 调研总览表

| 项目 | 可访问性 | 维护状态（最近推送） | 参考 Commit（HEAD） | 许可证 | 采用结论 |
|---|---|---|---|---|---|
| [easton57/JoynCon](https://github.com/easton57/JoynCon) | 可访问 | 活跃维护（2026-12-04） | `b7b2df3c04` | Apache-2.0 | **借鉴后台 evdev 与异步 `IInputManager` 注入设计**；不引入 uinput 虚拟手柄与 Joy-Con 合并 |
| [MuntashirAkon/libadb-android](https://github.com/MuntashirAkon/libadb-android) | 可访问 | 活跃维护（2026-12-14） | `5c2acd4a0b` | GPL-3.0 / Apache-2.0（多模块） | **继续复用项目内已有 `libs/libadb-android-3.1.1.aar`**，不重复引入依赖 |
| [RikkaApps/Shizuku](https://github.com/RikkaApps/Shizuku) | 可访问 | 活跃维护（2025-06-18） | `b844bc491f1790c72328e1a8e5b2349f8978f0ea` | Apache-2.0 | **借鉴设计**：mDNS 本机端口占用校验 + 前台配对通知流程；不复制代码 |
| [RikkaApps/Shizuku-API](https://github.com/RikkaApps/Shizuku-API) | 可访问 | 活跃维护（2026-11-19） | `5ab1d6f844ca6d24fff691bdaa3bc44c308ce1ca` | MIT | **继续复用官方依赖 `13.1.5`** 作为可选外部权限后端 |
| [king0929zion/Zploy](https://github.com/king0929zion/Zploy) | 可访问 | 近期实验项目（2026-08-10） | `46c74214d903503a538bd9e397478e0a77ddc6c0` | **无许可证声明** | **严禁复制源码**；核实其依赖 API 34 `setMotionEventSources`，Android 13 不可用 |
| [gufarina/tapanchor](https://github.com/gufarina/tapanchor) | 可访问 | 近期维护（2026-10-20） | `646c5111da059c1796837bc13fba6b68f0a0c3ab` | MIT | **仅作风险警示参考**：`EVIOCGRAB` 在 Android 13 OEM SELinux 下易被拒且仅处理 `EV_KEY` |
| [Genymobile/scrcpy](https://github.com/Genymobile/scrcpy) | 可访问 | 极活跃（2026-12-20） | `3d624f8bab1295f3e8afc104296024128f62189a` | Apache-2.0 | **借鉴触点生命周期与 `IInputManager` 封装设计**；不整体引入桌面端组件 |
| [Shyri/TouchMapper](https://github.com/Shyri/TouchMapper) | 可访问 | 已停更（2019-06-18） | `9226695b25c663c0dedf0a7f5a59709cf5eaacfb` | GPL-3.0 | **不复制源码（GPL 传染）**；仅分析旧 IME 方案与摇杆未完成教训 |
| [emanuele-f/TouchInjector](https://github.com/emanuele-f/TouchInjector) | 可访问 | 已停更（2021-05-18） | `ce1881e0500b0be341304e73d12e5aacb3c76c4e` | GPL-3.0 | **不复制源码（GPL 传染）**；参考圆形摇杆先落中心再滑动的思路 |
| [keymapperorg/KeyMapper](https://github.com/keymapperorg/KeyMapper) | 可访问 | 极活跃（2026-12-19） | `cd424557cb24811b0a1ef643ab4d0a9e13e96bd3` | GPL-3.0 | **不复制源码（GPL 传染）**；借鉴组合键/长按状态机与权限向导体验 |
| [libsdl-org/SDL](https://github.com/libsdl-org/SDL) | 可访问 | 极活跃（2026-12-20） | `03fdc8b66147db0ebfef0b6fb6ea052d004c91b0` | Zlib | **不引入原生 SDL 库**（避免 JNI 体积与维护膨胀）；采用轻量 Kotlin VID/PID 设备注册表 |
| [aosp-mirror/platform_frameworks_base](https://github.com/aosp-mirror/platform_frameworks_base) | 可访问 | 镜像已归档（2025-11-12） | `1cdfff555f4a21f71ccc978290e2e212e2f8b168` | Apache-2.0 | **权威 API 核对依据**：确认 API 33 vs 34+ 边界与隐藏输入接口签名 |

---

## 2. 逐项源码深度核查

### 2.0 easton57/JoynCon (`b7b2df3c04`) & MuntashirAkon/libadb-android (`5c2acd4a0b`)
- **JoynCon 核心文件**：
  - `app/src/main/cpp/joyncon_native.cpp`：在 UID 2000 进程读取 `/dev/input/eventN` 原始 `EV_KEY` / `EV_ABS` / `EV_SYN`，缓存每轴 `min`/`max` 并在线程退出时关闭 fd（同时在注释中明确说明部分 OEM ROM 的 SELinux 会拦截 `EVIOCGRAB`）。
  - `app/src/main/kotlin/com/eastonseidel/joyncon/shizuku/InputInjector.kt`：反射调用 `IInputManager.injectInputEvent(event, INJECT_INPUT_EVENT_MODE_ASYNC = 0)` 实现非阻塞系统注入。
- **采用结论**：借鉴其非阻塞异步注入（`MODE_ASYNC = 0`）、`EV_SYN SYN_REPORT` 帧同步合批与输入设备可读性前置检测；避免引入 `EVIOCGRAB` 与 `uinput` 虚拟手柄（降低 OEM SELinux 拒绝风险）；复用 PetitPad 已有的 `libadb-android-3.1.1.aar` 作为本地 ADB 传输层。

### 2.1 RikkaApps/Shizuku (`b844bc49`)
- **核心文件与函数**：
  - `manager/src/main/java/moe/shizuku/manager/adb/AdbMdns.kt`：`onServiceResolved()` 先比对 `NetworkInterface.getNetworkInterfaces()` 本地网卡地址，再执行 `isPortAvailable(port)`（尝试 `ServerSocket().bind(InetSocketAddress("127.0.0.1", port), 1)`，抛出 `IOException` 才确认端口已被本机 `adbd` 占用）。
  - `manager/src/main/java/moe/shizuku/manager/adb/AdbPairingService.kt`：使用 `NotificationManager.IMPORTANCE_HIGH` + `RemoteInput` 快捷回复触发 `AdbPairingClient(host, port, code, key).start()`；配对成功停止发现并更新为成功通知，失败保留重试通知。
  - `manager/src/main/java/moe/shizuku/manager/adb/AdbKey.kt`：RSA 密钥持久化与 TLS 证书管理。
- **与 README 差异**：无明显夸大；重启后仍需无线调试重新连接，无法绕过 Android 安全策略实现纯后台无感自启。
- **采用结论**：在 PetitPad `LocalDiscovery` 中增加本机回环端口监听确认与服务去重，避免多网卡/同局域网误选其他设备端口；通知回复采用独立 `PairingNotificationManager` 满足产品文案与 Android 13 权限降级。

### 2.2 RikkaApps/Shizuku-API (`5ab1d6f8`)
- **核心文件与机制**：Binder 监听（`addBinderReceivedListenerSticky`、`addBinderDeadListener`）、授权回调（`OnRequestPermissionResultListener`）、非守护 `UserServiceArgs` 与保留 `destroy` 事务码 `16777114`。
- **采用结论**：主工程已引入 `dev.rikka.shizuku:api/provider:13.1.5`（MIT），保留作为外部兼容模式，并在 `ActivationManager` 中统一纳管其授权检测、Binder 死亡恢复与状态转换。

### 2.3 king0929zion/Zploy (`46c74214`)
- **核心文件与函数**：
  - `app/src/main/java/com/zploy/app/ZployAccessibilityService.java`：`setJoystickCapture()` 直接调用 `info.setMotionEventSources(capture ? InputDevice.SOURCE_JOYSTICK : 0)` —— **该接口为 Android 14 (API 34) 新增，Android 13 会抛出 `NoSuchMethodError` 被 `catch (Throwable)` 静默吞掉，导致 Android 13 无法后台捕获摇杆**。
  - `app/src/main/java/com/zploy/app/MappingEngine.java`：60Hz 定时轮询 `HandlerThread`，含 `JOYSTICK`、`CAMERA`（非线性曲线 `cameraCurve` 与边界回中）、`TAP`、`HOLD`。
  - `app/src/main/java/com/zploy/app/TouchSynthesizer.java`：维护 `LinkedHashMap<String, Active>`，从 `0..31` 分配空闲 `pointerId`，逐点移除保证 `actionIndex` 合法。
  - `app/src/main/java/com/zploy/app/InputInjectorService.java`：通过反射访问 `InputManagerGlobal`（Android 14+）或 `InputManager`（旧版）调用异步 `injectInputEvent(..., 0)`。
- **README / 源码与真机证据差异**：其 `TEST_REPORT.md` 明确写明 **未在任何真机或 Android SDK 环境下编译运行**，仅做过逻辑单测与语法解析；且无开源许可证。
- **采用结论**：**零代码复用**。其设计再次印证 Android 13 不能依赖无障碍 `setMotionEventSources`，必须坚持 PetitPad 的 Shell UID 2000 `evdev` 捕获路径；视角边界重定位与独立指针映射思路用 PetitPad 原创 Kotlin 实现。

### 2.4 gufarina/tapanchor (`646c5111`)
- **核心文件与函数**：
  - `app/src/main/java/com/tapanchor/app/hw/Reader.java`：用 `getevent -p` 按设备名称匹配 `/dev/input/eventN`；调用 `Os.open(node, O_RDONLY, 0)` + 反射 `libcore.io.Libcore.os.ioctlInt(fd, EVIOCGRAB)` 独占设备，仅解析 `type == EV_KEY`（不支持 `EV_ABS` 摇杆/模拟扳机）。
- **系统依赖与 SELinux 限制**：依赖 Shizuku shell 进程；对 `/dev/input/event*` 调用 `EVIOCGRAB` 在不同 Android 13 OEM ROM 上受 SELinux 与内核策略限制，且强占设备在服务崩溃时若未及时关闭 fd 可能导致系统失联；此外仅匹配设备名称容易错配同名的 Touchpad/Motion Sensors 节点。
- **采用结论**：不采用 `EVIOCGRAB` 独占方案；PetitPad 坚持 `getevent -i` 结合 `bus + vendor + product + name` 精确识别并排除 Touchpad/Motion Sensors 节点，支持双摇杆 `EV_ABS` 与按键 `EV_KEY`。

### 2.5 Genymobile/scrcpy (`3d624f8b`)
- **核心文件与函数**：
  - `server/src/main/java/com/genymobile/scrcpy/control/PointersState.java`：维护活跃触点表，固定单手势 `downTime`，精确映射 `ACTION_DOWN` / `ACTION_POINTER_DOWN` / `ACTION_MOVE` / `ACTION_POINTER_UP` / `ACTION_UP`。
  - `server/src/main/java/com/genymobile/scrcpy/control/Controller.java`：串行处理输入事件、坐标按显示尺寸/旋转变换，结束时自动释放残留触点。
  - `server/src/main/java/com/genymobile/scrcpy/wrappers/InputManager.java`：统一封装 `IInputManager` / `InputManagerGlobal` 反射注入。
- **采用结论**：作为多点触控状态机与串行调度正确性的行业参考基准，完善 PetitPad `PointerAllocator`、`PointerStateManager`、`TouchEventDispatcher` 与异常 `ACTION_CANCEL` 回收机制。

### 2.6 Shyri/TouchMapper (`9226695b`)
- **核心文件**：`CircleMapping.java`、`FPSJoystick.java`、`TouchSimulator.java`、`GameInputMethodService.java`。
- **源码实情**：基于 2019 年 Android IME（输入法服务）截获按键与摇杆，并通过本地 socket 转发给 `app_process` 服务端；`FPSJoystick.java` 第 38 行明文输出 `WARNING, FPSJoystick Implementation is not completed`，且按像素加 1 递增存在明显缺陷。
- **采用结论**：GPL-3.0 不兼容，且 IME 方案在现代全屏手游无焦点输入框时失效，不采用。

### 2.7 emanuele-f/TouchInjector (`ce1881e0`)
- **核心文件**：`VirtualStick.java`、`InputInjector.java`、`JoyconsIME.java`。
- **源码实情**：同样依赖 IME 捕获输入；`VirtualStick.moveTo()` 在首次激活时先在中心点发送 `touchDown`，再延迟推送 `touchMove`，有助于多数手游摇杆正确锚定初始圆心。
- **采用结论**：GPL-3.0 不兼容，不复制代码；PetitPad 已在自有 `MotionEventBackend` 与新 `LeftStickProcessor` 中采用“先落中心再滑动、回中先归位再抬起”的稳定策略。

### 2.8 keymapperorg/KeyMapper (`cd424557`)
- **核心目录**：`base/src/main/java/io/github/sds100/keymapper/base/system/accessibility/`（`BaseAccessibilityService.kt`、`BaseAccessibilityServiceController.kt`）、`sysbridge/`（`adb/`、`shizuku/`、`service/`）。
- **核查结论**：
  - 成熟实现了无障碍按键过滤、组合键、长按、双击、以及权限引导与自检恢复；近年来亦演进出 `sysbridge` 支持本地 ADB/Shizuku 桥接。
  - 核实边界：纯无障碍路径在 Android 13 无法捕获后台双摇杆，必须依赖系统桥接/Shell 路径。
- **采用结论**：GPL-3.0 不兼容，不复制代码；借鉴其清晰的权限状态诊断、分步引导和组合键/长按触发器设计原则。

### 2.9 libsdl-org/SDL (`03fdc8b6`)
- **核心文件**：`src/joystick/SDL_gamepad_db.h`（244,710 字节社区映射表）、`src/joystick/android/SDL_sysjoystick.c`。
- **引入评估**：
  - **体积与维护成本**：引入完整 SDL3 原生 `.so`（4 ABI）+ Java glue 会增加数 MB APK 体积与 NDK/CMake 交叉编译维护负担，且 Android 前台已有完整 `InputDevice` / `MotionRange`，后台仍需走 Shell `evdev`，SDL 无法突破 Android 13 非 Root 后台输入限制。
  - **实际收益**：仅需其标准化的手柄识别思路（VID/PID + 布局族 + 轴范围标准化）。
- **采用结论**：**不引入原生 SDL 依赖**；以纯 Kotlin 实现 `ControllerDeviceRegistry`，直接覆盖 DualSense / DualSense Edge / DualShock 4 / Xbox One / Xbox Series / Switch Pro / Switch 2 Pro / PXN-P50S 及标准 HID 手柄，零体积膨胀、100% JVM 可单测。

### 2.10 aosp-mirror/platform_frameworks_base (`1cdfff55`)
- **核心文件**：
  - `core/java/android/accessibilityservice/AccessibilityServiceInfo.java`：确认 `setMotionEventSources(int)` 自 API 34 (Android 14) 起引入。
  - `core/java/android/hardware/input/IInputManager.aidl`：核验 `injectInputEvent` 与 `injectInputEventToTarget` 参数/返回签名及 `INJECT_EVENTS` 权限要求。
- **采用结论**：作为版本分界与反射校验的权威规范依据；在连接验证期强制校验目标方法存在性与返回类型，避免厂商 ROM 裁剪接口后“校验通过却首键崩溃”。
