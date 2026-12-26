# PetitPad v2.0.7 最终稳定性与全手柄兼容性深度修复报告

日期：2026-12-19 · 项目：`D:/Agent_Project/miHOYO/PetitPad` · 版本保持 v2.0.7

> 本报告所有结论均标注验证等级：**源码审查通过 / 自动化测试通过 / 虚拟设备模拟通过 / 合成音频测试通过 / 合成画面测试通过 / 真实游戏画面验证通过 / 真实手柄验证通过 / 尚未验证 / 测试未通过**。本次环境无真实手柄、真实游戏画面与实体马达测量条件，凡涉及实机的项一律为「尚未验证」。

---

## 1. 修复前完整测试基线

- 工作区：HEAD `18a48e2`，大量未提交修改全部保留；未 `git reset --hard`、未 `git clean`、未删除用户配置、未覆盖历史构建、未提交或推送。
- 修复前对照副本：`archive/baseline-before-compat-final-20261219/`（91 个源码/UI/Native/测试文件 + `SOURCE_SHA256.txt`）。
- 修复前构建 SHA256 与任务记录一致：管理员 `BE98448C…BBF5A`，普通 `F5219D80…57209`。
- 修复前测试：**731 项 Python 测试全部通过**（69.0 s）；JS 4 项通过；输入热路径 apply_actions median 0.0059 ms / p95 0.0068 ms。
- 历史报告：`V207_HAPTICS_FINAL_STABILITY_REPORT.md`、`V207_HAPTICS_ARCHITECTURE_REPORT.md` 等已通读。

## 2. 8 个问题的复现与根因（逐项）

### 问题1【P0】输入预设与震动预设耦合导致赤兔 LT 错误释放
- **复现**：虚拟设备 + 真实调用链 `resolve_device_preset()` → `daemon._sync_input_policy()` → `engine.chitu`。旧配置 `devicePresets={"xinput:045e:028e":"betop_kunpeng_50"}` 接到「魔派 赤兔 2」时，`engine.chitu=False`，释放确认退化为 2 帧/80 ms，长按中产生 `LEFTDOWN/LEFTUP/LEFTDOWN`。
- **根因**：`daemon.py` 用**震动预设解析结果**决定赤兔输入保护（`self.engine.chitu = preset == CHITU_PID`），输入稳定性策略没有独立入口。
- **修复**：在 `betop_kunpeng50.py` 新增 `resolve_input_profile()`，只读实体设备身份与显式输入覆盖，绝不读 `devicePreset/devicePresets/xinputProfiles`；`daemon._sync_input_policy()` 改用它。配置新增独立 `inputProfiles`；`feedback_manual.set_device_preset()` 在用户手动选择时写入会话级/持久输入策略，不再隐式耦合震动预设。【源码审查通过】【自动化测试通过】【虚拟设备模拟通过】

### 问题2【P0】NS Pro 关闭动作后仍补发历史非零震动
- **复现**：`SwitchWindow.SHORT_PULSE_BUDGET=.05`，关闭动作并保存后，等待窗口的历史峰值仍在 48 ms 被发送。
- **根因**：动作关闭/强度归零时，服务层未取消设备写入线程 coalescing 窗口中的待发峰值，`SwitchWindow.select()` 在“自然结束”语义下补发属于已关闭动作的峰值。
- **修复**：`Writer` 持有实例 `self._window` 并新增 `cancel_pending_pulse()`（直接取消，不依赖线程下次消费）；服务在配置变化检测到动作静音或全局强度/握把通道归零时调用它。多动作并存时只丢弃窗口峰值，其他合法动作继续渲染。【源码审查通过】【虚拟设备模拟通过】【自动化测试通过】

### 问题3【P0】NS Pro 紧急停震资格、无限补发循环与备用报告时序
- **3.1 复现**：非零写入提交后返回失败/超时 + 迟到 NACK，`_switch_nonzero_generation` 未更新，`can_attempt_emergency_stop()` 失效。
  - **修复**：新增 `_last_nonzero_attempt_generation`/`nonzero_write_uncertain`/`hardware_may_be_active`/`last_stop_success_generation`；写入尝试前即记录 attempt，成功才记 success；`can_attempt_emergency_stop()` 改用“本代次尝试过非零”判定。
