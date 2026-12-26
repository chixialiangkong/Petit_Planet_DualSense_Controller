# P4 配置及双后端验收 · 2026-12-16

## 结论

已交付调试版 0.2.4-p4。自有靶场证明系统事件可以到达另一应用。没有对第三方游戏进行测试，不据此断言特定游戏支持键盘、真实手指与模拟触点可在同一游戏窗口内同时操作，或所有 ROM 均可用。

| 设备 | 实际验证 | 尚未覆盖或受限 |
| --- | --- | --- |
| 魅族 18 Pro，Flyme 10.5.0.1A，Android 13，1440×3200 | 主包和独立靶场已安装。Shizuku 13.6.0 ADB、UID 2000、悬浮键盘 11 键、W 长按 736 ms、重复 1–3、W / Shift 组合、锁定、结束释放、双点回放及 653 ms 单点回放 | 实时触控未启用。ADB 驱动屏幕按键，未做真人操作手感评估 |
| AOSP Android 13，TE1A.220922.034 | 授权、服务重连、强停清理、键盘、双指回放、旋转重开 | 直接按住虚拟键会触发 CANCEL，详见 [分发实验](P2_ANDROID13.md) |
| AOSP Android 16，BE2A.250530.026.D1 | 实时双点，八方向与回中，拖动摇杆、死区、多键，撤销悬浮窗权限，配置切换、重启与导入导出 | 真实 Android 16 手机及其他厂商系统未验证 |
| Android 14、15 | 未实测 | 不提供实时触控入口 |

## 实现与文件

* profile/GameProfile.kt、ProfileRepository.kt、Geometry.kt、KeyboardLayout.kt 与 data/LayoutStorage.kt、ImportExportManager.kt 负责本地 schema 1 JSON、包名隔离、原子替换、默认布局和系统文件选择器。选中包名保存到应用私有偏好。profile 文件位于 files/profiles，旧 keyboard.json 仅供初次迁移。
* presentation/GameProfileEditor.kt、KeyboardEditor.kt 与 MainActivity.kt 管理选择、编辑、测试和启动。input/InputRouter.kt 解析自动和手动模式、方向别名与触控槽位。应用按单个游戏选择一种后端，不在一次会话内混合键盘与触摸。
* overlay/OverlayService.kt、KeyboardOverlay.kt、TargetLifetime.kt、JoystickOverlay.kt、TouchReplay.kt 配合 input/MotionEventBackend.kt、privilege 下的 IInputSession.aidl、ShizukuUserService.kt、ShizukuManager.kt 和 InputManagerBridge.kt。独立窗口使用协程队列，服务内串行发送。方向区域插值并限制半径，拖动模式按幅度应用死区和灵敏度。碰到窗口中心重叠或触控目标被遮挡时拒绝危险布局。
* app 的 Manifest、构建配置、InputRouterTest.kt，receiver 模块及 tools 下的设备测试工具同时更新。Windows 项目未改动。

## 验证记录

* 最终 Gradle 离线构建包含主程序、靶场、仪器测试 APK、单测和两模块 Lint。16 项单测通过，主程序 0 错误 14 警告，靶场 0 错误 9 警告，主要涉及非公开接口、目标版本、备份规则、无障碍点击、预览构造函数和文本国际化。
* 为第二个自有目标使用 Gradle 参数 -PsampleTarget 构建 io.petitpad.receiver.sample。初始 Auto 未确认时没有启动入口。主靶场确认触控，摇杆中心改到约 26.28%，收到 X=189。第二包独立选择键盘，强停重启后仍选中 Sample，收到 Shift+W，返回桌面后服务退出。配置切换没有根据注入返回值判断兼容性。
* 经 Android 文件选择器导出、预览、重新保存 Sample 配置，字节级 SHA-256 一致。校验值为 13efb1b39b2ac134670f9a56c0c38951f3c701983a91401550daf9afd4391575。导入 schema 99 被拒绝，原文件校验值不变。该轮之后新增可选 analog 字段，缺省为 false。
* [真机键盘](P4_MEIZU_KEYS.txt)和[真机触控](P4_MEIZU_TOUCH.txt)记录接收端事件。测试手机已更新至最终构建，再次验证完整的双点回放，已结束窗口和输入会话。手机的 Shizuku 服务保持启动。
* [摇杆轨迹](P4_STICK_API36.txt)中死区内不启动手势，拖动改变目标位置，松开回中。[撤销权限](P4_CANCEL_API36.txt)时靶场收到 CANCEL，服务退出。该轮发现一次 MOVE 坐标超出设置半径，调整插值和终点采样后[重复 8 次](P4_RADIUS_API36.txt)，每次 DOWN / UP 配对，接收端整数坐标计算的最大偏移约 85.9 px，设定 86.4 px。最终[拖动摇杆加 Space](P4_ANALOG_MULTI_API36.txt)持续约 1 秒，两个 ID 独立释放。
* tools/check_keys.py 需前台为键盘靶场且使用默认 WASD 布局。真机显式传入 --device。各测试脚本通过 ANDROID_SERIAL 选择设备。Android 13 模拟器双点测试参见 P2_ANDROID13.md。Android 16 使用启用本地令牌认证的模拟器，运行 node tools/emulator_fingers.mjs <该模拟器的发现文件路径> 摇杆 Space，仅在对应靶场前台运行。

## 安装包与边界

两个 APK 经 apksigner 验证 v2 调试签名。SHA-256 如下。

| 文件 | SHA-256 |
| --- | --- |
| releases/PetitPad-0.2.4-p4.apk | 074DE74F16F125D51FA75E0871A646628FE08DE2042B7DD1FAFF658069EB6F4C |
| releases/Receiver-p4.apk | F777FBFC8A4A4EC12A6FACBD166DE318F8C34395D3336BA5BA496B849DDA9EB0 |

* Android 16 实时触摸使用非 UID 定向注入。服务检查前台任务，靶场还有焦点回调。切窗与注入之间存在竞态，系统弹窗或第三方覆盖层可能改变触摸目标。输入仅用于用户主动打开的会话。键盘和回放使用 UID 定向投递。
* 通知停止、屏幕关闭、应用退出、授权复查失败、服务死亡都有清理路径。无法保证特权进程被直接 SIGKILL、目标已离开前台或系统拒绝 UP 时，原应用一定收到释放事件。旧无障碍探针与新引擎不建议同时启用。
* 当前旋转时停止并释放，需重开。旋转后的按钮热区仍是矩形。游戏启动路径需要目标有可见的启动 Activity。没有修改游戏 APK、内存或反作弊机制。
* 后续优先验证 Android 16 厂商真机的实时摇杆、不同系统栏和全屏游戏坐标、14/15 的触摸流行为、休眠恢复、权限撤销和真实游戏兼容性。不要将 Android 13 的松手回放视为实时控制。
