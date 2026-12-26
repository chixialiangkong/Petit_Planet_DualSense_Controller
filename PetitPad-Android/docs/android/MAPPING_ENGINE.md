# PetitPad Android 手柄映射引擎与多点触控技术说明

> 对应核心源码：`io.petitpad.poc.controller.*`、`io.petitpad.poc.mapping.*`、`io.petitpad.poc.touch.*`、`io.petitpad.poc.input.*`、`io.petitpad.poc.profile.*`

---

## 1. 统一输入抽象与多品牌设备适配

- **统一输入模型（`ControllerInputSource.kt`）**：
  - 按键集合 `GamepadButton` 统一覆盖 `SOUTH/EAST/WEST/NORTH`、`DPAD_UP/DOWN/LEFT/RIGHT`、`LB/RB`、`LT/RT`、`L3/R3`、`START/SELECT/GUIDE`。
  - 明确区分三大采集通道：
    1. `FOREGROUND_ACTIVITY`：Activity 前台测试（`InputDevice` + `KeyEvent` + `MotionEvent`）；
    2. `SHELL_EVDEV`：Android 13+ 游戏后台捕获（UID 2000 进程通过 `getevent -i` / `-v15 -l` 读取按键与双摇杆）；
    3. `ACCESSIBILITY_API34`：Android 14+ 可选无障碍补充路径（严格以 `Build.VERSION.SDK_INT >= 34` 隔离，Android 13 绝不依赖 `setMotionEventSources`）。
- **多品牌识别注册表（`ControllerDeviceRegistry.kt` + `GamepadEvdevIdentity.kt`）**：
  - 优先按 `VID:PID` + 输入源 + 轴范围识别，而非仅凭设备名称。
  - 已内置特征配置：DualSense (`054C:0CE6`)、DualSense Edge (`054C:0DF2`)、DualShock 4 (`054C:05C4`/`09CC`)、Xbox Series (`045E:0B12`/`0B13`)、Xbox One (`045E:02EA`/`02FD`/`02E0`)、Xbox Elite 2 (`045E:0B00`/`0B05`)、Switch Pro (`057E:2009`)、Switch 2 Pro (`057E:2069`)、莱仕达 PXN-P50S（XInput / HID / Switch 多模式）与标准 HID 回退。
  - Evdev 发现同时支持蓝牙（`bus 0005`）与 USB（`bus 0003`），解析 `ABS_*` min/max 范围适配 8-bit（`0..255`）与 16-bit（`-32768..32767`），并严格过滤 Touchpad / Motion Sensors / Audio 伴生节点。

---

## 2. 核心映射算法

### 2.1 左摇杆径向死区（`LeftStickProcessor`）

对标准化输入 $x, y \in [-1, 1]$ 与径向死区 $d \in [0, 1)$（默认 $d = 0.12$）：

$$r = \sqrt{x^2 + y^2}$$

- 若 $r \le d$：立即输出零向量，按当前手势状态回中或释放，防止静止漂移；
- 若 $r > d$：

$$s = \min\left(1, \frac{r - d}{1 - d}\right), \quad s_{\text{eff}} = \min\left(\text{maxOutput}, s^{\gamma} \cdot \text{sensitivity}\right)$$

$$P_x = C_x + R \cdot \frac{x}{r} \cdot s_{\text{eff}}, \quad P_y = C_y + R \cdot \frac{y}{r} \cdot s_{\text{eff}}$$

默认参数：左死区 `12%`、最大输出 `100%`、灵敏度 `1.0`、响应曲线 $\gamma = 1.0$（线性，可选 `0.5~3.0` 非线性曲线），支持 Y 轴方向校准。

### 2.2 右摇杆时间差相对滑动（`RightStickCameraProcessor`）

- 采用基于 `dt`（钳位 `1ms..50ms`）的相对位移积分，消除 60/90/120Hz 刷新率波动或掉帧引起的视角跳变；
- 默认右死区 `15%`，支持水平/垂直独立灵敏度（`sensitivityX` / `sensitivityY`）、可选 `invertY`、低速非线性精调曲线；
- 触及视角安全边界时返回 `CameraTouchAction.Recenter`，先抬起旧触点再于原点重新落点，不产生跨屏跳变 delta；回中立即释放。

