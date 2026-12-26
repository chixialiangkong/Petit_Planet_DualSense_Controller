# Android 13 分发实验

环境为 AOSP API 33 TE1A.220922.034，720×1280，密度 240，Shizuku 13.6.0，独立靶场 io.petitpad.receiver。代码没有读取游戏进程或阻断设备输入。

## 实时路径未通过

* 在 Space 所在的小窗按下后，按键窗口收到 CANCEL，靶场只有约 4 ms 的 DOWN/UP。通过模拟器触摸硬件 event mouse 重复，仍收到 CANCEL。窗口分离、非模态、不抢焦点和 SPLIT_TOUCH 都无法阻止这一行为。
* 对照实验把 CANCEL 后的释放推迟到 1.3 秒。手指抬起之后，系统拒绝后续 MOVE 及清理。靶场没有收到完整 UP。该实验分支已经移除。原始记录见 P2_DISPATCH_API33.txt 的 dt=792802、878523。
* [AOSP 13 InputDispatcher.cpp](https://android.googlesource.com/platform/frameworks/native/+/android-13.0.0_r1/services/inputflinger/dispatcher/InputDispatcher.cpp) 的 findTouchedWindowTargetsLocked 按显示器存储当前触摸状态，新的 DOWN 与已有按下冲突会触发取消，旧设备的 UP 能改变活动状态。触点位于屏幕上部，小窗位于底部，排除了点落在自己窗口上的情况。临时设置 NOT_TOUCHABLE 无法修复同一显示器上两条手势的冲突。
* 在专用模拟器用有时限的只读 getevent 观察一次触摸硬件事件，确认存在 TRACKING_ID 的开始与结束。读到抬手时间仍不能恢复已失效的系统触摸流。引擎未加入设备事件采集、独占或过滤功能。

## 可复现实验

1. 安装同一次构建的主 APK、receiver APK。开启 Shizuku ADB 并授权，允许主应用显示悬浮窗。在「输入」选择「触控靶场 · 松手后回放」。该模式只记录自身按键窗口的状态变化，全部松开后按时序发出触摸。回放期间请勿触屏。
2. 通过模拟器触摸屏按住 Space，松手后收到约 678 ms 的单点。点「双点」测试 W、Space 和 A 的交错组合。触点 0 回中后先抬起，触点 1 仍保持，再抬起并归零。
3. 在 720×1280 的 sdk_slim API 33 专用 AVD 安装 receiver-debug-androidTest.apk。执行 adb shell am instrument -w io.petitpad.receiver.test/io.petitpad.receiver.TwoFingerTest。该测试操作 W 和 Space 两个真实窗口，要求靶场收到不同 ID、目标坐标、MOVE 和完整顺序。已取得 W + Space replay PASS。本例先抬起触点 1，然后触点 0 回中。见 P2_DISPATCH_API33.txt 的 dt=1665984。
4. 旋转时退出当前会话，再打开靶场。横屏下中心从 (180,409) 变为 (320,230)，动作点从 (540,409) 变为 (960,230)，双点结束 active=0。见 P2_REPLAY_API33.txt。
5. 回放状态不等同于实时适配。此设备不能作为实时触控后端通过验收的依据。
