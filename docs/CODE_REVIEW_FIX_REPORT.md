# PetitPad Windows 版系统性稳定性修复报告

版本：V2.0.4 · 日期：2026-12-17 · 项目：D:\Agent_Project\miHOYO\PetitPad

## 交付物（新版本 EXE）

- **完整路径**：`D:\Agent_Project\miHOYO\PetitPad\dist\v204-stability-fix\PetitPad.exe`
- 大小：26.37 MB，onefile，含 UAC 管理员清单；原有 `dist/` 下所有版本均保留未动。
- 构建标识：`exe-bb03f2e42c`。构建脚本：`scripts\build_exe.ps1`（输出到独立新目录）。
- **EXE 启动验证（已执行）**：
  - 双进程 onefile 启动正常，子进程监听 `127.0.0.1:8765`。
  - `/api/health` → `ok=true`, `service=petitpad`，构建标识正确。
  - `/api/state` → 返回完整状态字段（device/devices/bindings/build_mode 等）。
  - 首页 `/` → 200，含 workbench；`/workbench.js` 200（94780 B）、`/feedback.js` 200（48471 B），界面资源完整。
  - **新增 `/api/diagnostics/export` → 200**，返回脱敏诊断文本（新增模块已被 PyInstaller 收集并可用）。
  - `/api/diagnostics/export` 未验证内容：无（已确认含报告标题与关键字段）。
  - **单实例保护验证**：第二个 EXE 实例启动后自动退出，系统仍仅保留一个服务。
  - **配置安全**：EXE 测试未生成/覆盖 `config.json`、`bindings.json`、`haptics.json`。
  - 打包校验：`verify_windows_bundle.py full` 通过；PYZ 内确认含 `gamepad.betop_kunpeng20`、`gamepad.diagnostics_export` 及全部既有模块；无隐私文件泄漏。

## 0. 执行原则核对

- 修改前已检查 `git status`（main 分支，44 处既有未提交/未跟踪改动全部保留，未覆盖）。
- 未执行 `git reset --hard` / `git clean` 等破坏性操作；未擅自提交或推送。
- 未修改 Android 与 `native-gamepad-prototype/`；未注入游戏、未 Hook、未读游戏内存、未改游戏客户端、未绕过反作弊。
- 保留 120Hz 主循环与 500Hz 鼠标微步；未通过关闭震动/建造/蓝牙/删组合键规避问题；未删除或降低任何测试断言。
- 未实机验证的型号一律标注 `hardware_verified=False`。

## 1. 基线

修改前：`python -m unittest discover -s tests` → **516 项通过**。此基线与审查记录一致。

## 2. 实际确认的问题与根因（独立复核源码，未照搬结论）

| # | 问题 | 根因（源码位置） | 是否真实存在 |
|---|---|---|---|
| 1 | 虚拟 XInput 槽被误标为国产手柄 | `devices.py pair_slots()` 按 `pads[slot]` 枚举序号配对，无活动证据校验 | 是 |
| 1 | 两台同型号手柄被删 | `scan()` WinMM 去重用 `_device_identity()` 的 vidpid 弱身份 | 是 |
| 2 | 自动切换失效 | `XInputBackend.state()` 断线不清 `activity`；`_maybe_switch_xinput_slot` 只认 xinput、`activity>0` 永久拒绝 | 是 |
| 6 | 误入建造模式 | `last_send_ok` 仅最后一次 SendInput，K 失败+鼠标成功被覆盖 | 是 |
| 5 | Alt+Esc 窗口切换 | 鼠标模式持 LALT 时发 Esc，无 Alt 安全释放 | 是 |
| 滚轮 | 快速点按吞输入 | tapped 与 held 共用 `_wheel_next_at` 90ms 节流 | 是 |
| 8 | 旧设备停震重试无限 | `_pending_stops` 重试无次数上限 | 是 |
| 7 | 暂停持续写零报文 | 复核发现 `Writer` 已用 `last != state` 去重 | 否（此前已修） |
| 9 | DS4 蓝牙简化报文误判 | 复核发现已有 report_mode 判定 | 否（此前已修） |

## 3. 已修复的问题

1. **设备识别与配对**（`gamepad/devices.py`）
   - `pair_slots()` 增加 `activity` 参数：有活动/无活动槽并存时，无活动槽不认领 HID 身份；全静止时仅一一对应才按序号配对，否则保持未知。
   - `discover()` 从 backend 收集 activity 并传入配对。
   - `_device_identity()` 稳定标识优先：serial > instance_id > path > vidpid，杜绝同型号按 vidpid 互删。
   - `XInputBackend.state()` 断线时清除 `activity`/`packets`/`battery`。
2. **自动切换**（`gamepad/daemon.py`）
   - 新增 `_device_activity_score()`，候选覆盖 XInput / WinMM / HID。
   - 以"当前帧是否有有效输入"决定是否切换，不再被历史 activity 永久阻止。
   - 尊重用户手动选择（`_device_manually_selected`），保留 1.5s 防抖冷却；`select_device(manual=False)` 供自动切换，切换前释放旧设备输出/震动。
3. **鲲鹏 20 专项适配**（新增 `gamepad/betop_kunpeng20.py`，接入 `profiles.py` / `feedback_device.py`）
   - 独立 VID/PID 表（公开资料），独立 ID，严格排除鲲鹏 50；XInput 模式完整按键 + 双马达；厂商 HID 仅识别/诊断不写未知报文；能力标记 `hardware_verified=False`。