- **3.2 复现**：0.88 s 内 14 次停止、7 次中性补发失败；补发失败重入队时 `attempts` 被重置为 0，形成无限循环。
  - **修复**：引入统一停止任务总预算 `MAX_STOP_TOTAL_ATTEMPTS=24`，跨首次/补发/快速/低频恢复共享；`_queue_stop_locked(fresh=False)` 保留预算，耗尽后明确记录“停止状态不确定”并终止任务。
- **3.3 复现**：64 B 停止包失败后 49 B 备用包间隔仅约 0.013 ms；紧急停止成功后诊断仍显示上次非零值。
  - **修复**：紧急停止备用长度重试与普通震动统一发送时序（每次写入尝试含失败都记录时间戳并遵守最小间隔）；成功后同步 `written_left/right=0`、`last_encoded` 来源、`last_stop_success_generation`、`hardware_may_be_active=False`。【源码审查通过】【虚拟设备模拟通过】【自动化测试通过】

### 问题4【P1】持续震动保护吞掉真实钓鱼事件
- **复现**：`voice_latch=True` + `voice_blocked=now+1` + Walk 隔离时，Walk 异常触发保护后冷却期内真实咬钩有效帧 0。
- **根因**：`confirm_new_event()` 清除了 `voice_latch`，但 `Mixer.play()`/`render()` 仍用全局 `now < voice_blocked` 拦截。
- **修复**：引入按来源的短期“确认授权” `_confirmed_grant`：真实确认的钓鱼三阶段可绕过普通动作异常冷却，但设备级保护 `bg_latch` 与用户/设备级 `emergency_hold` 始终优先；授权带时效、过期不复活；`halt_gameplay`/`emergency_stop` 清理授权。【源码审查通过】【虚拟设备模拟通过】【自动化测试通过】

### 问题5【P1】菜单波动截断咬钩及错误阶段补发
- **复现**：咬钩等待期间菜单波动 70 ms 后仅剩 1 个有效帧；进入 reel 阶段后仍补发咬钩。
- **根因**：`_fish_played` 在 `Mixer.play()` 成功后即标记，未确认硬件输出；待输出事件恢复时未校验事件对应阶段。
- **修复**：`_flush_pending_fishing()` 增加 `FISHING_EVENT_PHASES` 阶段合法性校验（Cast→cast/wait、Bite→wait/hooked、Pull→reel/pull）；阶段已推进时废弃旧事件；取消钓鱼/稳定菜单由 `_halt_gameplay()` 立即清空；保留已有的短波动 0.65 s 待输出恢复与会话去重。【源码审查通过】【虚拟设备模拟通过】【自动化测试通过】

### 问题6【P1】钓鱼图标消失后仍用历史候选误触发
- **复现**：图标 0.20 s 出现、0.42 s 消失、0.70 s 最新匹配为负，仍错误触发咬钩。
- **根因**：视觉工作线程只更新 `result`，连续负匹配不清空旧的高置信度候选，`max_age=1.5` 使旧结果继续有效。
- **修复**：`FishingVision.run()` 增加连续负匹配计数（连续 2 帧 score<0.45）撤销历史候选；消费前仍需最新有效画面；黑屏/失焦/遮挡走兼容降级；无真实模板时用本地校准，未编造默认模板。【合成画面测试通过】【虚拟设备模拟通过】【源码审查通过】

### 问题7【P1】NS Pro 初始化矛盾 ACK 判断
- **复现**：`03-30` 写入成功、`48-01` 成功、有输入报告、`ack03=False`、`ack48=True` 仍被认定完全就绪。
- **根因**：`switch_feedback_ready` 中 `ack48 is True` 可直接使最终判断成立。
- **修复**：新增 `switch_init_mode` 分类（标准/兼容模式已确认、兼容待验证、输入正常但震动未知、初始化失败、明确被拒绝），明确 NACK（含矛盾 ACK）一律拒绝；无身份无应答的兼容设备不得获得输出资格；NS Pro 2 独立协议保留。【源码审查通过】【虚拟设备模拟通过】【自动化测试通过】

### 问题8【P1】Xbox 独立调校与跨设备参数隔离
- **复现**：旧通用 Xbox 配置（左起振 38%/右 34%/boost）切到飞智后起振继承旧值但曲线来自另一回退源。
- **根因**：`resolve_device_context()` 的曲线从 `dev_key` 取，`shape_device_output()` 的起振从 `dev_key→legacy→cfg` 取，来源不一致。
- **修复**：`DeviceTuningContext` 新增 `xinput_profile` + `xinput_profile_source`，在解析阶段一次性生成完整有效配置；曲线、boost、起振、增益全部同源；`shape_device_output()` 统一读取。【源码审查通过】【虚拟设备模拟通过】【自动化测试通过】

