# PetitPad v2.0.10 三模连接、设备管理、后台进程管理与长期稳定性专项修复报告

- **目标版本**：`2.0.10`（升级自 `2.0.9`，备份位于 `build/backups/v209-backup/`）
- **仓库路径**：`D:\Agent_Project\miHOYO\PetitPad`
- **输出目录**：`dist/v210-trimode-process-stability/`（独立输出，未覆盖 `v207` / `v208` / `v209` 历史构建产物）
- **验证边界说明**：本机自动化验证涵盖完整 Python 回归测试（956 项）、前端 JS/CJS 校验、24 小时加速虚拟时间模拟、180 秒真实墙钟时间持续运行测试及真实隔离 `--no-ui` 子进程生命周期测试；**不含**真实 Windows 10 + 北通鲲鹏 20 实体手柄 + 2.4G 接收器 / 蓝牙 + 《星布谷地》实机对局验证（详见第 17、18 节）。

---

## 1. 本次发现的全部问题

### 1.1 提示词指定的 8 项审查问题（全部代码复核并复现）
1. **问题 1（旧快照未按 `stale_grace` 失效）**：`ResilientXInputReader` 定义了 `stale_grace=0.035`（35ms），但 `read_nonblocking()` 仅检查 `stall_timeout=0.20`，导致底层阻塞 50ms / 150ms 期间仍继续输出旧摇杆偏转与按键状态。
2. **问题 2（`warming` 预热回退同步阻塞）**：流式读取线程刚启动或代次重建、首帧尚未返回时，`XInputBackend.state()` 回退到 `BoundedIO.read_fresh()`，单次可阻塞约 280–300ms 并对同一槽位产生多次并发底层 `XInputGetState` 请求。
3. **问题 3（三模识别不一致与共存退化）**：
   - 蓝牙路径设备共享 USB 候选 PID（如 `0x20BC:0x5190`）时，原规则优先命中 USB 候选 PID，且 `diagnostics_export.py` 二次调用 `infer_kunpeng20_connection` 时传入空路径 `""`，导致诊断误报 USB；
   - USB 线与 2.4G 接收器同时插在电脑上、仅 1 个活跃 XInput 槽位时，`_session_pairs()` 因候选数 > 1 直接放弃配对，退化为通用 Xbox 手柄。
4. **问题 4（三模切换残留与多接口识别）**：切换连接方式后未按统一 `physical_device_id` 跟随设备，双 XInput 槽位首次扫描未做 `ig_XX` 精确匹配导致双同型号手柄丢失序列号；待机 2.4G 接收器在存在其他品牌在线手柄时漏报待机状态。
5. **问题 5（震动锁阻塞停震指令）**：`XInputBackend.set_motors()`、`stop_rumble()`、`rumble()` 持有 `_rumble_lock` 执行可能阻塞的 `XInputSetState`，当非零震动被阻塞 150ms+ 时，强制停震指令被迫等待锁释放。
6. **问题 6（`--no-ui` 模式 `port=0` 无法被实例恢复识别）**：`_running_record()` 与 `_recover_instance()` 硬性要求 `0 < port <= 65535`，导致 `--no-ui` 写入的 `port: 0` 实例无法被识别或通知退出。
7. **问题 7（关闭工作台后后台异常被静音复用）**：关闭工作台后后台继续运行，再次启动若 `/api/health` 返回 200 但底层读取已 `recovery_exhausted` 或 pacer 线程已死，旧逻辑仍会复用坏实例；缺少用户可见的「重启映射服务」与明确后台运行提示。
8. **问题 8（永久阻塞耗尽废弃线程上限后缺少可观测状态与重建入口）**：底层原生驱动永久不返回、废弃线程达到安全上限后，缺少显式 `recovery_exhausted` 健康上报与不丢配置的在线服务重建路径。

