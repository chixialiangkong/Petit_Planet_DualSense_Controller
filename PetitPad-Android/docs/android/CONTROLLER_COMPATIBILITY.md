# PetitPad Android 手柄、系统与连接方式兼容性矩阵

> 更新日期：2026-12-21  
> 原则：严格区分「源码审查/单测验证」「历史模拟器/真机证据」与「本轮待真机验证」，绝不将编译通过写成功能可用。

---

## 1. 手柄型号兼容矩阵

| 手柄型号 | 已知 VID:PID | 布局族 | 连接方式 | 识别与标准化状态 | 真机验证状态 |
|---|---|---|---|---|---|
| Sony DualSense | `054C:0CE6` | PlayStation (`×○□△`) | 蓝牙 / USB | 已内置完整映射与 evdev 识别 | 蓝牙：魅族 18 Pro Android 13 历史实测可读后台按键与双摇杆；本版待复测；USB：**待真机验证** |
| Sony DualSense Edge | `054C:0DF2` | PlayStation (`×○□△`) | 蓝牙 / USB | 已内置 VID/PID 与轴配置 | **待真机验证** |
| Sony DualShock 4 (v1/v2) | `054C:05C4`, `054C:09CC` | PlayStation (`×○□△`) | 蓝牙 / USB | 已内置 VID/PID 与轴配置 | **待真机验证** |
| Xbox Series X\|S | `045E:0B12`, `045E:0B13` | Xbox (`ABXY`) | 蓝牙 / USB | 已内置 VID/PID（`BRAKE/GAS` 扳机 + 16-bit 摇杆） | **待真机验证** |
| Xbox One S / Elite 2 | `045E:02EA`, `02FD`, `02E0`, `0B00`, `0B05` | Xbox (`ABXY`) | 蓝牙 / USB | 已内置 VID/PID 与轴配置 | **待真机验证** |
| Nintendo Switch Pro | `057E:2009` | Nintendo (`BAYX`) | 蓝牙 / USB | 已内置 VID/PID、数字扳机与可选布局归一化 | **待真机验证** |
| Nintendo Switch 2 Pro | `057E:2069` | Nintendo (`BAYX`) | 蓝牙 / USB | 已内置 VID/PID 与数字扳机配置 | **待真机验证**（具体固件 HID 描述符待实机核实） |
| 莱仕达 PXN-P50S | `0079:181C`, `11FF:3331`, `20D6:A711` 及多模式伪装 | Xbox / Nintendo | 蓝牙 / USB | 已内置 VID/PID + 名称复合识别 | **待真机验证** |
| 标准 HID 手柄 | 通用回退 | 通用 HID | 蓝牙 / USB | 按 `SOURCE_GAMEPAD`/`SOURCE_JOYSTICK` + 轴范围自动适配 | **待真机验证** |

> **说明**：后台 Shell 捕获路径下，原始手柄事件仍可能同步送达前景游戏；若游戏本身对某型号手柄启用原生支持，可能出现双重响应，需在真机实测并记录。

---

## 2. Android 系统与厂商 ROM 兼容矩阵（Android 11～16）

| 系统 / 机型 | API | 安装支持 (`minSdk=33`) | 内置无线调试配对 | 后台按键捕获 | 后台双摇杆捕获 | 多点触控注入 | 实测结论与限制 |
|---|---:|---|---|---|---|---|---|
| Android 11–12 | 30–32 | 不在当前 `minSdk=33` 范围 | 理论上支持 | 无障碍/Shell | Shell（受 SELinux 约束） | `IInputManager` | 未降低 `minSdk` 范围；需单独评估后才考虑下探 |
| **魅族 18 Pro · Flyme 10.5 · Android 13（优先机型）** | **33** | **支持** | 支持（本版 5 步向导待实机复测） | 历史实测 Shell 可用；无障碍被 Flyme 拦截 | **历史实测 Shell `getevent` 可用**；无障碍 API 33 无 `setMotionEventSources` | 历史实测定向键盘与探索画面触控可用；需全屏横屏 | 需关闭 Flyme 后台冻结；无障碍不作为 Android 13 后台摇杆依赖 |
| Android 14 (通用) | 34 | 支持 | 支持 | Shell / 无障碍 | Shell 优先；无障碍 `setMotionEventSources` 仅作实验可选 | `IInputManager` | **待真机验证**（无障碍摇杆会独占事件流） |
| Android 15 (通用) | 35 | 支持 | 支持 | Shell / 无障碍 | 同上 | `IInputManager` | **待真机验证**（注意 FGS specialUse 策略） |
| Android 16 (AOSP 模拟器) | 36 | 支持 | 0.4.2 历史模拟器已验证 | 0.4.2 历史模拟器已验证 | 0.4.2 历史模拟器已验证 | 0.4.2 历史模拟器已验证混合输入与多点 | 本版新增向导与引擎**待模拟器/真机复测** |