### 2.3 模拟与数字扳机防抖（`TriggerProcessor`）

- 支持 `ANALOG` 与 `DIGITAL` 双模式；
- 模拟模式默认按下阈值 `0.35`、释放阈值 `0.18`（严格约束 $0 \le \text{release} < \text{press} \le 1$），消除临界点抖动。

### 2.4 按键、长按、组合键与《星布谷地》建造模式（`ActionMappingEngine`）

- 支持单击（`TAP`）、按住（`HOLD`）、长按（`LONG_PRESS`）与双键组合（`modifier + button`），组合键触发时自动释放修饰键原有单键按住状态避免误触发；
- 保留《星布谷地》纯键盘与混合预设，支持切换**建造模式**（`ToggleBuildMode`），切换瞬间自动释放上一模式全部按住状态再启用建造模式键位覆盖。

---

## 3. 多点触控引擎与性能架构（`TouchEngine.kt`）

- **`PointerAllocator`**：独立分配逻辑槽位（移动、视角、交互、返回、工具及其他按钮），严格区分 `pointerId` 与 `pointerIndex`；禁止重复 `DOWN`、无效 `UP` 与未释放完成前的 ID 提前复用；默认支持最多 10 并发触点（满足 ≥ 5 并发目标）。
- **`TouchEventDispatcher`**：
  - 首点 `ACTION_DOWN`（锁定 `downTime`），后续点 `ACTION_POINTER_DOWN`，移动 `ACTION_MOVE`（携带全部有效触点），非末点 `ACTION_POINTER_UP`，末点 `ACTION_UP`，异常以 `ACTION_CANCEL` 收尾；
  - 仅安全合并队列末尾连续同槽位的 `MOVE`，严禁合并或丢弃任何 `DOWN` / `POINTER_DOWN` / `POINTER_UP` / `UP` / `CANCEL`；
  - 内置 `LatencyTracker` 统计样本数、平均延迟、P95、P99、最大处理延迟、合并移动数与异常丢弃数；
  - 提供 `60 / 90 / 120 Hz` 刷新率档位（`RefreshRateOption`）与 `SAFE_SEPARATED` / `DIRECT` 混合手指触控兼容模式（`MixedTouchMode`）。

### 性能工程目标与实测状态

| 指标 | 工程目标 | 当前状态 |
|---|---:|---|
| 映射引擎内部处理 | ≤ 5 ms | JVM 逻辑压测亚毫秒级（待真机端到端统计） |
| 捕获至触控提交 | ≤ 16 ms | **待真机实测**（受蓝牙轮询率与 `IInputManager` 同步开销影响） |
| 并发模拟触点 | ≥ 5 | 单元测试已验证 5～10 并发与乱序释放；真机待测 |
| 标准更新频率 | 60 Hz（支持 90/120 Hz） | 已支持可配置档位 |
| 持续运行稳定性 | ≥ 60 分钟 | **待真机长稳实测** |
| 异常触点残留 | 0 | 单元测试已验证断连/失焦/CANCEL 重试归零；真机待测 |

---

## 4. 屏幕内容区归一化与配置迁移（`ScreenCoordMapper.kt` / `ProfileRepository.kt`）

- 归一化公式以实际游戏内容区域 `ContentRect(left, top, width, height)` 为基准：
  - 存储：$u = (x - \text{left}) / \text{width}$，$v = (y - \text{top}) / \text{height}$；
  - 还原：$x = \text{left} + u \cdot \text{width}$，$y = \text{top} + v \cdot \text{height}$；
  - 统一处理 16:9 / 18:9 / 19.5:9 / 20:9 / 平板、刘海/挖孔 insets、导航栏与左右/上下黑边（pillarbox / letterbox）。
- **Schema v1 → v2 安全迁移**：
  - 自动兼容读取旧版 `schema=1`（包括 0.4.0/0.4.2 的纯键盘、混合预设和自定义覆盖）；
  - 升级前先将原文件原子备份到 `profiles/backups/<pkg>.v1.bak.json`，再以 `AtomicFile` 原子落盘为 `schema=2`；
  - 迁移严格幂等；文件损坏时自动尝试从备份恢复，若无可用备份则交由用户确认是否恢复默认值，绝不静默清空配置。