### 1.2 本次开发与两轮复审中新发现的 4 项生产缺陷（已同步修复）
9. **新发现 A（100 轮服务重建暴露 500 线程泄漏）**：`GamepadManager.close()` 未关闭 `XInputBackend._polls` 与 `WinMMBackend._poll/_scan` 内部的 `BoundedIO` 工作线程，100 轮服务重建会残留 500 条空转线程。
10. **新发现 B（`XInputBackend <-> IsolatedRumbleWriter` 循环引用导致句柄增长）**：100 轮重建触发 +174 个 Windows 内核句柄延迟回收；在 `XInputBackend.close()` 中打破循环引用后句柄回归有界。
11. **新发现 C（`read_nonblocking` 无锁读取竞态）**：第二轮复审发现 `read_nonblocking()` 在不持短锁情况下分别读取 `_inflight_since`、`_snapshot`、`_generation`，与 `recover()` 并发时可能读到跨代次撕裂状态；已改为微秒级短锁原子快照读取。
12. **新发现 D（阻塞非零震动迟到返回可能覆盖停震）**：第二轮复审发现驱动若对并行 `XInputSetState` 乱序执行，在停震后才返回的旧非零写入可能令马达重新转动；已补充迟到返回后的单次归零兜底。

---

## 2. 每个问题的实际根因

| 问题 | 实际根因 |
|---|---|
| 1. 旧快照超时继续生效 | `ResilientXInputReader.read_nonblocking()` 未比较 `sample_age > self.stale_grace` 与 `inflight_age > self.stale_grace`；`Daemon.step()` 对过期快照未立即归零视角与释放按键。 |
| 2. warming 同步等待 ~300ms | `XInputBackend.state()` 将 `status == "warming"` 落入同步 `BoundedIO.read_fresh()` 分支（0.20s + 0.08s 两段超时）。 |
| 3. 蓝牙误报 USB / 双接口退化 | 候选 PID 优先级高于系统蓝牙路径证据；`diagnostics_export.py` 忽略设备已解析的统一连接字段并用空路径重推；`_session_pairs()` 未处理 1 槽位对应同型号多接口场景。 |
| 4. 三模切换与双槽位识别 | `Device` 缺少统一 `connection_mode` / `physical_device_id`；`_session_pairs()` 未在多空闲槽位先做 `ig_XX` 匹配；`detect_idle_receivers()` 在任意 XInput 在线时直接返回空。 |
| 5. 停震被非零震动锁死 | `XInputBackend.set_motors` / `stop_rumble` / `rumble` 持 `_rumble_lock` 直接调用 `XInputSetState`。 |
| 6. `--no-ui` `port=0` 失效 | 实例记录仅以 `port > 0` 为合法条件，且缺少不依赖 HTTP/托盘的进程间退出信号机制。 |
| 7. 后台故障被静音复用 | `/api/health` 仅检查 `mapping`/`scan_stalled`/`io_stalled`，未包含 `recovery_exhausted`、`pacer_alive` 等关键健康项，也无 `/api/service/restart`。 |
| 8. 恢复上限耗尽无出口 | `BoundedIO` 与 `ResilientXInputReader` 达到废弃线程上限后未向上暴露 `recovery_exhausted` 供 UI 告警与重建。 |
| 9–10. 重建线程/句柄泄漏 | `BoundedIO` 缺少 `close()` 释放空闲 `_Lane` 线程；`XInputBackend` 与 `IsolatedRumbleWriter` 存在双向强引用循环。 |

---

## 3. 已确认问题 vs 推测风险区分

- **已通过源码与自动化测试 100% 确认并修复**：问题 1–8 及新发现 A–D（全部有独立单元测试或压力测试复现并验证通过）。
- **依赖真实硬件/系统环境、尚属推测或待实机验证的风险**：
  1. Windows 10 实际蓝牙协议栈下，北通鲲鹏 20 蓝牙模式是否以原生 XInput、HID Classic 或 BLE GATT 枚举，以及具体 VID/PID 与系统实例 ID 格式；
  2. 2.4G 接收器在真实无线干扰/电量临界时，驱动层 `XInputGetState` 是否存在内核级永久挂起（无法由用户态取消）；
  3. 《星布谷地》在 Win10 真实对局中（含钓鱼高频震动 + 视角旋转 + 三模热插拔）的体感延迟与手感一致性。

---

## 4. 修改的文件及核心函数