---

## 3. 混合触控（手指 + 手柄）已知限制

- Android 系统的真实触摸屏事件与 `IInputManager` 注入的 `SOURCE_TOUCHSCREEN` 事件共用同一系统触摸输入管线，部分系统在实体手指触屏时会取消当前注入手势（或反向取消）。
- PetitPad 提供 `MixedTouchMode.SAFE_SEPARATED`（兼容分离模式，检测到取消/失焦自动安全收尾并等待手柄恢复重建）与 `DIRECT` 模式；如某厂商 ROM 无法稳定同时混用手指与手柄，应在游戏菜单操作时短暂松开摇杆。

---

## 4. 输入层重构人工真机测试矩阵（全部未实测，需真机逐项核验）

> 当前开发环境无连接实体 Android 设备（`adb devices -l` 为空），下表全部条目均诚实标注为 **未实测**；单元测试与编译通过不代表真机兼容。

| 编号 | 测试对象 / 场景 | 重点验证项 | 预期结果 | 实测状态 |
|---|---|---|---|---|
| M01 | Android 蓝牙手柄（通用） | 发现、分类、按键、双摇杆、扳机、断开自动释放与重连恢复 `DeviceProfile` | 识别为 `CONFIRMED_GAMEPAD`，断连残留触点 = 0，重连自动恢复校准 | **未实测** |
| M02 | USB OTG 手柄 | `UsbManager` 链路识别、热插拔、双摇杆历史采样、同型号 BT+USB 共存 | 正确识别为 USB，与蓝牙同款手柄不互相串线或抢占槽位 | **未实测** |
| M03 | Xbox 布局手柄（Series / One） | `ABXY`、`Z/RZ` 右摇杆、`BRAKE/GAS` 与 `LTRIGGER/RTRIGGER` 多轴去重、扳机迟滞 | 拉动 LT/RT 不双触发、死区边缘平滑、LB+方向键组合无误触 | **未实测** |
| M04 | Sony DualSense（蓝牙 / USB） | `054C:0CE6`、伴生 Touchpad/IMU 过滤、HAT+DPAD 去重、`R3` 菜单虚拟光标 | Touchpad 伴生节点被过滤为 `POINTER_DEVICE`；方向键与 HAT 不卡键 | **未实测** |
| M05 | Nintendo Switch Pro / Switch 2 Pro | Nintendo `B/A/Y/X` 布局适配、数字扳机 `L2/R2` 适配、高范围摇杆归一化 | 位置化按键一致，数字扳机正常触发工具与工具环 | **未实测** |
| M06 | 国产多模式 / 键盘型手柄（如 PXN / 八位堂 / 飞智 / 小鸡 / 键盘模式迷你手柄） | 非 `SOURCE_GAMEPAD` 设备分类为 `SUSPECTED_KEYBOARD_GAMEPAD`，通过测试页学习并保存 `DeviceProfile` | 未确认前不自动触发游戏动作；用户学习并保存后可正常映射；未知键码在诊断页可见 | **未实测** |
| M07 | 普通实体键盘（负向测试） | 蓝牙/USB QWERTY 键盘连接后敲击 WASD / 空格 / 回车 / 音量 / 返回键 | 分类为 `PLAIN_KEYBOARD`，绝不默认成为手柄，不误映射 WASD/空格/回车，系统键完全透传 | **未实测** |
| M08 | 手机竖屏 / 横屏与旋转 | 游戏窗口尺寸变化、切后台、息屏、刘海/导航栏 insets | 旋转/切后台/息屏立即 `releaseAll()`，恢复横屏后坐标重新按 `ContentRect` 还原 | **未实测** |
| M09 | 平板横屏（16:10 / 4:3 / 3:2） | 锚点坐标、圆形摇杆半径保护、右摇杆安全滑动区、菜单虚拟光标边界 | 触控轨迹不越出游戏内容区，摇杆保持圆形 | **未实测** |
| M10 | Android 13 / 14 / 15 / 16 版本差异 | Android 13 无线调试 evdev 路径 vs Android 14+ 无障碍 `onMotionEvent` + `historySize` 消费 | Android 13 不依赖 API 34 接口；Android 14+ 无障碍历史采样顺滑无卡顿 | **未实测** |
