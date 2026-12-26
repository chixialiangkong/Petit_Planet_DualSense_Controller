# PetitPad Android 输入引擎架构审查（开发前，2026-12-15）

## 现状与选择

* Windows 主仓库 PetitPad 的 main 工作树已有未提交更改。Python 入口和 gamepad/daemon.py 驱动采样、帧组装、前台检查与状态清理，model.py 将不同控制器统一成 Button，profiles.py 描述厂商标签。bindings.py 的 ChordResolver 处理组合与长短按，sink.py 通过 ctypes 和 Win32 SendInput 输出键鼠，失焦或退出时有界重试释放。ui 为工作台，native 与构建脚本维持原状。
* BindingStore 的 bindings.json 为 schema 4，保存动作到组合键的 bindings、build_overrides 和 touchpad_swipes。先校验和迁移，再用临时文件、fsync 与 replace 保存。可复用按键逻辑标识、组合键优先级、按住状态差分、失焦释放与原子存盘设计。Windows VK、屏幕像素和手柄动作表不直接充当 Android 键码或触点配置。
* PetitPad/android 是 Java 原型，用 PadState、PadChordResolver、SharedPreferences 和无障碍手势。独立目录 PetitPad-Android 是非 Git 的 Kotlin/Compose 工程，已有手柄监测、触控靶区、ShizukuProbe、采样 AIDL 与左摇杆实验。采样 UID 和无障碍的回调不能证明系统键盘注入成功。
* 沿用独立工程、应用 ID 和原有授权入口，保留旧探针。单独的输入 UserService 不复用限时手柄采样进程。验收接收器使用另一应用 ID，不调用第三方游戏。

## 参考核对

[HJM Keypad 源码](https://github.com/114514hhha233/shizuku-keypad/tree/de3360a06c3c0edc2a166a1d7f3fb699f2025d22/app/src/main/java/com/example/shizukukeypad)（MIT，Copyright 2026 114514hhha233）只参考设计，未移植代码。

| 文件 | 观察与决策 |
| --- | --- |
| KeypadOverlay.kt | 独立窗口，不抢焦点、非模态、分指派发。目标重叠时需避免自触发，优先拒绝冲突位置，临时穿透要在异常路径恢复。 |
| ShizukuInjector.kt | BinderWrapper 访问输入服务、按键时间表、共用多点序列。这里改用 UserService 持有会话，避免应用进程访问隐藏接口。 |
| KeyModel.kt | KeyItem 有独立 ID、样式和类型，预设采用 JSON。规划将显示位置与输出位置分开并校验导入。 |
| JoystickPad.kt | 仅绘制杆盘与向量。死区、归一化和方向计算应可单独测试。 |
| OverlayService.kt | 前台通知、显示和隐藏、配置变化后重排。切换前必须释放已有输入。 |

[Shizuku API](https://github.com/RikkaApps/Shizuku-API/tree/5ab1d6f844ca6d24fff691bdaa3bc44c308ce1ca) 确认 13.1.5、非守护 UserService、AIDL destroy 编号 16777114 和权限回调。保留现有 API/provider 13.1.5。按 [AGP 9.4 兼容表](https://developer.android.com/build/releases/agp-9-4-0-release-notes) 使用 SDK 37、Gradle 9.8.2、JDK 21。现有 Compose 插件 2.2.10、BOM 2025.02.00 和 Activity 1.10.1 通过基线 assembleDebug 与 testDebugUnitTest。首次离线缺 collection-jvm，正常联网构建已通过。

## 开发与验收顺序

1. P0 复用授权监听。服务端清除传入 Binder 调用身份后核验实际 shell UID、进程权限和 [IInputManager](https://github.com/aosp-mirror/platform_frameworks_base/blob/android-13.0.0_r1/core/java/android/hardware/input/IInputManager.aidl) 接口，客户端复核服务器权限。拒绝权限不足、过期连接与 ROM 不兼容情况。实测建立、断开、恢复，P0 不发送按键。
2. P1 独立接收应用验证按键时间、修饰、长按、重复与释放。路由只发送逻辑操作，服务端串行维护已送出的状态，客户端死亡时清理。
3. P2 同一会话维护指针 ID 和索引，验证至少双点、八方向、回中与旋转。按 [WindowManager 规则](https://developer.android.com/reference/android/view/WindowManager.LayoutParams) 验证遮挡和触摸取消，不读取或拦截原始事件。
4. P3 Compose 编辑与独立游戏按键窗口分离，验证编辑、布局和异常清理。
5. P4 按包名保存带版本的本地 JSON，统一路由。Auto 仅使用用户确认的配置。系统接受事件与目标应用响应分别验收。

本次开发前检测到魅族 18 Pro，Android 13 / Flyme 10.5.0.1A，Shizuku 13.6.0。ADB 启动服务器后进程为 shell。尚需独立验证输入 UserService，不能据此通过 P0。