## 3. 关键修改文件与函数

| 文件 | 关键改动 |
|---|---|
| `gamepad/betop_kunpeng50.py` | 新增 `resolve_input_profile()`、`inputProfiles` 迁移与解析 |
| `gamepad/daemon.py` | `_sync_input_policy()` 用独立输入解析；诊断暴露输入/震动预设独立 |
| `gamepad/feedback_manual.py` | `set_device_preset()` 同步独立输入策略（会话级 + 持久） |
| `gamepad/feedback_config.py` | `defaults()`/`merge()` 支持 `inputProfiles` |
| `gamepad/feedback_device.py` | `Writer.cancel_pending_pulse()`、实例 `_window`、停止总预算、`_queue_stop_locked(fresh=)` |
| `gamepad/feedback_service.py` | 配置变化取消待发峰值、待输出事件阶段校验、诊断字段 |
| `gamepad/feedback_mixer.py` | 按来源确认授权、`emergency_stop()`、来源隔离保护 |
| `gamepad/hid_native.py` | 非零写入状态机、紧急停震资格/时序/状态同步、`switch_init_mode` |
| `gamepad/fishing_vision.py` | 连续负匹配撤销历史候选 |
| `gamepad/feedback_tuning.py` | `EffectiveFeedbackProfile`（`xinput_profile`）统一 XInput 参数来源 |
| `tests/test_v207_compat_final.py` | 新增 25 项走真实调用链的复现/回归测试 |

## 4. 输入与震动预设解耦方案

- 输入策略：`resolve_input_profile()` → 优先级 ①用户对该实体设备的显式输入覆盖（会话/持久）②可靠赤兔名称身份 ③通用策略；完全不读震动配置。
- 震动策略：`resolve_device_preset()` 保持原职责，供 UI 与渲染使用；两者互不影响。
- 旧配置迁移：旧 `devicePresets`/`devicePreset` 不再影响输入保护；用户意图通过独立 `inputProfiles` 表达，无法确认身份时用会话级安全策略。

## 5. 赤兔旧配置迁移与 LT 专项结果

- 北通/PXN/Xbox/飞智旧震动配置接赤兔 → 输入保护保持 3 帧/100 ms（【虚拟设备模拟通过】）。
- 赤兔 LT 连续按住 **300 秒**（36000 帧）+ 每 30 秒保存震动设置污染：仅 1 次 `LEFTDOWN`、0 次提前 `LEFTUP`、0 次重复 `LEFTDOWN`，正常松开才产生唯一 `LEFTUP`（【虚拟设备模拟通过】，18.1 s 可控时钟）。
- 普通 Xbox/DualSense/飞智/北通未继承赤兔输入保护；用户显式选 `generic_xinput` 才关闭。

## 6. NS Pro 短脉冲取消与停止恢复生命周期

- 短脉冲保留：自然结束仍在 50 ms 预算内补发一次；明确取消（关闭动作/菜单/失焦/切换/断开）立即丢弃（【虚拟设备模拟通过】）。
- 停止恢复：一次停止请求含 `stop_request` 语义（代次 + 统一总预算 24），首次/补发/快速(8)/低频(90) 共享预算；部分成功不重置；耗尽记录“不确定”。交替故障测试中写入次数受限、无无限循环。

## 7. 持续保护隔离与钓鱼事件生命周期

- 保护分三层：事件来源（confirmed grant）、混合器（按来源隔离 + 时效解除）、设备层（`bg_latch`/`emergency_hold` 不可绕过）。
- 钓鱼事件阶段：Cast/Bite/Pull 各自合法阶段；待输出事件恢复时校验阶段与会话；提竿进入 reel 后旧咬钩作废；同一次咬钩只一次完整反馈。

## 8. 全设备震动参数隔离与 Xbox 左右马达

- Xbox 左右独立起振/停止阈值、左右增益、曲线、弱震补偿、16 位双马达速度输出保持；参数统一来自 `xinput_profile`，不再部分继承。
- DualSense USB 高清/蓝牙 HID/自适应扳机、DS4、NS Pro、NS Pro 2、北通鲲鹏 20/50、飞智、PXN-P50S 等既有分流保持不变，回归通过（【源码审查通过】【虚拟设备模拟通过】，**均未真实手柄验证**）。

## 9. GitHub 参考与采用方案