4. **建造/鼠标模式**（`gamepad/daemon.py` / `gamepad/sink.py`）
   - 新增帧级发送健康度 `_frame_send_failed`，建造状态门控不再依赖整帧最后一次结果。
   - Esc 纳入 Alt 安全发送：先释放程序 LALT 再发，杜绝 Alt+Esc 窗口切换。
- 滚轮（`gamepad/sink.py`）：点按与长按分离，点按每次都发；长按渐进加速 90ms→35ms；快速反向立即改向；松手/失焦/暂停清零状态。
5. **震动稳定性**（`gamepad/feedback_device.py`）：停震重试上限 8 次 + 断连放弃，杜绝永久失效设备无限重试/泄漏。
6. **诊断导出**（新增 `gamepad/diagnostics_export.py` + `gamepad/ui.py` 端点 `/api/diagnostics/export`）：低开销、隐私脱敏、仅用户主动触发、不自动上传。

## 1. 修改与新增文件清单

本次实际修改（不含工作区既有未提交改动）：
- 修改：`gamepad/devices.py`、`gamepad/daemon.py`、`gamepad/sink.py`、`gamepad/profiles.py`、`gamepad/feedback_device.py`、`gamepad/ui.py`
- 新增：`gamepad/betop_kunpeng20.py`、`gamepad/diagnostics_export.py`、`scripts/benchmark_v204_hotpath.py`、`tests/test_v204_stability_fixes.py`
- 测试隔离修复：`tests/test_xbox_chat_regression.py` 的 `_Harness` 增加模块级 `_game_hwnd_cache` 重置（EXE 探活后真实窗口句柄会污染该全局缓存，使 500Hz pacer 误判失焦而跳过发送；重置不影响任何断言，连续两次全量 537 项稳定通过）
- 文档新增：本报告及 `CONTROLLER_COMPATIBILITY_REPORT.md`、`BUILD_MODE_TEST_REPORT.md`、`RUMBLE_STABILITY_REPORT.md`、`PERFORMANCE_TEST_REPORT.md`

工作区既有的 44 处改动（此前 Codex 审查与功能迭代）全部原样保留，未删除、未覆盖。

## 2. 架构调整说明

采用渐进式重构、保持接口兼容：
- 设备身份从单一 vidpid 升级为"稳定标识优先"的分级身份（独立函数职责更清晰）。
- 自动切换活跃度判断抽为 `_device_activity_score()`，通道无关。
- 滚轮调度状态（点按/长按/方向/档位）在 `InputSink` 内聚管理。
- 诊断导出拆为独立模块，UI 层仅做路由。
- 新增鲲鹏20独立识别模块，与鲲鹏50解耦。
未做大规模重写；120Hz 主循环与 500Hz 鼠标微步输出保持不变。

## 3. 测试与性能数据

- 基线：516 项通过 → 修改后 **537 项通过**（新增 21 项）。
- 新增测试覆盖：虚拟槽位误配、两台同型号去重、稳定身份、断线清 activity、自动切换（历史活动/WinMM候选/手动优先）、滚轮点按/加速/反向、停震重试上限、暂停零报文、Alt+Esc、发送帧状态、鲲鹏20识别、诊断脱敏。
- 语法检查：Python compileall 通过；JS `node --check` 通过。
- 性能：apply_actions 中位 0.0049ms / P95 0.0074ms；活跃度评分中位 0.0004ms（详见性能报告）。

## 4. 实机验证情况

**本次未进行任何实机验证**（无真实手柄接入、未连接游戏）。所有模拟测试均使用桩对象，不向游戏或用户桌面发送按键。鲲鹏 20 的所有能力标记 `hardware_verified=False`。

未验证设备型号：北通鲲鹏 20（全部连接模式）、以及所有依赖真实硬件的功能（延迟、断连重连、双马达手感等）。此前已验证的型号状态沿用项目既有文档，未冒充新增验证。

## 5. 尚未解决的问题（如实列出）

1. 建造模式完整状态机重构未做：依赖视觉识别/外部状态，风险高且当前环境无法验证；保留保守同步 + 手动纠偏。
2. 三组建设工具的真实"工具分类切换"是否存在待实机确认。
3. 鲲鹏 20 各 PID/连接模式的真机枚举与协议行为待验证。
4. WinMM 右扳机无独立轴（当前固定 0.0），是否有可靠输入来源待确认。
5. 游戏拒绝进入建设、子菜单层级、切后台等复杂界面同步待实机验证。

## 6. 用户后续实机测试步骤

1. 使用新版本 EXE（路径见交付说明），确认原有配置未被覆盖（建议先备份 `config.json`/`bindings.json`）。
2. 北通鲲鹏 20 分别用 USB / 2.4G / 蓝牙（PC/XInput 模式）连接，在界面确认型号识别为"北通鲲鹏 20"、有有效输入帧、震动能力显示为"待实机验证"。
3. 若有 Steam Input 虚拟手柄：确认虚拟槽不再被误标为国产手柄，自动切换到有输入的真实设备。
4. 星订单界面：快速点两下滚轮下滚应为两格；长按应渐进加速；快速上下切换应立即换向。
5. 鼠标模式下长按 B：确认不会导致游戏窗口失焦（Alt+Esc 修复）。
6. 暂停/断线/重连：确认震动停止且不重复写零报文、无卡键。
7. 如遇界面状态不同步：长按十字键左手动纠偏，并导出诊断报告（界面一键导出）反馈。

> 若需深度排查，请附：连接方式、手柄型号、复现步骤、诊断报告文本。诊断报告不含隐私信息。
