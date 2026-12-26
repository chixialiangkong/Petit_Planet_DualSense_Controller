# 虚拟键盘与双后端兼容性

当前 0.2.4-p4 的真机及模拟器结果见 [P4 验收](ENGINE_P4.md)。下方仅记录旧版手柄实验。

# 兼容性与进入下一阶段的条件

| 能力 | Android 13 / API 33 | Android 14 及以上 |
| --- | --- | --- |
| 前台手柄键与轴 | SDK 具备接口，真机 NOT TESTED | 同左 |
| 失焦后的普通 Activity 输入 | Android 窗口焦点约束，真机基线待测 | 同左 |
| 后台键 | 无障碍过滤回调候选，真机 NOT TESTED | 同左 |
| 后台摇杆 | 无障碍通用运动回调不可用。魅族 18 Pro 已通过 Shizuku shell UserService 取得限时轴样本 | API 34 可尝试独占 joystick source，真机 NOT TESTED |
| Shizuku ADB 启动和权限 | 按 UID 与远端权限分项报告，真机 NOT TESTED | 同左，留意厂商 ADB 限制 |
| 单点/多点派发 | 无障碍手势 SDK，真机 NOT TESTED | 同左 |
| DualSense 触摸板、PS、振动、自适应扳机 | 系统可能保留事件，按 ROM/固件/传输实测。触觉功能未开发 | 同左 |

魅族 18 Pro 的蓝牙 DualSense 已在游戏前台通过 UID 2000 的 ADB shell 读出按键和两根摇杆。该机的无障碍采样未收到后台按键。PetitPad 0.1.1 的 Shizuku shell UserService 已在同一设备上把事件经 Binder 传回诊断界面。持续采集、断连恢复和实际游戏触控映射仍需独立测试。API 34 无障碍路线和其他 ROM 的 shell 权限按设备验证。

游戏包名、控件坐标、触摸手势形状、游戏前后台判定与实际输入响应都需要实机记录。Phase 1 的手势坐标只在 PoC 自有靶区计算，图层编辑、配置和完整游戏映射等 Phase 2–5 功能暂缓。

