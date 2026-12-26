# PetitPad v2.0.7 震动系统最终稳定性修复报告

日期：2026-12-19 · 项目：`D:/Agent_Project/miHOYO/PetitPad` · 版本保持 v2.0.7

本报告所有结论均标注验证等级：**源码审查通过 / 自动化测试通过 / 虚拟设备模拟通过 / 合成音频测试通过 / 合成画面测试通过 / 真实游戏画面验证通过 / 真实手柄验证通过 / 尚未验证 / 测试未通过**。本次没有真实手柄、真实游戏画面和实体马达测量条件，凡涉及实机的项一律为「尚未验证」。

## 1. 修复前状态与基线

- 工作区：HEAD `18a48e2`，大量未提交修改；按任务要求全部保留，未 `git reset --hard`、未 `git clean`、未覆盖历史构建、未删除用户配置、未提交或推送。
- 对照产物：`dist/v207-haptics-architecture/` 两个 EXE 的 SHA256 与任务给出值一致（管理员 `0F9F5485…A7692`，普通 `2D8A2C9F…D685E`）。
- 修复前测试：`715` 项 Python 测试通过（与上一轮报告一致）；JS 4 项通过。性能基线沿用 `docs/V207_HAPTICS_ARCHITECTURE_REPORT.md`：120 Hz 输入均值约 1.095 ms、P99 2.820 ms、工作集约 43.28 MiB，真实手柄与游戏延迟未测。
- 11 个问题的复现均通过新增/既有测试或源码调用链定位；对「普通工具长按 350 ms 后脚步反馈为 0」等既有描述，确认根因是工具松开后 `aim→cast→wait(60s)` 排他状态吞掉脚步识别（【源码审查通过】+【自动化测试通过】）。

## 2—12. 11 个问题的根因、修复、前后对照

### 问题1【P0】普通工具误进入钓鱼状态

- 根因：`Fishing.context()` 中工具松开且时长 ≥180 ms 直接进入 `cast`；`expire()` 在抛竿超时后 `resync` 到 `wait`，`Detector.detect()` 对 `wait/hooked/reel/pull` 无条件 `return`，音频脚步路径也要求 `fishing.phase == "idle"`。60 秒 `wait` 因此吞掉脚步、跳跃、砍树与挖矿。
- 修复：`gamepad/feedback_events.py` 引入 `evidence`（none/candidate/confirmed）、`cast_source`、`evidence_reason` 与 `confirmed` 属性。工具按下/松开只能产生候选；只有音频或画面确认才 `confirmed`。`Detector.detect()` 仅对已确认会话排他；候选状态下继续识别其他动作，`TreeChop`/`MiningHit`/`JumpTakeoff` 确认后结束冲突候选。`feedback_capture.py` 的脚步路径改为 `not fishing.confirmed`。
- 前后对照：350 ms 工具长按后，原先进入 60 秒排他 `wait` 且脚步有效帧 0；现在保持候选且脚步模板可继续识别（【虚拟设备模拟通过】+【自动化测试通过】）。50 ms–60 s 全时长均不会确认钓鱼（【自动化测试通过】）。
- 验证：新增 `FishingContextTests` 4 项；既有 `test_fishing.py`、`test_v207_pipeline.py` 通过。

### 问题2【P0】抛竿超时伪造 FishingCast

- 根因：`feedback_capture.py` 仅凭 `cast→wait` 状态变化播放抛竿；`feedback_service.py` 在 `aim→cast` 且音频不可用时以 `SOURCE_FALLBACK` 播放抛竿。超时 `resync` 与纯工具输入因此都能触发抛竿震动。
- 修复：抛竿播放必须同时满足 `cast_recognized` 且 `cast_source == "audio"`；删除服务层 `aim→cast` 的 fallback 抛竿。画面确认时 `cast_source="vision"`；无可靠证据时不产生钓鱼事件，只保留普通工具反馈（受工具开关控制）。
- 前后对照：无音画证据时 `FishingCast/FishingBite/FishingPull` 均为 0；真实证据仅触发一次（【虚拟设备模拟通过】+【合成音频测试通过】）。没有使用固定时间伪造咬钩。
- 验证：新增测试覆盖候选不确认、超时不确认；既有 `test_v207_pipeline.py` 三阶段通过。

### 问题3【P0】NS Pro 初始化判断过宽