| 文件 | 核心修改内容与函数 |
|---|---|
| `gamepad/__init__.py` | 版本号升级至 `2.0.10` |
| `gamepad/bounded_io.py` | `BoundedIO.close()`、`BoundedIO.try_recover()`、`BoundedIO.recovery_exhausted`；`ResilientXInputReader.read_nonblocking()`（强制 35ms `stale_grace` + 短锁原子读取）、`_poll_loop()`（代次锁内发布 + `dwPacketNumber` 持杆区分）、`recover()`（warming 防风暴 + `recovery_exhausted`） |
| `gamepad/model.py` | `CONNECTION_MODE_LABELS`、`connection_mode_label()`；`Device` 新增统一三模与健康字段（`connection_mode`、`connection_confidence`、`physical_device_id`、`instance_id`、`container_id`、`session_generation`、`input_backend`、`output_backend`、`fault_reason`、`last_valid_sample_at`、`last_successful_read_at`、`last_input_change_at`、`last_output_result`） |
| `gamepad/betop_kunpeng20.py` | `infer_kunpeng20_connection(..., instance_id="")`：显式蓝牙路径/枚举证据优先于候选 PID 表；无法确认时返回 `("unconfirmed", "low")` |
| `gamepad/devices.py` | `list_hid_pads()` 增加 `SetupDiGetDeviceInstanceIdW`；新增 `resolve_device_connection()`、`compute_physical_device_id()`、`detect_idle_receivers()`；修复 `_session_pairs()`（多槽 `ig_XX` + 共存保留型号）；`XInputBackend.state()`（`warming_slots` / `stale_slots` 非阻塞返回）；`IsolatedRumbleWriter.write()` + `XInputBackend.set_motors()` / `stop_rumble()` / `rumble()`（锁外执行 + 停震抢占 + 迟到归零兜底）；`XInputBackend.close()` / `WinMMBackend.close()` / `GamepadManager.close()`（消除线程与循环引用句柄泄漏） |
| `gamepad/feedback_device.py` | `_describe_reader_capabilities_raw()` 优先采用统一 `reader.connection_mode` |
| `gamepad/diagnostics_export.py` | `_device_confidence()` 优先读取设备统一三模字段；`DiagnosticRingBuffer` 新增 `device_switches` / `lifecycle_events` / `service_restarts`；`build_diagnostic_text()` 输出 PID、运行时长、线程/句柄数、连接状态、待机接收器、过期丢弃、震动抢占/丢弃统计 |
| `gamepad/instance_lock.py` | 新增 `get_process_create_time()`、`is_process_alive()`（抗 PID 复用）、`is_instance_record_alive()`、`get_process_handle_count()`、`InstanceShutdownSignal`、`signal_instance_shutdown()`；增强 `write_instance_info()`（记录 `mode` / `process_create_time` / `shutdown_event`）与 `clear_instance_info()`（校验 `started_at` 防误删新实例记录） |
| `gamepad/tray.py` | 右键菜单新增「暂停/恢复映射」「重新扫描设备」「重启映射服务」「完全退出 PetitPad」，保持 `IDM_OPEN=1` / `IDM_EXIT=2` 兼容 |
| `gamepad/daemon.py` | `CONNECTION_STATUS_LABELS`（13 种细粒度连接状态）；`Daemon._compute_connection_status()`；`Daemon.restart_mapping_service()`（保留配置真重建）；`Daemon._apply_scanned_devices_locked()`（三模热切换识别、`physical_device_id` 跟随、按键安全释放与首按即生效）；`Daemon.step()`（非阻塞 `warming` 初始化态、`stale` 立即停转与松键） |
| `gamepad/ui.py` | `/api/health` 扩展 `recovery_exhausted`、`pacer_alive`、`monitor_alive`、`feedback_alive`、`connection_status`、`uptime_sec`、`threads`、`handles`、`other_instances`；新增 `POST /api/service/restart` |
| `gamepad/__main__.py` | `_running_record()` / `_mapping_status()` / `_recover_instance()` / `_reuse_or_recover()` 支持 `--no-ui`（`port=0`）命名事件恢复、`recovery_exhausted` / `pacer_stopped` 探测告警、PID 复用过滤；主流程挂接 `InstanceShutdownSignal` 监听与完整托盘回调 |
| `ui/index.html` & `ui/workbench.js` | 诊断页统一展示 `connection_label` 与 13 态 `connection_status_label`、待机接收器提示、后台运行说明、一键「重启映射服务」与「完全退出」按钮、`recovery_exhausted` 顶部告警 |
| `tests/test_v210_trimode_process.py` | 新增 24 项 v2.0.10 专项回归与稳定性测试 |

