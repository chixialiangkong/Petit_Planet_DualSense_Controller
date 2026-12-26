# 震动来源独立性修复报告（v2.0.6）

## 1. 根因

1. **`feedback_mixer.py` 把单一 bed 增益当作脚步开关**
   原逻辑：

   ```python
   bed = bg["gain"] if live and bg["enabled"] and cfg["mode"] not in ("event","controller") else 0
   if bed and s and (moving or s.metrics[67] > .0001):
       bed *= action_gain(cfg, cfg["effects"]["Footstep"])
   ```

   `Footstep` 关闭后，整条背景混音通道被乘以 0；而脚步 accent 和游戏音频低频背景在 `native/dsp.cpp` 中原本写入**同一个 buffer**，因此关闭走路会连带静音环境与其他音频驱动反馈，用户表现为“其他动作也几乎不震”。

2. **原生 DSP 没有来源分离能力**
   旧 `pp_process()` 把 `ambient` 与 `step` 相加后写入一个输出，Python 层无法分别 gate，单纯删除上面的乘法只会让“关闭脚步后仍有脚步震动”。

3. **`feedback_fallback.py` 长按工具每 480 ms 重复 ToolSwing**
   未命中树木/矿石时也产生固定节奏的“假命中”反馈，且与砍树/采矿开关耦合。

4. **配置没有慢走/走路/奔跑/抛竿的独立开关**
   只有一个 `Footstep` 项，UI 无法表达“关走路但保留奔跑”。

## 2. 修复设计

### 2.1 原生 ABI：保留旧接口，新增 split 接口

`native/dsp.cpp` 将处理核心抽成 `process_core(src, dst, stepDst, ...)`：

- `pp_process()`：旧签名、旧行为（ambient + step 合并），兼容旧 DLL 调用与第三方工具。
- `pp_process_split()`：ambient 与 step 写入**两个独立 buffer**。
- `pp_mix_channels_split()`：分别接收 `ambientBed`、`stepBed`，独立增益后统一限幅输出。

`build/haptics/PetitAudio.dll` 已重新构建，ctypes 验证 5 个导出均存在：

```
pp_process True / pp_process_split True / pp_mix_channels True /
pp_mix_channels_split True / pp_voice True
```

### 2.2 Python 混音器

`Signal` 检测 DLL 是否导出 split ABI：

- 支持 split：分配 `ambient` / `step` 两块 buffer，`background` 作为 ambient 的兼容别名。
- 不支持：安全退回旧 `pp_process` + `pp_mix_channels`，但**移除 Footstep 对整条 bed 的乘法**。

`Mixer.render(..., gait=0)` 分别计算：

- `ambient_bed`：由 `cfg["ambient"]` 与 Environment 轨道共同决定；**新配置默认关闭**，避免背景音乐、NPC 对话、菜单持续驱动马达。
- `step_bed`：由 `movement_gain(cfg, gait)` 决定，只在真实音频冲击（`metrics[67] > .0001`）或确认移动时生效。

每个来源都独立经过静音期、背景冷却、duck、mixed 模式缩放；全局 `cfg["enabled"]` 与左右握把输出开关仍是最高优先级。

### 2.3 配置与迁移

`CONFIG_VERSION` 2 → 3（兼容 1/2/3）：

- 新增 `effects`: `SlowWalk`、`Walk`、`Run`、`ToolSwing`、`FishingCast`。
- 新增顶层 `ambient=False`（环境背景默认关闭）。
- v1/v2 配置升级时按旧 `Footstep.enabled/gain` 派生三个步态开关：
  - 老用户原本关闭 Footstep → 三个新步态全部关闭，**不会自动重新开启**。
  - 老用户保留的强度 → 原样迁移。
- 迁移前备份：v1 → `settings.before-v2.0.2.json`，v2 → `settings.before-v2.0.6.json`。

`Footstep` 保留为“旧配置兼容总闸”，只限制脚步，不再影响任何其它动作；UI 中明确标注其用途。

### 2.4 备用震动与钓鱼

- 移除长按 `use_tool` 每 480 ms 的 ToolSwing 循环；现在只在按键上升沿发一次轻操作反馈，且由独立的 `ToolSwing` 开关控制。
- 真实命中仍只由 `TreeChop` / `MiningHit` 音频确认事件触发；关闭 ToolSwing 不影响二者。
- `FishingCast`、`FishingBite`、`FishingPull` 各有独立开关；钓鱼状态机不因输出开关关闭而停止识别，关闭上钩仍可识别后续收线。
- 音频事件与手柄事件由 `ActionEventArbiter` 去重，高置信音频事件可 preempt 低置信备用提示。

### 2.5 设置界面

`ui/feedback.js` 在“震动控制”页直接列出慢走、正常走路、奔跑、脚步兼容通道、工具挥动、抛竿、上钩、收线等独立开关/强度/波形编辑，并新增“环境背景震动（默认关闭）”。实时状态区继续显示当前驱动模式、最近触发来源/动作、左右马达目标与写入值、不可用原因。

## 3. 验证结果

- `tests/test_v206_vibration_and_chitu.py::VibrationIndependenceTests`：20/20 通过，覆盖开关互不影响、强度独立、配置迁移、静止 60 秒、背景音乐、长按工具 30 秒、紧急停止、重连残留、音频/输入去重。
- 原生 DSP 测试：在重建 DLL 后全部通过（含连续震动保护不误伤离散动作）。
- 全量 Python 测试：**620 tests OK**。

## 4. 状态说明

所有验证均为**模拟/软件层面**：隔离配置目录、模拟音频 buffer、模拟手柄输入。未连接真实手柄，未做真机体感确认；真机体验仍需用户在目标设备上完成。
