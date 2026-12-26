# P0 输入权限与连接验收 · 2026-12-15

**通过范围为 AOSP Android 13 API 33，构建 TE1A.220922.034，x86_64 模拟器，Shizuku 13.6.0 / API 13，ADB shell。**

* 改动位于 app/build.gradle.kts、MainActivity.kt、privilege 下的 IInputSession.aidl、ShizukuManager.kt、ShizukuUserService.kt、PermissionChecker.kt、InputManagerBridge.kt，以及 PermissionCheckerTest.kt、tools/device_ui.py、docs/ENGINE_REVIEW.md 和本报告。
* 复用 ShizukuProbe 的实时授权检查和回调。独立 Binder 连接带 8 秒超时、死亡监听、1 秒复查与手动重连。UserService 清除调用方身份，以实际进程 UID/PID 查询权限，并校验系统 input Binder、接口描述符、注入方法签名。无 Manifest 注入权限，不调用游戏。
* Gradle assembleDebug、testDebugUnitTest、lintDebug 成功，9 项单测通过（含权限组合和异常），Lint 0 错误 5 警告（2 处隐藏 API 风险、target SDK、备份规则和旧靶区 View）。releases/PetitPad-0.2.0-p0.apk 已验证 v2 签名，SHA-256 为 78C3D96D55D77E329ADEFF64C2637D48894AA9B5327710F62B2000F712D3353E。
* 模拟器实测从未启动到未授权，再经 Shizuku 授权弹窗获得 result=0。首次连接 PID 1780，ps 为 shell，UserService 返回 UID 2000、INJECT_EVENTS 已授予、IInputManager 可用。停止模拟器 Shizuku 后收到断开提示，子进程消失。重启后点验证得到新 PID 1915，同样通过。手动断开后进程消失。
* 服务已经死亡时 SDK unbind 报 Binder 不可用，已捕获，未阻塞重连。魅族 18 Pro 仅核对服务器进程与 shell 包授权，USB 断开，未计入应用验收。无真实权限受限 ROM 样本。
* 重测时指定 ANDROID_SERIAL，安装本阶段 APK 并运行 python tools/device_ui.py open show，按界面授权后运行 python tools/device_ui.py 验证输入服务 show。ADB 仅驱动测试 UI。下一步在独立接收应用验证 P1，当前结果不代表已送达事件。