核对 XInput `XInputSetState`/`XINPUT_VIBRATION`（0–65535 双马达）、SDL hidapi Switch 与 Linux hid-nintendo（0x03/0x48 初始化、0x10 报告、中性 `00 01 40 40`、约 30 ms 最小间隔）、dekuNukem HD Rumble 编码与子命令 ACK 说明；采用其协议行为独立实现，未复制代码。项目调校倍率/补偿/节奏为本地经验值，不宣称厂商标定值。

## 10. 性能对照（修复前 vs 修复后，同环境同源）

| 指标 | 修复前 | 修复后 | 结论 |
|---|---:|---:|---|
| apply_actions median (ms) | 0.0059 | 0.0058 | 无退化 |
| apply_actions p95 (ms) | 0.0068 | 0.0067 | 无退化 |
| `resolve_input_profile` median (µs) | — | 10.8 | 新入口，轻于旧解析 |
| `resolve_device_preset` median (µs) | 46.1 | 46.1 | 不变 |

说明：新建的输入解析比其替代的震动解析更轻量；未测真实 CPU/内存/句柄/线程/延迟（**尚未验证**）。

## 11. 全部自动化测试结果

| 类别 | 结果 | 证据边界 |
|---|---|---|
| Python 基线（修复前） | 731 项通过 | 修复前 |
| Python 最终 | **755 项通过，0 失败**（70 s） | 含新增 24 项兼容最终测试 |
| 赤兔/稳定性专项 | 79 项通过 | 虚拟设备 |
| JavaScript | 4 个脚本全部通过 | 无人工浏览器交互验收 |
| Native DSP | 重新编译成功，ABI 5 符号齐全 | 未测真实音频延迟 |
| 源码一致性 | 46 gamepad 模块 + 21 资源匹配 | full 包 --check-source 通过 |
| 无手柄启动 | 通过（version=2.0.7） | 未接实体手柄 |
| 退出归零 | Writer `finally` 路径 + 紧急停止测试通过 | 虚拟设备 |

## 12. 两个 EXE

| 版本 | 路径 | 字节 | SHA256 | 校验 |
|---|---|---:|---|---|
| 管理员版 | `dist/v207-haptics-compatibility-final/PetitPad.exe` | 27,746,849 | `7422E98AF7D32CA2F942A853EBF6F9D6AC2BEAB68241D344DE312120C2137179` | full bundle verified，menu_nav_available=true |
| 普通权限版 | `dist/v207-haptics-compatibility-final/standard/PetitPad.exe` | 27,721,682 | `BC9DB9E23D8648CA5719494FDAE6EC195AE8E8A4FCBB8161637B6295DA368E1B` | lite bundle verified，menu_nav_available=false |

Native DLL：`build/haptics/PetitAudio.dll`，SHA256 `E8B254830627BE0D2A37579374567E1B20541AD58DAF26BB78B97642F15C7F2E`。构建时间 2026-12-19 13:28–13:29 +0800。

## 13. 已知剩余问题与尚未验证项

- **真实手柄验证通过：无**；**真实游戏测试通过：无**；**真实游戏画面验证通过：无**。所有品牌/连接模式、实体马达起振、蓝牙延迟、NS Pro 兼容手柄真实 ACK 行为均尚未验证。
- 弱震补偿只保证编码非零，不保证实体马达可感知；极低强度需实机确认。
- 环境震动保持取消：Rain/WaterSplash 已从素材与配置移除，旧迁移禁用环境项；本次未恢复，回归通过（【自动化测试通过】）。
- 建议实机顺序：普通版无手柄启动 → 设置保存/重启 → 各手柄动作与停震 → NS Pro 握手/短脉冲/迟到 NACK/补发 → 赤兔 LT 长按 60/300 s → 菜单 10 ms–5 s 波动咬钩 → 真实图标校准与三阶段 → 导出中文诊断报告。

## 14. 验证等级汇总（需求十五第24项）

- 源码审查通过：8 个问题全部。
- 自动化测试通过：8 个问题全部（755 项总通过）。
- 虚拟设备模拟通过：问题1/2/3/4/5/7/8；问题6 为合成画面。
- 合成音频测试通过：沿用既有钓鱼三阶段音频模拟（本轮未破坏）。
- 合成画面测试通过：问题6。
- 真实游戏画面验证通过：**无（尚未验证）**。
- 真实手柄验证通过：**无（尚未验证）**。
- 测试未通过：无。
