# PetitPad Android 映射引擎深度优化方案

> 参考开源项目：`kinou-p/android-open-mapper`、`NanoMindExplorer/GameMapperMind`、`Genymobile/scrcpy`、`chixialiangkong/Petit_Planet_DualSense_Controller`、`huanxin886/PetitMeow` / `architect9331/MaaPetit`。
> 合规声明：盖世小鸡（GameSir App / G-Touch / V-Touch / GameHub）为商业闭源软件，本方案绝不逆向或复用闭源实现，仅合法借鉴其公开交互范式，所有底层机制均基于 Android 公开 API 与开源架构。

---

## 一、真机暴露的问题与根因定位

结合《星布谷地》真机测试现象（**X 与 B 均触发背包、左摇杆偶发朝固定方向走一步、多数按键无反应**），全链路排查已确认 6 个根因（均已首轮修复并纳入端到端回归测试，下一步按本方案做架构级升级）：

1. **坐标语义冲突**：旧版 `PcPetitPlanetScheme` 将 `close_ui (B)`、`context_exit (长按B)` 与 `bag (X)` 全部指向 `(0.950, 0.072)`，导致 B 键与 X 键均点击右上角背包（已改为 `SystemBack` 系统返回并保留用户自定义坐标覆盖）。
2. **Android 14+ 默认无障碍注入的先天局限**：无障碍 `dispatchGesture` 属于系统单流异步手势，高频 `continueStroke` 极易被国产 ROM / 全面屏防误触取消；取消后若未从摇杆中心重新拉出（`origin → target`），浮空摇杆会直接在边缘重新落点导致人物停步或朝固定偏差方向走一步。
3. **同毫秒 `DOWN + MOVE` 与拖拽阈值**：首帧推摇杆若 `ACTION_MOVE` 与 `ACTION_DOWN` 时间戳相同（`eventTime == downTime`）或位移小于游戏引擎 `pixelDragThreshold`（~18–24px），Unity/Unreal 易忽略移动仅处理落点。
4. **坐标系与旋转失步**：游戏全屏边到边渲染（含挖孔区），若服务扣除 `displayCutout` 边距或在竖屏启动后未监听横屏旋转，所有按键坐标会整体偏移 100px 以上，导致点击落在空地（「按键基本无反应」）。
5. **纯静态截图校准成本高**：不同手机/平板 HUD 按钮位置存在差异，靠“切出游戏截屏 → 导入截图 → 逐个盲猜”很难一次对齐。
6. **`getevent` 文本解析脆弱性**：通过子进程解析 `getevent -l` 文本易受不同 Android 版本输出格式、缓冲延迟与缺失 `absRanges`（如无符号 `0..65535` 蓝牙手柄）影响。

---

## 二、核心架构升级蓝图（5 大阶段）

### 阶段 1：确立「双引擎分级定位」与 UID 2000 零分配直注主力（参考 `android-open-mapper` / `scrcpy` / `GameMapperMind`）

- **引擎定位调整**：
  - **主力推荐引擎：内置无线调试 / Shizuku（UID 2000 `IInputManager.injectInputEvent` 直注）**
    - 直接发送真实 `SOURCE_TOUCHSCREEN` + `TOOL_TYPE_FINGER` 多指 `MotionEvent`，支持 10 指并发、`< 1ms` 注入延迟、不被无障碍单流串行手势打断。
  - **免调试轻量引擎：Android 14+ 无障碍引擎（`AccessibilityGestureScheduler`）**
    - 适合未开无线调试的快速尝鲜；通过 `Down+Move` 合并单笔画、取消后按 `origin → target` 自动重锚、`48ms` 稳态保活降频与原子 `OneShot(48ms)` 点击尽量提升稳定性，并在 UI 中坦诚告知多指极限场景推荐切换无线调试引擎。
- **多路径容错注入（参考 `scrcpy` / `OpenMapper`）**：
  - 优先 `injectInputEventToTarget(event, MODE_ASYNC, targetUid)`；
  - 针对 Flyme/MIUI/ColorOS 游戏模式对 UID 定向触控的偶发拒绝，严格确认前台包名一致后自动无缝降级为 `injectInputEvent(event, MODE_ASYNC)`，并记录通道健康指标（拒绝次数、平均延迟、P99 延迟）。

### 阶段 2：二进制 `evdev` 读取器升级（参考 `GameMapperMind`）

- 将 UID 2000 进程内的 `GamepadReader` 从 `/system/bin/getevent -l` 文本管道，升级为 **直接读取 `/dev/input/eventX` 原生二进制 `struct input_event` 流（64-bit 24 字节 / 32-bit 16 字节自动探测）**：
  - **优势 1（延迟与零 GC）**：彻底消除 `getevent` 子进程、stdout 行缓冲与字符串解析开销，复用 24 字节 `ByteArray` 缓冲区，零每帧对象分配。
  - **优势 2（精确硬件轴范围）**：启动阶段保留 `getevent -lp` / `getevent -i` 探针，并对缺失轴范围自动探测无符号 `0..65535` vs 有符号 `-32768..32767` 与 `0..255`，根治左摇杆偏死单一象限的问题。
  - **优势 3（同步帧 `EV_SYN / SYN_REPORT`）**：严格按内核 `SYN_REPORT` 边界提交合并后的 `(X, Y)` 对角向量，消除单轴先行导致的斜向抖动。

### 阶段 3：120Hz 固定步进帧合成器与多模式虚拟摇杆（参考 `GameMapperMind` / GameSir 公开交互设计）