- 根因：`switch_feedback_ready` 只检查 `48-01` 写入与默认 `ack48=True`，不检查 `03-30`、当前连接的有效输入报告，也不区分显式 NACK。
- 修复：`hid_native.py` 要求 `03-30`、`48-01` 写入成功、`frames_received > 0`、无 `ack48=False`；无 ACK 的兼容模式要求明确设备身份；所有历史应答按代次清空。
- 前后对照：`0x03` 失败 / NACK / 0 输入报告 / 仅 `0x48` 成功时由 True 改为 False；完整握手 + 输入报告时 True（【虚拟设备模拟通过】+【自动化测试通过】）。
- 验证：新增 `SwitchProtocolTests.test_ready_requires_mode_switch_and_current_input`；更新 8 处旧测试，补充真实 0x30 输入报告证据（未降低断言）。

### 问题4【P0】迟到 NACK 后无法停止

- 根因：`force_zero()` → `write_output()` 受普通 `switch_feedback_ready` 限制；NACK 后资格撤销，已发送非零震动的设备失去归零能力。
- 修复：新增 `can_attempt_emergency_stop()` 与 `emergency_stop_switch()`。仅允许当前代次曾尝试/成功输出非零、仍连接且可写、身份已确认的设备发送中性报告 `00 01 40 40 00 01 40 40`；不发送非零数据、不绕过物理断开/只读接口。`force_zero()` 在普通路径失败时走该独立路径。
- 前后对照：NACK 后普通写输出为 False，但紧急归零成功且写入字节为中性编码；断开后不再写入（【虚拟设备模拟通过】）。
- 验证：新增 `test_late_nack_still_allows_neutral_emergency_stop`。

### 问题5【P0】NS Pro 停震补发失败无恢复

- 根因：Writer 在 50 ms 后补发一次中性包，失败只记录错误，`pending_stop_count` 归零，通信恢复后不再归零。
- 修复：`feedback_device.py` 的 `repeat_neutral` 失败时重新进入有限强制停止任务（快速重试 → 低频恢复上限），记录 `neutral_repeat_attempts/failed`；新合法动作、设备切换或新代次会取消旧任务；停止绕过重复包缓存。`hid_native._write_raw()` 同步/异步路径均核对实际写入字节数，短写不再算成功。
- 前后对照：补发失败从「仅记日志」变为「重新排队恢复」；短写从 True 改为 False（【虚拟设备模拟通过】）。
- 验证：新增 `test_neutral_repeat_failure_requeues_finite_recovery`、`test_short_write_is_not_reported_as_success`；同步更新 4 个虚拟 `WriteFile` 以返回真实写入字节数。

### 问题6【P1】NS Pro 限频吞掉短脉冲

- 根因：`SwitchWindow.select()` 只保存最新峰值，零值到达即清空 pending。
- 修复：`feedback_render.py` 的 `SwitchWindow` 以 `(state, deadline, generation)` 保存事件峰值，60 ms 上下文相关，自然结束保留至 50 ms 预算内窗口打开时补发一次；明确停止/菜单/失焦/设备切换调用 `cancel()` 立即丢弃；Writer 传入连接代次并在明确停止时设置取消标志。
- 前后对照：10–30 ms 短脉冲不再因窗口未到而丢失；用户停止后不会补发（【可控时钟 + 虚拟设备模拟通过】）。
- 验证：新增 `test_short_pulse_survives_send_window_until_explicit_cancel`；更新 `test_architecture207` 的窗口断言以覆盖新语义（更强而非更弱）。

### 问题7【P1】NS Pro 弱收线退化

- 根因：`FishingPull` 右振幅倍率 0.88 叠加多级缩放后，4%–5% 全局强度下部分帧编码为中性。
- 修复：`switch_output()` 对已通过门控的离散动作做有限弱值补偿（`0.012 + 0.25×value`，仅 `0<value<0.015`），保留强弱层次；零值、关闭通道、取消、手动测试与停止不补偿。
- 前后对照：4%–5% 合法弱事件从 0 帧变为可编码非零帧；0% 仍严格为零（【虚拟设备模拟通过】；**真实可感知震感尚未验证**）。
- 验证：新增 `test_weak_fishing_pull_is_compensated_but_zero_stays_zero`。

### 问题8【P1】持续保护吞掉真实钓鱼事件

- 根因：`Mixer.quarantined` 是永久集合，`confirm_new_event()` 对同名事件一律拒绝，脚步异常可长期锁住咬钩。
- 修复：`feedback_mixer.py` 增加 `quarantine_until`，隔离按事件生命周期到期；`confirm_new_event()` 在冷却后允许同名新事件解除，并允许真实钓鱼三阶段在冷却期内独立解除闩锁；普通旧信号不能自行解锁；设备层持续保护保留。
- 前后对照：脚步异常不再永久锁住咬钩；旧异常不会周期自动恢复（【虚拟设备模拟通过】）。
- 验证：新增 `test_quarantine_expires_and_real_bite_can_rearm`；既有 `test_feedback_engine.py`、`test_v203_rumble_instance_fixes.py` 通过。