---

## 5. 三模设备识别流程

1. **枚举与元数据采集**：`list_hid_pads()` 通过 SetupAPI 采集 `VID/PID`、`Product`、`Serial`、HID 设备路径与 `SetupDiGetDeviceInstanceIdW`（`instance_id`）。
2. **复合接口去重与槽位配对**：`_dedup_xinput_hid_candidates()` 合并同设备 `&mi_XX` / `&colXX` / `&ig_XX` 子接口；`_session_pairs()` 先按已有会话（serial/path）配对，再对空闲槽位做无歧义 `ig_XX` 匹配，最后在 1 槽位多同型号接口共存时保留型号身份并标记 `_ambiguous_transport=True`。
3. **统一连接方式裁决（`resolve_device_connection`）**：
   - 优先级 1：系统蓝牙路径 / 实例 ID（`bthle`/`00001812` → `bluetooth_ble`，`bth`/`00001124`/`bthenum`/`hid-bt` → `bluetooth_classic`，`high`）；
   - 优先级 2：若存在共存歧义，返回 `("unconfirmed", "low")`，绝不虚构；
   - 优先级 3：北通鲲鹏 20 专项规则与通用 2.4G/USB 路径规则；
   - 优先级 4：无可靠证据统一返回 `("unconfirmed", "low")`（界面显示「连接方式待确认」）。
4. **单源传播**：结果写入 `Device.connection_mode` / `connection_confidence` / `physical_device_id`，主界面、设备列表、`XInputFeedbackAdapter`、`describe_device_capabilities()`、诊断报告全部消费同一来源。
5. **待机接收器识别**：`detect_idle_receivers()` 仅在对应鲲鹏 20 未活跃时报告插入的 2.4G 接收器为「接收器已插入，等待手柄」，不误报手柄就绪，也不抢占其他品牌在线手柄。

---

## 6. 三模热切换流程

```text
扫描发现新设备列表
  → 对比 prev_device 与当前设备（device_id / physical_device_id / connection_mode / vid:pid / path / serial）
  → 若发生连接模式切换或设备更换：
       1. 立即释放旧键鼠输出（SendInput 松键）并停转 500Hz 视角 pacer
       2. 停止旧设备震动（锁外停震，旧适配会话置 disconnected）
       3. 同一物理手柄（physical_device_id 一致）：保留用户配置/改键/校准/震动预设；
          使用 _invalidate_held_keys_locked() 拦截跨切换仍物理按住的旧键，松开或未按住时首次按键立即可用
       4. 不同物理手柄：清空旧键抑制集合，绝不串用旧设备策略
       5. 绑定新会话、重建 XInput 流式读取槽位、记录 device_switches 环形日志
```

---

## 7. 读取线程自动恢复流程

```text
正常运行 (ok, 250Hz 后台采样更新不可变 XInputSnapshot)
  → 底层调用延迟 > 35ms (stale_grace) 且 < 200ms：
       状态 = stale → read_nonblocking 返回 (None, "stale") → 立即归零视角并释放键鼠（绝不续用旧偏转）
  → 底层调用挂起 >= 200ms (stall_timeout)：
       状态 = stalled → 标记 driver_stalled，确认故障并异步落盘诊断
  → 受控代次隔离恢复 (recover, 0.5s→1s→2s→4s→8s 指数退避)：
       1. 旧线程标记停止并移入 _abandoned_threads（上限 8，禁止无限创建）
       2. 递增 generation，创建新读取线程（初始为非阻塞 warming 态，不回退同步等待）
       3. 旧线程若迟到返回，在 _lock 内检测到 generation 不匹配直接丢弃 (discarded_late_replies++)
       4. 新线程收到有效样本后恢复 ok，退避重置
  → 若驱动永久挂起导致废弃线程触及上限：
       标记 recovery_exhausted = True → 状态变为「后台服务异常」→ /api/health 暴露异常
       → 用户可通过 UI / 托盘「重启映射服务」重建管理器并恢复，无需手动查杀进程
```

---

## 8. 进程启动及退出生命周期

