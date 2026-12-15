# PetitPad — 莱仕达 PXN-P50S 手柄震动适配开发文档

本文档记录 PetitPad 集成 **莱仕达 PXN-P50S（PXN-P50S）** 标准双马达震动反馈的技术方案、Windows API 调用方式、设备识别与控制流程、支持范围、已知限制以及当前测试状态。

> **诚实性声明**：当前开发环境未连接实体 PXN-P50S 手柄。文档中**未硬编码任何未经实机验证的 VID/PID、HID 私有报文或轮询率**；所有实体硬件相关项目均明确标注为「待实体硬件验证」。

---

## 1. 技术实现原理与架构分层

PetitPad 严格保持 **游戏震动事件映射层** 与 **设备震动适配层** 解耦：

- **游戏映射层**（`gamepad/feedback_events.py`、`gamepad/feedback_fallback.py`、`gamepad/feedback_mixer.py`、`gamepad/feedback_service.py`）负责决定「何时触发震动、优先级如何仲裁、用户各项开关与强度如何生效」。
- **设备适配层** 仅负责将统一的输出指令转换为对应硬件协议，绝不在驱动层写死游戏事件。
- **PXN-P50S 与 DualSense 明确分离**：DualSense 保留其独立的高清 4 声道音频触觉与自适应扳机通道；PXN-P50S 使用标准双马达 `Rumble` 适配器，不依赖 DualSense 音频端点或四声道校验，也不向 PXN-P50S 发送任何 DualSense HID 报文。

```text
PetitPad Haptics
 ├── FeedbackService (统一调度 / 100 Hz 节拍 / 事件仲裁 / 单一 Writer)
 │    ├── DualSense Adapter (USB/蓝牙 HID + 4 声道高清音频触觉 + 自适应扳机，完全保留)
 │    ├── BETOP Kunpeng 50 Shaper (北通鲲鹏 50 专用起振调校，完全保留)
 │    └── PXN-P50S Standard Rumble Adapter (gamepad/pxn_p50s.py)
 │         ├── SetRumble(left, right)          -> 独立左右马达 [0.0..1.0] -> 0..65535
 │         ├── StopRumble()                    -> 立即清零并取消定时/渐变包络
 │         ├── SetRumbleDuration(l, r, dur)    -> 定时震动（单线程 tick 评估，零额外停止线程）
 │         ├── FadeRumble(l, r, dur, in, out)  -> 渐强 / 维持 / 渐弱平滑包络
 │         ├── IsRumbleSupported()             -> 基于连接状态与 XInput 槽位实时判断
 │         └── GetRumbleCapabilities()         -> 标准化能力描述（hardware_verified=False）
 └── Writer (单一输出写线程 + 180 ms 租约超时自动归零 + 断连/退出强制停止)
      └── XInputFeedbackAdapter -> XInputSetState(slot, wLeftMotorSpeed, wRightMotorSpeed)
```

---

## 2. 使用的 Windows 原生 API

PetitPad **不引入 SDL 或其他第三方手柄依赖**，全部复用项目现有的 Windows 原生 API：

| Windows DLL | 调用接口 | 用途 |
|---|---|---|
| `xinput1_4.dll`（依次回退 `xinput1_3.dll`、`xinput9_1_0.dll`） | `XInputGetState`、`XInputSetState` | 读取标准 XInput 输入；通过 `XINPUT_VIBRATION` 独立控制 `wLeftMotorSpeed`（低频左马达，0–65535）与 `wRightMotorSpeed`（高频右马达，0–65535） |
| `setupapi.dll` / `hid.dll` | `SetupDiGetClassDevsW`、`HidD_GetAttributes`、`HidD_GetProductString` | **只读**枚举设备路径（`hid_path`）、VID/PID 与产品名称，并与 XInput 槽位进行元数据关联（不主动向未知 HID 设备写入私有输出报告） |
| `winmm.dll` | `joyGetPosEx` / `joyGetDevCapsW` | 仅在 DirectInput/WinMM 仅输入模式下识别设备存在，并由能力检测明确返回 `supported=False`，引导用户切回 PC/XInput 模式 |

---

## 3. 设备识别与连接管理

