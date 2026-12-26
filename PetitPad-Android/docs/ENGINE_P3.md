# P3 悬浮键盘和编辑器 · 2026-12-15

验收环境为 Android 16 API 36 模拟器、Shizuku ADB、自有靶场。主包 releases/PetitPad-0.2.3-p3.apk 搭配 Receiver-p2.apk。

* 改动包括 app 版本、Manifest、MainActivity、presentation/KeyboardEditor.kt、profile/KeyboardLayout.kt 和 Geometry.kt、data/LayoutStorage.kt、overlay/KeyboardOverlay.kt、ShizukuManager 的错误提示、两指测试位置及 tools/emulator_fingers.mjs。
* 独立 Compose 编辑界面与游戏态小窗分离。可选 WASD、QWERTY、方向键、动作和自定义，通过复制添加键。文字、图片、图形、位置、透明度、旋转、尺寸、显示状态和布局锁定写入本地 JSON。相同键码按独立按键计数。按住有颜色变化，结束和锁定按钮有独立窗口。
* 两个 APK 和 14 项单元测试通过。模拟器上拖动 W、切换圆形、旋转约 44°、复制和锁定，保存后实际显示两个旋转按键。用两个模拟触点按住两份 W，仅一组 DOWN 和 UP，持续 954 ms。另测解锁、删除、隐藏、切换预设、图片选择和缩放。QWERTY 显示 59 个按键和 2 个控制窗口，Shift + Q 修饰状态正确。见 P3_KEYS.txt。
* 试验中将图片 W 移至 A 上后，中心点击落到 A。加入中心遮挡校验，调整 WASD 为方向排列。重建后默认布局键盘回归通过。实时按住 W+D+Space，收到斜向和动作双点，最终回中清零。
* 限制包括旋转改变外观，窗口热区仍为正方形。布局可存在边缘重叠。编辑器是比例预览，跨方向需检查位置。未覆盖每种图片格式与厂商悬浮窗数量限制。下一阶段加入多游戏配置、模式选择和本地导入导出。
* 另补测魅族 18 Pro Flyme 10.5.0.1A。已安装主包及靶场，已有 Shizuku 授权，验证进程 PID 19702、UID 2000、INJECT_EVENTS 和 IInputManager 通过。悬浮窗未授权，未计入实机按键或触摸验收。
