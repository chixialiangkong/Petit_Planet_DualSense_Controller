# 手柄兼容性专项报告（北通鲲鹏 20 / 设备识别）

版本：V2.0.4 · 日期：2026-12-17

## 1. 结论摘要

- 独立复核确认：原 `devices.py` 的 `pair_slots()` **仅按 HID 枚举序号**把 HID 设备身份贴到 XInput 槽位，导致 Steam Input 等虚拟槽位被误标为真实国产手柄；同时 `scan()` 的 WinMM 去重用 `vidpid` 作为身份，两台同型号手柄会被静默删除。
- 已修复：设备身份改为**稳定标识优先**（serial / instance_id / path > vidpid），配对引入 XInput `activity` 证据（无活动的虚拟槽不再认领型号），两台同型号手柄可并存，无法可靠匹配时保持"未知"。
- 已新增**独立的北通鲲鹏 20 识别模块** `gamepad/betop_kunpeng20.py`，PID 来自公开资料，未编造、未套用鲲鹏 50 身份或调校。
- 自动切换重构为"当前设备是否有有效输入"判断，候选覆盖 XInput / WinMM / 原生 HID，尊重手动选择，含防抖冷却。

## 2. 鲲鹏 20 身份与连接模式（公开资料，待实机验证）

VID：`0x20BC`（BETOP / 深圳北通）；另一接收器变体空闲态为 `0x20DD`。

| PID | 产品串 / 场景 | 来源 |
|---|---|---|
| `0x5191` | BTP-KP20EB，2.4G XInput | 开源硬件文档 / 手柄抓包帖 |
| `0x5190` | USB 有线 XInput | 同上 |
| `0x5172` | HID / 键鼠回退态 | 同上 |
| `0x5158` | BTP-KP20D 有线本体（XINPUT WIRED） | vigil-watt 硬件库 |
| `0x5159` | BTP-KP20D 2.4G 接收器（XINPUT DONGLE） | vigil-watt 硬件库 |

公开资料来源（2026-12 检索）：
- https://gamepadla.com/beitong-kp20.html
- https://gyroscopegaming.com/controllers/beitong-kunpeng-20.html
- https://github.com/JimmyRespawn/vigil-watt/blob/main/docs/hardware/betop.md
- BTP-KP20EB 模式切换（Back+X 切标准 XInput）来自公开论坛抓包记录。

**与鲲鹏 50 的区分**：鲲鹏 50 为 `0x5134 / 0x514A`，同为 `0x20BC`。鲲鹏 20 的 `is_betop_kunpeng20()` 明确排除鲲鹏 50 PID 与"鲲鹏50/Kunpeng50"名称令牌，绝不互相误判。鲲鹏 20 使用通用 XInput 双马达档案（`generic_xinput`），**不套用**鲲鹏 50 的专属震动调校。

## 3. 各连接方式的处理

| 连接方式 | 输入 | 震动 | 处理 |
|---|---|---|---|
| USB 数据线（PC/XInput） | 标准 XInput 20B | XInputSetState 双马达 | 完整支持（协议层），待实机验证 |
| 2.4G 接收器（PC/XInput） | 标准 XInput 20B | XInputSetState 双马达 | 完整支持（协议层），待实机验证 |
| 蓝牙（PC/XInput） | 标准 XInput 20B | XInputSetState 双马达 | 完整支持（协议层），待实机验证 |
| 厂商 HID / 键鼠回退态 | 0x02 遥测（电量等） | 不发送未知报文 | 仅识别/诊断，UI 给出切换到 PC/XInput 的建议 |

- 对 `0x5158/0x5159` 厂商 HID 接口（usage page 0x00FF / usage 0x0003、64B、report id 0x02）：程序**只做识别与诊断，不盲目发送未知输出报文**。
- WinMM 通道审查：右扳机固定为 `0.0`（当前实现刻意不把 Z 轴反向当满量程，避免误映射）；轴范围/方向按 `JOYCAPS` 归一化。这是保守正确的处理，不伪造独立 RT 轴。
- 存在 Steam Input 等虚拟手柄：虚拟槽 activity 恒为 0，不再被认领为国产手柄；自动切换会转向有有效输入的真实设备。

## 4. 界面状态区分

设备身份字段现区分：型号身份 / 物理身份 / 输入槽位 / 连接方式，并保留 `data_ok`、`frames`、`last_report_id`、`report_mode`、`activity`、`connection` 等诊断字段。前端可据此区分：已检测 / 已连接 / 有有效输入 / 在线无报文 / 已映射 / 游戏失焦 / 权限不匹配 / 不支持震动协议。**注意**：这些状态来自外部可观测信号，不读取游戏内存。

## 5. 待实机验证项（未完成）

1. 上述 5 个 PID 在真实鲲鹏 20 上的枚举值与产品串。
2. USB / 2.4G / 蓝牙三种模式的实际延迟、断连重连行为。
3. `0x5158/0x5159` 厂商 HID 遥测报文的实际用途（仅诊断，不写）。
4. WinMM 兼容模式下 LT/RT、方向键、左右摇杆的真实映射顺序。
5. "Back+X 切标准 XInput"在各固件版本的有效性。

> 所有鲲鹏 20 能力标记 `hardware_verified=False`，未标记为已实机验证。