- **启动**：参数校验 → 若非 `--no-ui` 且首选端口已有健康同版本实例则直接打开工作台 → 原子获取 `Local\PetitPad.MappingDaemon.v1` 互斥锁 → 若已被占用则按健康状态决定复用、提示切换版本、提示重启异常后台或退出 `--no-ui` 实例 → 创建命名关闭事件 `InstanceShutdownSignal` → 启动本地工作台 HTTP 服务（`--no-ui` 时 `port=0`）→ 原子写入 `instance.json`（含 `pid`、`port`、`mode`、`process_create_time`、`shutdown_event`、`started_at`）→ 启动系统托盘与 `Daemon.run()`。
- **退出**：收到托盘退出 / `/api/shutdown` / `InstanceShutdownSignal` / Ctrl+C → 置 `stop_event` → 停 500Hz pacer → 停流式 XInput 读取 → 停后台监控与菜单线程（有界 join）→ 有界重试释放所有已按键鼠（`release_all_bounded(3)`）→ 停震并关闭反馈服务与 `GamepadManager`（释放所有 `BoundedIO` 线程与 HID 句柄）→ 关闭 HTTP 与托盘 → 校验 `pid + started_at` 后清理自身 `instance.json` → 释放映射互斥锁。打包态保留有界退出看门狗作为驱动永久挂起时的最后兜底。

---

## 9. 重复实例保护机制

- **内核互斥锁原子裁决**：同一 Windows 用户会话下所有模式（正式版、Lite 版、不同目录、不同端口、`--no-ui`）共用 `Local\PetitPad.MappingDaemon.v1`，获取失败绝不继续启动映射。
- **PyInstaller 单文件父子进程识别**：`classify_petitpad_instances()` 沿同路径祖先/后代链归并引导父进程与实际应用子进程，避免将单文件自身误报为重复实例；第二份独立 EXE（含不同目录或 Lite）精确计为 1 个其他实例。
- **抗 PID 复用与防误删**：`instance.json` 记录 `GetProcessTimes` 创建时间戳，PID 被无关进程复用时 `is_instance_record_alive()` 判定失效；退出清理比对 `started_at`，旧实例绝不删除新实例记录。
- **无批量强杀**：全程不使用 `taskkill /IM` 或按进程名结束其他进程。

---

## 10. 旧输入失效策略

- **区分「正常静止/持杆」与「底层停滞」**：只要 `XInputGetState` 持续返回 `rc == 0`，即使 `dwPacketNumber` 长时间不变也会每 ~4ms 刷新 `snapshot.timestamp`，正常静止或持续推杆永不误判为过期或断连。
- **严格执行 `stale_grace = 35ms`**：当底层调用阻塞或样本年龄超过 35ms 时，立即返回 `stale`，主循环当帧归零视角速度、停止触发新按键/组合键/震动并释放已按键鼠，彻底消除 50ms/150ms 卡顿时「松手后镜头/人物继续动」的问题。

---

## 11. 震动写入隔离方案

- `IsolatedRumbleWriter` 为 4 个 XInput 槽位维护独立状态 `_RumbleSlotState` 与槽位代次 `generation`。
- **绝不持锁调用 `XInputSetState`**：加短锁检查去重/合并（30ms 内 <2% 波动合并）与代次递增后立刻释放锁再执行原生调用。
- **停震免锁抢占**：`stop_rumble()` 立即递增代次并将 `(0, 0)` 直发驱动，即使前一次非零震动正被阻塞 300ms 也能在 `< 50ms` 内完成停震。
- **迟到返回防护**：被阻塞的旧非零写入迟到返回时，若检测到代次已被停震抢占，丢弃状态更新并补发一次单次 `(0, 0)` 归零兜底。

---

## 12. 修复前后性能与行为对比