### 问题9【P1】菜单短波动吞掉咬钩

- 根因：`_play_arbitrated()` 在 `Mixer.play()` 返回 True 后立即标记 `_fish_played`，但输出可能被门控清除；事件被永久视为已反馈。
- 修复：`feedback_service.py` 增加 `_fish_pending`：门控不允许时不标记完成，保留 0.65 s 待输出事件；恢复且会话/阶段仍有效时由 `_flush_pending_fishing()` 补播一次；稳定菜单/失焦/取消/会话变化由 `_halt_gameplay()` 立即清除。
- 前后对照：短菜单波动下咬钩从「0 帧"变为」恢复后一次完整反馈；同一咬钩不重复（【虚拟设备模拟通过】）。
- 验证：新增 `test_brief_menu_block_defers_bite_without_duplicate`、`test_stable_menu_clears_pending_event`。

### 问题10【P1】画面候选提前消费

- 根因：`FishingVision.request()` 在返回候选时立即 `cancel()`；服务层先检查 0.7 s 时间窗，导致提前出现并持续显示的图标被丢弃，重建任务又要求图标先消失。
- 修复：`request()` 只观察、不消费，新增 `consume()`；服务层通过 `max_age=1.5` 保留等待阶段的早期候选，上下文、阶段和会话有效时才消费；视觉确认写入 `evidence="confirmed"` 与 `cast_source="vision"`。
- 前后对照：0.38 s 出现且持续显示的图标不再丢失；黑屏/遮挡/异常仍降级（【合成画面测试通过】+【虚拟设备模拟通过】；**真实游戏画面尚未验证**）。
- 验证：新增 `test_candidate_survives_until_context_is_valid`；既有 `test_architecture207` 视觉用例通过。

### 问题11【P1】Xbox 调校、设备配置串用、PXN 弱震

- 根因：`device_profile_key()` 只按 kind:vid:pid，Xbox 360 / MOBAPAD Chitu / 飞智共用 `xinput:045e:028e`；PXN 分支固定门槛 0.015 使 5% 强度的 FishingCast/FishingPull 归零。
- 修复：`betop_kunpeng50.py` 将品牌 token 或本地身份摘要加入配置键（不保存原始序列号/路径），保留旧键仅用于历史配置读取；用户显式选择 auto 后不再被旧通用键覆盖；`feedback_manual.py` 写入显式 auto 标记。`feedback_tuning.py` 对 PXN 合法弱动作做有限补偿，零值/关闭通道不补偿；Xbox 左右起振/曲线、北通与 DualSense 独立参数保持不变。
- 前后对照：三个同 VID/PID 品牌生成三个不同键；PXN 弱事件从 0 变为可编码非零，0% 仍为零（【虚拟设备模拟通过】+【自动化测试通过】）。
- 验证：新增 `DeviceProfileTests` 2 项；更新 1 处旧配置迁移断言以反映「显式 auto 不被旧通用键覆盖」的新语义。

## 13. 钓鱼视觉与音频融合、持续保护、菜单处理

- 视觉候选经过「观察 → 连续帧确认 → 保留 → 服务层上下文校验 → 消费 → 阶段去重」；音频与画面共享 `_fish_played` 会话去重，同一次咬钩只产生一次完整事件（内部允许原有双击包络）。
- 持续保护三层：事件合法性（证据等级）、混合器生命周期隔离、设备写入与归零恢复；保护触发需要新的有效事件或明确状态变化解除。
- 菜单/失焦/退出/设备切换立即 `_halt_gameplay()`：清包裹、清待播放、强制停止并取消 NS 待发短脉冲；短暂状态波动使用防抖与 0.65 s 待输出恢复区分。

## 14. 设备兼容矩阵

以下均为【源码审查通过】+【虚拟设备模拟通过】，**没有真实手柄验证**：

| 设备 | 本次检查 |
|---|---|
| Xbox 360 / One / Series、通用 XInput | 左右独立参数、短脉冲、零值归零、配置键隔离 |
| DualSense USB / 蓝牙 / DS4 | 专用后端、高清触觉、自适应扳机、Stop 路径未改动，回归通过 |
| NS Pro 初代 USB / 蓝牙 | 握手状态机、紧急归零、补发恢复、短脉冲、弱收线全部模拟 |
| NS Pro 2 | 独立实验协议仍隔离，未套用初代参数 |
| 北通鲲鹏 20/50、飞智、盖世小鸡、八位堂、谷粒 | 沿用既有分流；配置键不再与 Xbox 通用键串用 |
| 魔派赤兔 | 名称级识别与 LT 释放确认未改动；写入失败/配置保存不触发输入释放（既有回归通过） |
| PXN-P50S | 专用识别、手动测试与最大限制保留；新增合法弱震补偿 |
| WinMM / 只读 HID / 未知设备 | 能力检测保守，不虚假标记震动能力 |

