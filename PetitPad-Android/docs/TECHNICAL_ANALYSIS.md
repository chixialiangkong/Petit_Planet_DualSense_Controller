# PetitPlanetTool Windows 技术分析

审阅对象为上游 `24fa561b2fa2ce041ec8f030904b7363b51573b6`。用 GitHub 树的 blob SHA 与本地源码逐一比对，16 个文件一致。阅读范围包括 README、八项指定文件中的七个源码或工程文件，以及实际负责手柄轮询的 `native/gamepad_hook.c`。现有 `PetitPad/android` 是工作区内另一个 Java/WebView 原型，保持原样。本项目以独立 application ID 安装。

| 问题 | 源码结论 |
| --- | --- |
| 游戏进程 | `MainForm.FindGame` 枚举进程并按 `PetitPlanet` 精确比较进程名。找到后缓存，以 `HasExited` 判断存活。未找到时降低轮询频率。前后台判断另用窗口 PID，DLL 也按 PID 找可见窗口。 |
| DualSense 存在性 | `DualSensePresence` 通过 Windows HID 类枚举接口，匹配 Sony VID 和源码列出的两个 PID，再检查 Generic Desktop / Game Pad usage。上游注释将 0DF2 简化为蓝牙 PID，不能作为 Android 传输类型判断。 |
| HID 报告 | 原生 DLL 枚举 HID gamepad collection，以 overlapped I/O 打开设备，读取设备声明的报告长度并持续取样，分别处理 USB 报告和蓝牙分支中的轴、按键、D-pad、触控板。读错关闭句柄并重连，样本超时清零。存在性检测本身不解码报告。 |
| 键鼠与手柄切换 | WinForms 写入注册表偏好。原生 DLL 在游戏窗口计时器中轮询 XInput 四个槽、DualSense HID 和键鼠活动。单侧有输入时选择对应内部模式，同时输入时保持当前模式。 |
| 触屏模式 | `TouchMode` 优先级高于自动切换。DLL 通过 IL2CPP 调用内部 `ChangeControlModeByGM`（0 触屏、1 键鼠、2 手柄），同步启停 Unity 旧输入层的多点开关。退出触屏模式先恢复键鼠模式并关闭多点。 |
| 摇杆、按键与组合键 | 原生 DLL 把 DualSense 常规状态归并到 XInput 风格结构，使用阈值检测摇杆与扳机。光标动作由可配置的按住触发键与摇杆组合，鼠标键按状态边沿派发。README 的示例为 LB + 右摇杆，R3 单击。 |
| 可迁移概念 | 设备插拔、状态归一化、阈值、组合键、状态超时、日志和人工配置。Android 的触控位置需重新校准。 |
| Windows 专有依赖 | WinForms、注册表、Win32 窗口和键盘查询、XInput、Configuration Manager、Windows HID、`SendInput`、跨进程内存与线程 API 在 Android SDK 中没有对应的通用替代。 |
| 需要重设计 | 设备来自 Android InputManager。控制器采集和触控派发各自验证。游戏状态来自对用户指定前台窗口的观察。后续校准保存归一化坐标。 |
| 不可直接移植 | FPS 修改、内部触屏或手柄模式、强开 Unity 多点、隐藏游戏 UI。依赖游戏内部状态的能力留在 Windows 参考分析。 |

`GamepadService` 负责准备嵌入的 DLL、请求加载及验证结果，手柄逻辑在原生 DLL 中。`Native` 汇总进程、窗口、内存与输入 API。`MemoryService` 在 `UnityPlayer.dll` 中扫描定位帧率变量，由主窗口轮询并维持目标值。原生 DLL 的 IL2CPP 调用承担输入模式切换。`HideUIService` 从 Unity 对象快照定位 UI 摄像机和控件，再写相机或变换属性。`PetitPlanetTool.csproj` 是 .NET 10 Windows x64 WinForms 主工程，嵌入原生 DLL。

[上游固定版本](https://github.com/yamadafz/PetitPlanetTool/tree/24fa561b2fa2ce041ec8f030904b7363b51573b6)