| 检验维度 | v2.0.9 修复前 | v2.0.10 修复后（实测模拟数据） |
|---|---|---|
| 底层阻塞 50ms / 150ms 读取行为 | 继续返回旧摇杆偏转，约 220ms 才判故障 | 50ms / 150ms 均立即返回 `stale`（`returned_stale_sample=false`），视角与按键即时停止 |
| `warming` 首帧阻塞读取耗时 | 回退同步等待 ~297ms（底层重复调用 3 次） | 非阻塞 `< 25ms` 返回 `None`（实测 `< 1ms`），底层不重复提交并发调用 |
| 非零震动阻塞时强制停震耗时 | 等待 `_rumble_lock` ≥ 150ms | 免锁抢占 `< 50ms` 完成停震，且迟到非零不覆盖停震状态 |
| 蓝牙路径 + USB 候选 PID 识别 | 误报 `usb` | 全链路统一为 `bluetooth_ble`（`high`） |
| USB + 2.4G 共存（1 槽位） | 退化为通用 Xbox 手柄 | 保留北通鲲鹏 20 型号，不退化且不虚构连接方式 |
| `--no-ui`（`port=0`）实例退出通知 | 被 `_running_record()` 忽略 | 通过命名事件 `InstanceShutdownSignal` 正常退出（`exit_code=0`，`instance.json` 已清理） |
| 100 轮映射服务重建线程/句柄增量 | +500 线程 / +174 句柄（重建测试初版暴露） | **+0 线程 / 句柄回归有界**（通过 `BoundedIO.close()` 与打破循环引用根治） |

---

## 13. 资源占用变化（实测模拟）

| 测试项 | 初期（线程 / 句柄） | 中期（线程 / 句柄） | 末期（线程 / 句柄） | 卡键 / 泄漏 |
|---|---|---|---|---|
| 24 小时加速虚拟时间模拟（43,200 ticks，360 次三模切换，360 次断连恢复） | 1 / 212 | 2 / 304 | 1 / 302 | 0 卡键 / 无持续增长 |
| 180 秒真实墙钟持续运行（20,562 次读取，822 次震动，11 次延迟注入） | 3 / 324 | 3 / 327 | 1 / 314（退出后） | 0 废弃线程 / 无句柄增长 |
| 1000 轮断连-恢复循环（单元测试） | 基线 | — | 线程增量 ≤ 2 / 句柄增量有界 | 0 卡键 |
| 100 轮 `restart_mapping_service()` 重建（单元测试） | 基线 | — | 线程增量 ≤ 2 / 句柄增量有界 | 配置 100% 保留 |

---

## 14. 自动化测试数量及结果

- **Python 全量单元测试**（隔离临时 `LOCALAPPDATA`，`.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests`）：
  - **总计 965 项**（既有 932 项 + 新增 `tests/test_v210_trimode_process.py` 24 项 + 专项复审修复回归 `tests/test_v211_audit_fixes.py` 9 项），耗时 `269.2s`，**965 / 965 全部通过（`OK`）**。
- **前端 JavaScript 语法与功能测试**：
  - `node --check ui/workbench.js` / `ui/workbench-api.js` / `ui/feedback.js`：**3 / 3 通过**；
  - `tests/control_status.cjs`、`tests/v207_rumble.cjs`（7/7）、`tests/v207_xinput_profile.cjs`、`tests/winmm_axes.cjs`、`tests/workbench_recovery.cjs`：**5 / 5 通过**。

---

## 15. 长时间运行测试记录（严格区分测试类型）

1. **延迟边界扫描（模拟驱动）**：
   - `5ms / 10ms / 20ms` → `ok`；
   - `35ms(+6ms) / 50ms / 100ms / 150ms` → `stale`（零旧样本透传）；
   - `200ms / 300ms` → `stalled`。
2. **24 小时加速虚拟时间测试（模拟设备，墙钟 46.38s）**：
   - 推进 24.0 虚拟小时、43,200 轮全状态机事件（摇杆移动、画圆视角、组合键、扳机、360 次三模热切换、360 次断连恢复），`stuck_keys = 0`，线程数 `1 → 2 → 1`，句柄数 `304 → 302`。
3. **真实墙钟时间持续运行测试（模拟驱动，实测墙钟 180.0 秒 / 3 分钟）**：
   - 真实 250Hz `ResilientXInputReader` + 真实 500Hz `InputSink` 视角 pacer + 真实 `IsolatedRumbleWriter` 并发运行：完成 20,562 次主循环读取、822 次震动写入、11 次 45ms 延迟注入；`XInputGetState` P50 `0.004ms` / P99 `0.058ms`，`XInputSetState` P50 `0.002ms` / P99 `0.006ms`，500Hz 视角输出间隔 P50 `3.779ms` / P95 `7.836ms`，线程与句柄零泄漏。
   - **诚实说明**：受单次自动化会话时间约束，本次未运行 60 分钟真实墙钟挂机；已完成 180 秒真实墙钟 + 24 小时加速虚拟时间 + 1000 轮断连恢复 + 100 轮服务重建。
