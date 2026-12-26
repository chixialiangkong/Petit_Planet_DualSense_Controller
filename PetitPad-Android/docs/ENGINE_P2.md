# P2 触控验收 · 2026-12-15

**通过范围为 Android 16 AOSP API 36，BE2A.250530.026.D1，Shizuku ADB UID 2000，自有触控靶场。** Android 13 仅支持松手回放，详见 P2_ANDROID13.md；14、15 和其他 ROM 尚未验收。

* 改动涉及 app 构建版本、MainActivity、privilege、overlay、input/MotionEventBackend.kt、PointerStateManager.kt、PointerStateTest.kt、receiver 构建与清单、TargetActivity.kt、两个靶场 Activity、TwoFingerTest.kt、tools/emulator_fingers.mjs 与本阶段记录。
* 维护接触顺序与可回收 ID，离开时先带上完整集合发送，下一帧再缩减。共用手势时间。WASD 合并向量，计算死区、限幅、插值和回中。窗口和注入目标按当前显示区域和系统栏计算，旋转时结束会话。旧版按键窗不抢焦点，触摸目标在独立区域。
* API 36 首次用 UID 限定触摸时系统检查了所有活动窗口，包括按键窗，拒绝跨 UID 组合。[Android 16 分发源码](https://android.googlesource.com/platform/frameworks/native/+/android16-release/services/inputflinger/dispatcher/InputDispatcher.cpp) 按设备分配状态，实时触摸改用 injectInputEvent，并复核前台任务和靶场焦点。焦点检查不能提供原子目标保证。按键和回放仍按 UID 投递。权限探测与实际会话使用独立服务标签，消除快速切换的解绑竞争。
* 构建主包、独立接收包及仪器测试 APK 成功，14 项单测通过。虚拟设备由本机 Android Emulator 的 sendTouch 驱动两根手指，真实点击 W 与 Space 窗口。接收应用在松手前已收到两个 ID、多个 MOVE，按顺序 POINTER_UP、回中、UP，持续约 961 ms。八方向分别收到上、下、左、右及四个对角位置，全部回中并清零。旋转后重新进入，横屏 W 从 (302,254) 到 (302,172) 再回中。键盘回归通过。日志见 P2_LIVE_API36.txt。
* Android 13 回放双指自动断言通过，返回与目标进程被强停时服务退出。未验证真实游戏响应、手机同时滑视角、其他用户窗口覆盖或特权进程遭强杀。下一阶段为可编辑布局和独立按键外观。
