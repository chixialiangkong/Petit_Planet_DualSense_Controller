# Android 输入与触控研究

## 控制器采集

1. Activity 的 `dispatchKeyEvent` 和 `dispatchGenericMotionEvent` 用作拥有焦点时的基线。InputManager 的设备变化回调持续报告插拔，设备可见与输入事件可见是两个独立结果。
2. Android 13 可用经用户启用的无障碍 `onKeyEvent` 观察可到达的按键。PoC 返回 false 将按键交还系统。摇杆和模拟扳机通常是独立的 joystick MotionEvent，Android 13 的此回调不能采集它们。
3. Android 14 新增无障碍 `onMotionEvent` 和 `setMotionEventSources`。订阅 joystick 时系统会截走该来源的事件，前台游戏也可能收不到。本实验把它作为明确启用且自动到期的诊断选项。原生 Activity、无障碍按键和无障碍摇杆分别计数。
4. Shizuku 转发以 server 身份执行的 Binder 调用。应用授权、远端 UID、远端权限和目标 API 实际成功是不同证据。AOSP 13 在 InputManagerService 中分别检查 `INJECT_EVENTS` 与 `MONITOR_INPUT`。AOSP Shell 清单声明前者，未声明后者。该源码观察不能证明厂商系统具备同样权限，也不能证明任何一种 monitor 会交付完整的键和摇杆输入。
5. USB Host 工具可在用户授予设备访问权限后研究外部 USB 手柄。需要先实测接口占用、内核驱动是否需要释放、复合接口、USB 与蓝牙报告和拔插恢复。它可作为 Android 13 有线替代路线的独立实验。另一个可行方向是游戏官方原生手柄支持。聚焦 overlay 会改变焦点归属，本 PoC 无需 overlay。

[Android 控制器输入](https://developer.android.com/games/sdk/game-controller/controller-input) · [AccessibilityService](https://developer.android.com/reference/android/accessibilityservice/AccessibilityService) · [Shizuku API](https://github.com/RikkaApps/Shizuku-API) · [Android 13 InputManagerService](https://raw.githubusercontent.com/aosp-mirror/platform_frameworks_base/android-13.0.0_r1/services/core/java/com/android/server/input/InputManagerService.java) · [Android 13 Shell 清单](https://raw.githubusercontent.com/aosp-mirror/platform_frameworks_base/android-13.0.0_r1/packages/Shell/AndroidManifest.xml) · [USB Host](https://developer.android.com/develop/connectivity/usb/host)

## DualSense 基线

AOSP 13 的 Sony 054C:0CE6 layout 把 Cross/Circle/Square/Triangle 映射到 A/B/X/Y，Create/Options 映射到 SELECT/START，PS 映射为 MODE。左摇杆 X/Y，右摇杆 Z/RZ，扳机 LTRIGGER/RTRIGGER，方向帽 HAT_X/HAT_Y。PoC 根据设备实际声明的 MotionRange 选择轴，兼容替代轴，输出系统 raw keyCode、scanCode 和 motion source。模拟扳机缺失时允许显示数字扳机状态。Android 报告的 PS 与触摸板事件可能被系统处理或出现在关联输入设备，须逐设备、逐连接验证。当前结构预留触摸板字段。公开 InputDevice API 没有可靠的逐手柄 USB/蓝牙判定，USB Host 同型号匹配只作为线索。

[AOSP 13 DualSense key layout](https://raw.githubusercontent.com/aosp-mirror/platform_frameworks_base/android-13.0.0_r1/data/keyboards/Vendor_054c_Product_0ce6.kl) · [InputDevice](https://developer.android.com/reference/android/view/InputDevice)

## 触控证据

Phase 1 采用 SDK 的 `AccessibilityService.dispatchGesture` 测试单点、长按、滑动、同一窗口中两点独立移动与先后释放。多点在同一个 GestureDescription 中安排两条不同起止时间的 Stroke。服务接收、手势回调完成和靶区收到正确 MotionEvent 分别记录。续接使用的 `continueStroke` 可在后续阶段研究，实时摇杆映射仍需要验证触点续接、帧间节奏、异常取消和长按与实体触控冲突。Shizuku 实现了远端权限探针与限时 DualSense 输入采样。AOSP 的 `input tap/swipe` 可手工交叉检查 shell 到靶区是否可用，命令本身不能表达两点共存。

[GestureDescription.StrokeDescription](https://developer.android.com/reference/android/accessibilityservice/GestureDescription.StrokeDescription) · [Android 13 InputShellCommand](https://raw.githubusercontent.com/aosp-mirror/platform_frameworks_base/android-13.0.0_r1/services/core/java/com/android/server/input/InputShellCommand.java)