4. **真实隔离进程测试（`--no-ui`，PID 10812）**：
   - 启动隔离 `--no-ui` 子进程 → 确认 `instance.json` 记录 `mode="no-ui", port=0` 且 `alive_before=true` → 通过 `signal_instance_shutdown()` 通知退出 → `exit_code=0`、`instance.json` 自动清理、`alive_after=false`。

---

## 16. 正式版和 Lite 版验证结果

- **正式版 `PetitPad_V2.0.10.exe`**：
  - `scripts/verify_windows_bundle.py full --check-source` 通过：`Matched 47 gamepad modules and 21 resources (including DLL)`，`menu_nav_available=true`；
  - PE `FileVersion` / `ProductVersion` 均为 `2.0.10`，保留 `--uac-admin` 提权清单与非注入架构。
- **Lite 版 `PetitPad-Lite.exe`**：
  - `scripts/verify_windows_bundle.py lite` 通过：`menu_nav_available=false`（不含截屏识别模块，保留完整三模、进程管理、震动与映射修复）；
  - PE `FileVersion` / `ProductVersion` 均为 `2.0.10`。

---

## 17. 未解决问题及技术限制

1. **Windows 原生阻塞调用无法强制取消**：若第三方手柄驱动在内核态永久卡死 `XInputGetState` / `XInputSetState`，用户态线程无法安全强杀（只能通过代次隔离废弃该线程并限制上限）；当前通过 `recovery_exhausted` 显式上报 + 「重启映射服务」/ 完全重启应对，尚未引入独立输入子进程架构（以避免新增跨进程延迟与孤儿进程风险）。
2. **本机无实机环境，以下项目待真实设备验收**：
   - Windows 10 实机 + 北通鲲鹏 20 实体手柄的 USB / 2.4G / 蓝牙真实枚举 VID/PID、HID 路径与 `instance_id` 核对；
   - 《星布谷地》实机 60 分钟以上连续游玩（含 2.4G 无线长时间稳定、钓鱼边震动边转视角、三模拔插热切换、睡眠唤醒恢复）。
3. **蓝牙模式震动能力边界**：对于不走标准 XInput 的未知蓝牙私有协议，本版按安全原则不发送未验证 HID 震动报文。

---

## 18. 真实手柄验收步骤（Windows 10 + 北通鲲鹏 20 + 《星布谷地》）

1. **三模识别一致性检查**：分别以 USB 有线、2.4G 接收器、蓝牙连接鲲鹏 20，核对工作台顶部、设备列表、诊断页「连接与读取状态」与导出诊断文本四处显示一致；仅插 2.4G 接收器且手柄关机时，确认设备列表显示「2.4G 无线接收器已插入，等待手柄」且不误报就绪。
2. **视角手感与无线波动回归**：在 2.4G 无线下对比 v2.0.7 与 v2.0.10 在《星布谷地》内轻推/中推/满推、水平/斜向/画圆/快反、以及钓鱼开启震动时的视角平滑度；拔掉接收器或关闭手柄时确认镜头在 ~50ms 内即刻停止，无失控续转。
3. **三模热切换实测**：游戏中直接拔 USB 切 2.4G、插 USB 切有线、切换蓝牙再切回 2.4G，确认无需重启 PetitPad、不卡键、不丢自定义键位、切后第一下按键有效、旧连接不残留震动。
4. **进程与重启服务验收**：
   - 连续快速双击 `PetitPad_V2.0.10.exe` 多次，确认任务管理器中只存在 1 组引导+应用进程且不重复发键；
   - 关闭浏览器工作台后确认托盘仍在运行，右键测试「暂停/恢复映射」「重新扫描设备」「重启映射服务」与「完全退出 PetitPad」，确认完全退出后无残留进程与按键卡死。
5. **长时挂机验收**：2.4G 模式下在《星布谷地》持续游玩 60 分钟以上，导出诊断日志确认无持续增长的线程/句柄与异常断连。

---

## 19. 最终交付 EXE 信息