实现位于 [gamepad/pxn_p50s.py](file:///D:/Agent_Project/miHOYO/PetitPad/gamepad/pxn_p50s.py)、[gamepad/devices.py](file:///D:/Agent_Project/miHOYO/PetitPad/gamepad/devices.py) 与 [gamepad/betop_kunpeng50.py](file:///D:/Agent_Project/miHOYO/PetitPad/gamepad/betop_kunpeng50.py)：

1. **多维度识别（不单纯依赖名称）**：
   - **显式型号名称匹配**：兼容大小写与空格匹配 `PXN-P50S`、`PXN P50S`、`莱仕达 PXN-P50S`、`P50S`。
   - **可配置的 `VID:PID` 识别机制**（`pxn.customIds`，默认空列表 `[]`）：用户实机连接后可在「触觉反馈 → 震动控制 → 莱仕达 PXN-P50S」卡片中填写 Windows 实际枚举到的 `VID:PID`（如 `XXXX:YYYY`，经 `normalize_vid_pid` 严格校验与去重并持久化保存），即使 Windows 在 XInput 模式下将其上报为通用名称，也可精准自动识别。
   - **按设备独立的手动预设**：用户也可在设备预设下拉框中选择「莱仕达 PXN-P50S」，绑定关系按 `device_profile_key` 独立持久化保存，更换其他手柄（如 Xbox 或 DualSense）时不会串用配置。
   - **防误判保护**：未配置对应 `VID:PID` 且未手动绑定时，通用 `Xbox 360 Controller` / `Xbox Wireless Controller` 及其他 PXN 型号（如 `PXN-9607X`）**绝不会被误识别**为 PXN-P50S。
2. **连接方式推断**：
   - `XInputFeedbackAdapter` 同步记录关联的 Windows 设备路径 `hid_path`。
   - `infer_connection_transport(hid_path, transport)` 根据路径特征区分 `bluetooth`（含 `bth`/`bluetooth`/`bthport`/`00001124-`/`00001812-`）、`usb`（`\\?\usb#` / `\\?\hid#vid_`）、`xinput` 与 `winmm`。
3. **多手柄、热插拔与 XInput 槽位变化**：
   - `PxnP50sRumbleAdapter.rebind_slot(new_slot)` 在槽位变化时先停止旧槽位再切换新槽位并重置缓存状态。
   - `connected = False` 或映射读句柄丢失时立即清空活跃包络、尝试归零并阻断对失效句柄的后续写入；重新连接后自动恢复。

---

## 4. 震动控制流程

### 4.1 手动测试与 UI 控制流

UI 面板位于 [ui/feedback.js](file:///D:/Agent_Project/miHOYO/PetitPad/ui/feedback.js)（`#fb-pxn-card`）与 [ui/feedback.css](file:///D:/Agent_Project/miHOYO/PetitPad/ui/feedback.css)，支持：

- **实时状态区**：当前设备名称、连接状态、输入模式、震动控制后端、震动功能是否可用、当前左右马达目标与实际写入强度（百分比 + `0–65535` 原始值）。
- **6 组软件输出强度预设**（标注为软件输出级别，不代表物理振幅）：
  - 轻微震动（20% / 20%）、普通震动（40% / 40%）、强烈震动（75% / 75%）、最大震动（100% / 100%）、左侧测试（100% / 0%）、右侧测试（0% / 100%）。
- **自定义参数与控制**：全局强度滑块（`pxn.intensity`）、左右马达独立增益滑块（`pxn.leftGain` / `pxn.rightGain`）、持续时间设置（`0.05–3.00 s`）、渐强渐弱测试（`pxn_fade`）、一键停止震动（`pxn_stop`）。

调用链路：

```text
工作台 UI (#fb-pxn-card)
 -> POST /api/feedback (pxn_test / pxn_fade / pxn_stop)
 -> FeedbackService._manual() 写入 _TimedEnvelope
 -> FeedbackService._tick() (100 Hz 单循环按时间戳评估，零额外定时器线程)
 -> 应用 pxn.intensity / pxn.leftGain / pxn.rightGain 与左右握把总开关
 -> Output(direct_motors=(left, right))
 -> Writer 单线程 -> XInputFeedbackAdapter.write_output() -> XInputSetState()
```

### 4.2 游戏震动事件映射流

PXN-P50S 完全复用 PetitPad 现有游戏震动事件映射体系（音频识别 + 智能手柄动作备用驱动 + 统一事件仲裁器 + 混音器）：

```text
游戏进程音频采集 / 手柄动作上下文
 -> Detector / ControllerActionFallback + ActionEventArbiter
 -> Mixer.render()（完整遵守用户全部动作/轨道/强度开关）
 -> FeedbackService._tick() 在 pxnActive 时按 pxn 强度与左右增益线性映射至 direct_motors
 -> Writer -> XInputFeedbackAdapter -> XInputSetState()
```

### 4.3 稳定性与资源保护

- **不产生额外停止线程**：定时震动与渐强渐弱均在现有 `FeedbackService` 100 Hz 循环中按 `time.perf_counter()` 评估，彻底杜绝旧停止线程误杀新震动。
- **防高频重复发送**：`PxnP50sRumbleAdapter` 缓存最近一次成功写入的 `(wLeftMotorSpeed, wRightMotorSpeed)`，相同值自动跳过重复 API 调用。
- **安全停止与退出**：`Writer` 内置 180 ms 租约，且在设备断开、设备切换、游戏退出、紧急停止（`stop(True)`）以及 PetitPad 退出（`close()`）时立即向马达写入 `(0, 0)` 并释放线程资源。

---

## 5. 支持的连接方式

| 连接方式 | 协议要求 | 当前软件支持状态 | 备注 |
|---|---|---|---|
| **USB 有线** | PC / XInput 模式 | **已实现（优先方案）** | 经标准 `XInputSetState` 独立控制左右马达；**待实体硬件验证** |
| **蓝牙连接** | 蓝牙 XInput 模式 | **已实现（兼容）** | 若 Windows 将蓝牙 PXN-P50S 暴露为标准 XInput 槽位即可直接震动；**待实体硬件验证** |
| **2.4GHz 接收器** | 接收器 XInput 模式 | **待后续硬件测试** | 若接收器暴露为标准 XInput 槽位理论上可直接复用现有通道，待拿到接收器硬件后实测 |
| **DirectInput / WinMM / Switch 模式** | 非 XInput | **不支持震动（明确提示）** | 不强行调用未经验证的 DirectInput FFB，也不发送未经验证的 HID 私有报文；界面明确提示切回 PC/XInput 模式 |

---

## 6. 已知限制

1. **VID/PID 尚未经实体设备确认**：源码未硬编码任何猜测的 VID/PID。若实机 XInput 枚举名称仅为通用 `Xbox 360 Controller`，用户需在 UI 中配置一次实际 `VID:PID` 或手动选择「莱仕达 PXN-P50S」预设。
2. **尚未经实体 PXN-P50S 物理测试**：无法保证当前默认软件百分比与实体马达最低起振阈值完全匹配（软件强度 20% 仅代表 `wMotorSpeed ≈ 13107`，不代表物理振幅）。
3. **无 DirectInput Force Feedback 与 HID 私有震动回退**：按开发原则，在未获取真实设备 HID 描述符与 FFB 能力枚举前，不强行实现 DirectInput FFB 或发送未知 HID 报告。
4. **不支持高级特性**：PXN-P50S 不支持 DualSense 4 声道高清音频触觉与自适应扳机，界面已将其标记为不支持并自动隐藏无关校验提示。

---

## 7. 测试与验收结果

测试脚本位于 [tests/test_pxn_p50s.py](file:///D:/Agent_Project/miHOYO/PetitPad/tests/test_pxn_p50s.py)。

| 测试项目 | 验收标准 | 自动化 / 模拟测试 | 实体 PXN-P50S 硬件测试 |
|---|---|---|---|
| USB 设备识别 | 正确识别 PXN-P50S（名称 / 可配置 VID:PID / 传输推断 / 防误判） | **通过** | **未执行（无实体硬件）** |
| XInput 震动 | 能正常调用 `XInputSetState` 控制双马达（0–65535） | **通过（Mock XInput）** | **未执行（无实体硬件）** |
| 左右马达独立控制 | 左右测试（100/0、0/100）能分别触发 | **通过（Mock XInput）** | **未执行（无实体硬件）** |
| 双马达控制 | 20% / 40% / 75% / 100% 预设能同时驱动双马达 | **通过（Mock XInput）** | **未执行（无实体硬件）** |
| 强度调节 | `intensity` / `leftGain` / `rightGain` 实时按比例改变输出 | **通过** | **未执行（无实体硬件）** |
| 震动停止 | `stop_rumble` / `pxn_stop` 立即归零并取消活跃包络 | **通过** | **未执行（无实体硬件）** |
| 持续震动与渐变 | `set_rumble_duration` 与 `fade_rumble` 按时间平滑运行并自动停止 | **通过** | **未执行（无实体硬件）** |
| 设备断开与切换 | 断开/切换设备/退出游戏立即停止震动，不向失效句柄写入 | **通过** | **未执行（无实体硬件）** |
| 重新连接与槽位变化 | 重连或 XInput 槽位变更后先停旧槽并恢复新槽震动 | **通过** | **未执行（无实体硬件）** |
| DualSense 兼容 | DualSense USB 高清音频触觉与自适应扳机完全不受影响 | **通过（全量 441 项回归测试）** | 沿用既有 DualSense 验证基线 |

### 实体设备到手后的快速验证步骤

1. 以 **USB 有线（PC/XInput 模式）** 连接 PXN-P50S，启动 PetitPad 并打开「触觉反馈 → 震动控制」。
2. 查看界面显示的设备名称、VID/PID、XInput 槽位与传输方式：
   - 若已自动激活「莱仕达 PXN-P50S」卡片，直接测试；
   - 若仅显示通用 Xbox 名称，在卡片内填入实际 `VID:PID` 并点击「保存识别 ID」，或手动选择「莱仕达 PXN-P50S」预设。
3. 依次点击「左侧测试」「右侧测试」「轻微/普通/强烈/最大震动」「渐强渐弱测试」「一键停止震动」，确认实体双马达响应与立即停止表现。
4. 切换至 **蓝牙 PC/XInput 模式** 重复步骤 2–3；随后进入游戏验证动作映射震动与拔线/切出自动停震。
