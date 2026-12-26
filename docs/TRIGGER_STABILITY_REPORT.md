# 左扳机钓鱼稳定性修复报告（v2.0.6）

## 1. 问题 A：长按期间单帧低值导致提前释放

**位置**：`gamepad/engine.py::_update_trigger()`

**根因**：旧逻辑在 `age >= trigger_min_hold` 后，只要某一帧 `value <= trigger_release` 就立刻返回松开。魔派赤兔等无线手柄在持续按住时会出现偶发单帧归零/低值，被误判为玩家松手，鼠标左键（使用工具/钓鱼）提前 Up，钓鱼动作中断。

**修复**：

- `EngineConfig` 新增 `trigger_release_frames`（默认 2，范围 1–8），`as_dict()` 同步导出。
- `_update_trigger()` 改为三元组 `(down, age, low_frames)`：低于释放阈值后累加低值帧，只有连续 `trigger_release_frames` 帧都低才确认松开；任一帧回到迟滞窗口以上立即清零计数。
- 短时抖动不会释放；真实松手在 2 帧（120 Hz 下约 17 ms）内可靠释放，无可感知延迟。
- 赤兔通过设备预设提高到 3 帧，不粗暴修改所有手柄默认值。

## 2. 问题 B：断连宽限期内提前释放输出

**位置**：`gamepad/daemon.py::step()`

**根因**：虽然存在 `DISCONNECT_GRACE_FRAMES = 15`，但宽限窗口内仍会调用 `_release_outputs_locked()`，把玩家仍按住的鼠标左键/键盘按键提前 Up。

**修复**：宽限期内只清零视角速度，保持已发出的 Down、组合键、鼠标模式与触觉连接不变；只有连续无有效数据达到 15 帧（约 125 ms，真实断连）才释放全部输出。真实断连、失焦、暂停、F8、紧急停止仍立即释放。

## 3. 问题 C：Switch 兼容模式长按超时

**位置**：`gamepad/hid_native.py`

**根因**：0x3F 简化报告只在状态变化时上报。持续按住左扳机钓鱼时数分钟没有新报告属于正常协议行为，但旧的 `HID_BT_SIMPLE_SWITCH_STALE_SECONDS = 5.0` 会把“无变化”当作数据过期，返回 neutral frame，约 5 秒后强制释放输入。

**修复**：

- `_change_only_input()` 识别 0x3F 变化式报告。
- `read()` 对变化式报告不再使用墙钟 stale 判断，直接返回最后一帧有效 Reading；真实 I/O 失败/句柄丢失仍会把 `connected` 置 False，交由 daemon 宽限窗口可靠释放。
- 连续流式设备（0x30 完整报告、Xbox、DualSense）继续保留 0.75 秒 `HID_INPUT_STALE_SECONDS` 超时保护，**没有取消所有超时机制**。

## 4. 问题 D：左扳机绑定冲突

保留用户键位不动；诊断时检测 LT 同时承担“使用工具/钓鱼”与“工具环”，或左右扳机交换，给出明确提示与改键建议。详见 `MOBAPAD_CHITU_COMPATIBILITY_REPORT.md` 第 4 节。

## 5. 输出序列验证

`tests/test_v206_vibration_and_chitu.py::ChituTriggerStabilityTests` 使用隔离 `_Harness`，直接捕获 Win32 `SendInput` 中的 `MOUSEEVENTF_LEFTDOWN` / `MOUSEEVENTF_LEFTUP`，20/20 通过：

- 持续按住期间：`Mouse Left Down = 1`，`Mouse Left Up = 0`。
- 真实松开后：`Down = 1`，`Up = 1`。
- 期间不得出现多余 `Up → Down` 序列。

覆盖 10/30/60 秒长按、单帧零值、短暂丢帧、阈值抖动、半按/全按、左右扳机同时、摇杆并发、震动并发、0x3F 无变化报告、真实断连、失焦、暂停、20 轮抛竿循环。

## 6. 状态说明

以上为软件模拟与协议层验证，未接真实赤兔手柄；真机长按钓鱼、蓝牙重连与 2.4G 接收器表现仍需用户实测确认。