| 版本 | 绝对路径 | 文件大小 | SHA-256 |
|---|---|---|---|
| **正式版** | `D:\Agent_Project\miHOYO\PetitPad\dist\v210-trimode-process-stability\PetitPad_V2.0.10.exe` | `27,882,372` 字节 (`26.59 MB`) | `0a0c8ff227785748020b913406b36ad9cdf57024e703521512d77d062b3ff5dd` |
| **Lite 版** | `D:\Agent_Project\miHOYO\PetitPad\dist\v210-trimode-process-stability\PetitPad-Lite.exe` | `27,861,312` 字节 (`26.57 MB`) | `128716f3884688e271f08886d3a6ec434ea7034bb6e6eda8c1425378880c8d47` |

---

## 附录：2.0.10 专项复审 9 项缺陷追加修复记录

1. **禁止重启后双视角线程并存**：`sink.py` 为每代视角线程分配独立 `stop_ev`/`wake_ev` 与 `_pacer_gen`，`_move` 前严格核验代次，旧线程解除阻塞后立即退出不再发包。
2. **修复单次无线读取失败触发镜头骤停**：`bounded_io.py` 前 2 次瞬时读取失败以 4ms 快速复核（连续 >=3 次再退避 25ms），`devices.py` / `daemon.py` 按 `(generation, seq)` 对失败快照去重，避免 120Hz 主循环把同一失败结果重复计为连续漏读。
3. **消除重启映射服务假成功**：`daemon.py` `restart_mapping_service()` 依据运行目标与历史 pacer 状态恢复 500Hz 视角线程并校验 `pacer_active`，未存活时如实返回 `ok=False`。
4. **限制跨重建阻塞线程累积**：`bounded_io.py` 建立进程级阻塞线程登记与上限（`GLOBAL_MAX_STUCK_THREADS=12`），`XInputBackend.recovery_exhausted()` 与 `restart_mapping_service()` 统一感知并在超限时提示完全退出重开。
5. **重连槽位互换优先跟随唯一物理身份**：`daemon.py` `_apply_scanned_devices_locked()` 优先按唯一 `physical_device_id` / `serial` 跟随原设备并保留手动选择标记，无唯一身份时再回退槽位匹配。
6. **场景点击重试强制重校坐标**：`sink.py` `_context_click_still_valid(consume=False)` 在 `_mouse_button` 真正成功前不消费目标，失败重试必重新校验目标窗口与光标坐标，偏移时直接取消点击。
7. **视角鼠标 SendInput 拒绝如实上报主状态**：`sink.py` / `daemon.py` / `diagnostics_export.py` 独立追踪 `key_channel` 与 `look_channel`（成功/拒绝/错误码/连续失败与持续时长），被拒绝帧不计入正常投递间隔且递增中断计数，同步反映到 `send_ok`、`last_error` 与 `uipi_blocked`。
8. **消除 stale/warming 期间松键重试空窗**：`daemon.py` 在 `stale`、`warming` 及 `_inactive` 期间逐帧重试所有挂起的左/右/中鼠标键与键盘修饰键释放，直至确认送达。
9. **修复首次在途震动期间默认 `stop_rumble` 跳过归零**：`devices.py` `set_motors` 锁内提前登记 `_rumble_inflight`，`stop_rumble(force=False)` 检查在途写入与 `IsolatedRumbleWriter.is_slot_active()`，确保立即发送 `(0, 0)` 且迟到非零写入返回后补发归零兜底。

---

## 20. 用户如何导出故障诊断信息

1. **一键界面导出（推荐）**：打开 PetitPad 工作台 → 切换到右侧 **「设备 / 诊断」** 页签 → 点击 **「一键导出诊断日志」** 按钮（调用 `GET /api/diagnostics/export`），浏览器将直接下载脱敏文本文件 `petitpad-diagnostics.txt`。
2. **故障自动异步落盘路径**：发生断连、驱动超时或自动恢复时，环形缓冲区会以防刷盘节流方式异步追加到：
   `%LOCALAPPDATA%\PetitPad\diagnostics-events.log`（受 256 KB 轮换上限保护）。
3. **启动与运行异常日志**：`%LOCALAPPDATA%\PetitPad\error.log`。
4. **隐私说明**：上述日志与导出报告均经过脱敏处理，不含设备序列号、本地用户目录路径、账号信息、真实物理键盘输入或游戏聊天内容。
