# P1 键盘验收 · 2026-12-15

通过范围为 Android 13 AOSP 模拟器、Shizuku ADB、旧无障碍探针关闭、独立接收应用。未用实体键盘、第三方游戏或 Root。悬浮窗授权在专用模拟器上通过 appops 设置，手机须由用户在设置页授权。

* 改动涉及 settings.gradle.kts、app/build.gradle.kts、Manifest、MainActivity、privilege 的 AIDL、桥接、服务和连接管理，新增 input/KeyStateManager.kt、KeyEventBackend.kt、overlay/OverlayService.kt、KeyboardOverlay.kt、KeyStateTest.kt、receiver 模块和 tools/check_keys.py。
* 前台服务显示独立小窗口，经协程队列按顺序发给 UserService。服务端保存每键 downTime，维护修饰位、重复计数、逆序释放和失败重试。使用带 UID 的 IInputManager 接口，仅向靶场投递。独立 APK 记录 dispatchKeyEvent，展示状态、时长和时间戳。
* Gradle 两个 assembleDebug 和 app:testDebugUnitTest 通过，11 项测试。交付 releases/PetitPad-0.2.1-p1.apk、Receiver-p1.apk。安装两包，开启悬浮窗和 Shizuku 授权，点「打开键盘靶场」。模拟器运行 python tools/check_keys.py，结果见 P1_KEYS.txt。
* 11 键均收到。W 长按 750 ms，重复 1 至 3 共用 downTime 511435。锁定模式验证 W ↓、Shift ↓、W ↑、Shift ↑，中间 meta=65，结束清零。结束时自动释放锁定 A。接收源 257，设备 -1。
* 首次停止 Shizuku 导致 Shift 漏 UP。[启动器](https://github.com/RikkaApps/Shizuku/blob/master/starter/src/main/java/moe/shizuku/starter/ServiceStarter.java) 在 Binder 死亡后执行 System.exit，现增加退出钩子。重测 Shift 按下 373 ms 后收到 UP。强停应用时锁定 Ctrl 在 270 ms 后收到 UP，子进程退出。
* 已知限制：旧无障碍探针同时启用时，强停使系统输入过滤器也被移除，曾见两次 Ctrl UP，最后为空。未开启旧探针时重测严格配对。仅验证服务正常退出与应用死亡，不能保证特权进程遭 SIGKILL 后仍能投递。强制结束时目标已失焦也可能拒收。尚未验证其他 ROM。下一步为 P2 独立触摸靶场与多点压力测试。