## 15. GitHub 参考与采用内容

核对了 XInput `XINPUT_VIBRATION`/`XInputSetState` 与 SDL XInput 的 0–65535 双马达语义、SDL hidapi Switch 与 Linux hid-nintendo 的 0x03/0x48 初始化、0x10 报告与中性 `00 01 40 40`、约 30 ms 最小间隔、dekuNukem 的 HD Rumble 编码表与子命令 ACK 说明。采用其协议行为独立实现，未复制代码；本项目调校参数（倍率、补偿、节奏）为本地经验值，不宣称厂商标定值。

## 16—18. 自动化、性能与构建

| 类别 | 结果 | 证据边界 |
|---|---|---|
| Python 基线 | 715 项通过 | 修复前 |
| Python 最终 | **731 项通过，0 失败**（207.408 s） | 含新增 `tests/test_v207_final_stability.py` 16 项 |
| JavaScript | `control_status.cjs`、`v207_rumble.cjs`、`winmm_axes.cjs`、`workbench_recovery.cjs` 全部通过 | 无人工浏览器交互验收 |
| Native DSP | 重新编译；`PetitAudio.dll` SHA256 `b2f19c79…43adf0`；两包 full --check-source 通过 | 未测真实音频设备延迟 |
| 配置迁移 | v1–v3 旧配置、显式 auto、品牌键隔离通过 | 模拟配置 |
| 构建资源 | 每包 46 个 gamepad 模块、21 项资源（含 DLL），菜单导航可用，无归档环境资源 | 静态校验 |
| 性能 | 修复前基线见架构报告；本次未重测同环境对照，新增逻辑均为状态判断与有限次数写入 | **尚未验证**真实 CPU/内存/句柄/输入延迟对照；不得据短测宣称无退化 |
| 长期稳定性 | 既有 `test_deep207` 300 s 可控时钟场景通过 | 非实体设备、非长时间实机 |

## 19. 两个 EXE

| 版本 | 路径 | 字节 | SHA256 | 构建时间 |
|---|---|---:|---|---|
| 管理员版 | `dist/v207-haptics-final-stability/PetitPad.exe` | 27,740,951 | `be98448cc490441bbde12d9275b9aaf9fdcafdceebd417b2ea703d1f887bbf5a` | 2026-12-19 02:33:53 +0800 |
| 普通权限版 | `dist/v207-haptics-final-stability/standard/PetitPad.exe` | 27,740,478 | `f5219d80a136c7f4b966457c0142adf817303f20b4f299e42742b4c991257209` | 2026-12-19 02:35:00 +0800 |

两包均通过完整打包校验，版本号保持 v2.0.7，历史构建未覆盖。构建脚本末尾清理临时目录被环境的批量删除保护拦截，但 EXE 已生成并完成校验，不影响交付。

## 20. 已知剩余问题与尚未验证项

- **真实手柄验证通过：无**；**实际游戏测试通过：无**；**真实游戏画面验证通过：无**。所有品牌/连接模式、实体马达起振、蓝牙延迟、NS Pro 兼容手柄真实 ACK 行为均尚未验证。
- 弱震补偿只保证编码非零，不保证实体马达可感知；极低强度需要实机确认。
- 旧配置迁移在品牌身份明确时优先真实身份；若用户希望保留旧通用参数，需要在设置中显式选择对应预设。
- 建议实机顺序：普通版无手柄启动 → 设置保存/重启 → Xbox 与 DualSense 各动作与停震 → NS Pro 完整握手/短脉冲/迟到 NACK/补发 → 魔派赤兔 LT 长按 60/300 s → 菜单 10 ms–5 s 波动咬钩 → 真实游戏图标校准与三阶段 → 导出中文诊断报告反馈。

## 21. 主要修改文件

`gamepad/feedback_events.py`、`feedback_capture.py`、`feedback_service.py`、`feedback_driver_state.py`、`feedback_mixer.py`、`feedback_device.py`、`hid_native.py`、`feedback_render.py`、`feedback_tuning.py`、`feedback_diag.py`、`betop_kunpeng50.py`、`feedback_manual.py`、`fishing_vision.py`、`ui/feedback.js`、`scripts/verify_windows_bundle.py`（上轮）以及 `tests/test_v207_final_stability.py`（新增）和若干既有测试的证据补充/断言更新。原有未提交修改全部保留，未提交或推送。