- **独立固定时钟触控合成循环（60/90/120Hz）**：
  - 所有逻辑槽位（左摇杆、右视角、动作按钮、轮盘、菜单光标）先写入线程安全状态表，由单一高优先级调度线程按 `8ms / 11ms / 16ms` 固定步进输出合规的 Android 多指 `MotionEvent` 序列：
    - 严格保证 `eventTime > downTime` 且单调递增；
    - 多指针变更严格按 `ACTION_DOWN` → `ACTION_POINTER_DOWN` → `ACTION_MOVE` → `ACTION_POINTER_UP` → `ACTION_UP` 顺序原子提交，彻底杜绝多指索引错位。
- **左摇杆 3 步平滑起步（Smooth Ramp-Out）**：
  - 针对 Unity / Unreal 浮空虚拟摇杆的 `pixelDragThreshold` 判定，摇杆从静止启动时按 3 帧拉出：
    - `Frame 0 (t)`: `DOWN(origin)`
    - `Frame 1 (t+8ms)`: `MOVE(origin + max(24px, 35% * targetOffset))`
    - `Frame 2 (t+16ms)`: `MOVE(targetPos)`
  - 提供两种摇杆模式一键切换：
    1. **标准浮空摇杆模式（《星布谷地》推荐）**：落点位于左下安全区中心，任意方向顺滑拉出；
    2. **固定圆盘摇杆模式**：直接瞄准用户校准的摇杆盘中心，起步距离更紧凑。
- **右摇杆视角优化**：
  - 保留方向预置重锚（Smart Recenter Lead）与 dt 尖峰阻尼；
  - 重锚抬起/落指之间插入 `4–8ms` 间隔，防止部分游戏把同一毫秒内的 `UP + DOWN` 误判为瞬间大跨度滑动导致视角猛甩。

### 阶段 4：高级动作原语与游戏内所见即所得（WYSIWYG）悬浮调键

1. **新增 3 类高频动作原语**（参考 `GameMapperMind` 与 `Petit_Planet_DualSense_Controller`）：
   - **Radial Wheel（工具轮盘联动）**：按住 `LT` 打开《星布谷地》工具环时，自动按住轮盘中心并将左/右摇杆临时转为「从轮盘中心向 8 个扇区滑动」，松开 `LT` 即精准切出目标工具。
   - **Turbo 连发模式**：支持对交互/拾取（`A`）或使用工具（`RT`）开启可调频率连点（如 8–12 次/秒）。
   - **Directional Swipe 手势**：支持将单个按键或 DualSense 触控板四向滑动直接绑定为固定起终点滑动手势。
2. **游戏内所见即所得（WYSIWYG）悬浮调键编辑器**：
   - 在《星布谷地》运行时通过角落半透明小浮标（或组合键 `START + SELECT`）一键进入「调键模式」：
     - 屏幕直接叠加所有按键圆圈（`RT 工具`、`A 交互`、`X 背包`、`LB 冲刺`、`LT 工具环`、`LS 摇杆圈`）与当前游戏真实 HUD 重合显示；
     - 手指直接拖动圆圈对齐游戏按钮、双指/滑杆调摇杆半径；
     - 点「完成」立即保存为当前分辨率档位专属配置并立刻切回 `FLAG_NOT_TOUCHABLE` 恢复游玩（无需退回 App 截图）。

### 阶段 5：端到端实机闭环验收体系（让“游戏实际生效”可观测、可量化）

1. **第一层（自动化回环 · `receiver` 靶场）**：
   - 使用仓库内 `receiver` 触控靶场 App 实测：
     - 8 方向推左摇杆：检查轨迹起点一致、8 个方向角误差 `< 3°`、无中途断触；
     - 5 指并发（左摇杆 + 右视角 + RT + A + LB）：检查无 pointerId 错乱、松手后残留触点 = `0`。
2. **第二层（游戏内可视化核对 · `TouchDebugOverlay`）**：
   - 已内置「游戏内触点可视化调试」开关，进《星布谷地》直接看到左摇杆绿色拖动向量与每个按键的青色落点波纹，1 秒定位任何坐标偏移或系统打断。
3. **第三层（遥测指标与自动降级提示）**：
   - 统计每分钟注入成功率、无障碍 `cancelledBatches` 次数、`targetValid` 失焦次数；一旦无障碍连续取消超过阈值，直接在诊断页明确建议切换无线调试主力引擎。

---

## 三、推荐实施优先级（MVP → 正式版）

| 优先级 | 改造项 | 预期收益 | 预计工作量 |
|---|---|---|---|
| **P0（已完成首轮）** | B/X 背包坐标去重 + 左摇杆 360° 最小拖拽阈值 & 单调时间戳 + 旋转同步 + 全屏坐标 + 触点可视化调试 | 立刻消除 B 误开背包、左摇杆固定方向走一步、坐标整体偏移 | 已落地 |
| **P1（最立竿见影）** | **游戏内 WYSIWYG 悬浮拖拽调键** + 默认引擎策略向 UID 2000 倾斜 + 3 帧摇杆平滑起步 | 彻底解决不同手机“按键点不准/无反应”，10 秒完成实机校准 | 2–3 天 |
| **P2（底层低延迟）** | **二进制 `/dev/input/eventX` 读取器** + 120Hz 固定步进帧合成器 + 重锚防甩视角间隔 | 消除文本解析抖动与多指偶发卡顿，手感对齐商业映射器 | 2–3 天 |
| **P3（体验进阶）** | **LT 工具环轮盘联动** + Turbo 连发 + 分辨率云/本地模板导出分享 | 《星布谷地》主机级操作闭环体验 | 1–2 天 |
