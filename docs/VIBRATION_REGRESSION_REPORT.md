# 全量回归、兼容性与打包报告（v2.0.6）

## 1. 测试结果对比

| 项目 | 修复前记录 | 修复后 |
|---|---|---|
| Python 单元测试 | 580 tests，1 个既有失败 `test_feedback_device.DeviceTests.test_switch_reconnect_watchdog` | **620 tests OK**（含新增 40 项） |
| 新增强制测试 | 无 | 震动独立性 20/20、赤兔扳机 20/20 |
| 原生 DSP 测试 | 首次重建 DLL 后 17 tests OK | split ABI 重建后全部通过 |
| 前端语法检查 | — | `ui/feedback.js`、`workbench.js`、`workbench-api.js` 均通过 `node --check` |
| 打包验证 | — | `verify_windows_bundle.py full` 通过 |

既有失败用例 `test_switch_reconnect_watchdog` 单独复测为 `OK`；修复后全量测试中未再出现，未将其计入本次回归失败。

## 2. 性能与资源

- 120 Hz 映射热路径模拟：1200 帧（含扳机按住、摇杆移动、周期按键）平均 **0.945 ms/帧**，低于 8.33 ms 帧预算。
- 测试结束后存活线程数：1（无后台线程泄漏）。
- 未改变输入采样频率、摇杆平滑/死区算法或 SendInput 路径；split DSP 混音只多一次 960 点线性组合，无额外分配。

## 3. 其他手柄兼容性

本次改动坚持“设备特性走预设/能力判断，公共路径不改默认值”：

- Xbox One / Series、通用 XInput / 国产 XInput：默认阈值未变；赤兔预设只在名称匹配时首次应用。
- DualSense / Edge：USB HD 音频、蓝牙握把、自适应扳机、触控板路径未改；`output_gain()` 与 shaper 逻辑保持原样。
- DualShock 4：USB/BT 报告生成与长度未改。
- Switch Pro / Switch 2 Pro：0x30 连续流式设备仍保留 0.75 秒超时；仅 0x3F 变化式报告改为按连接状态判断。HD Rumble 编码未改。
- 北通鲲鹏 50 / 20、飞智、盖世小鸡、八位堂、莱仕达 PXN-P50S：预设、曲线、键位、组合键、建造模式均保持；新增预设 ID 不会改变现有预设行为。
- F8 暂停、紧急停止、单实例保护、断线重连释放逻辑保留；宽限期只保护“短暂读取失败”，真实断连/失焦/暂停仍立即释放。

## 4. 修改文件清单（本次任务直接改动）

- `native/dsp.cpp`：split DSP 处理与混音导出，保留旧 ABI。
- `gamepad/feedback_mixer.py`：split buffer 独立 gate、移除 Footstep 对整条 bed 的乘法。
- `gamepad/feedback_config.py`：配置 v3、独立动作/环境开关、旧配置迁移与备份。
- `gamepad/feedback_fallback.py`：移除 ToolSwing 固定周期、步态独立增益。
- `gamepad/feedback_service.py`：向混音器传递 gait。
- `gamepad/engine.py`：连续低值帧确认扳机释放。
- `gamepad/daemon.py`：宽限期不提前释放、赤兔预设应用。
- `gamepad/hid_native.py`：0x3F 变化式报告长按不过期。
- `gamepad/profiles.py`、`gamepad/mobapad_chitu.py`（新增）：名称级赤兔识别，不编造 VID/PID。
- `gamepad/betop_kunpeng50.py`：新增 `mobapad_chitu` 设备预设 ID。
- `gamepad/feedback_diag.py`：左扳机绑定冲突检查。
- `ui/feedback.js`：独立动作开关、环境开关、赤兔预设标签。
- `gamepad/__init__.py`：版本 2.0.6。
- `scripts/build_exe.ps1`：新增 `-SkipNativeBuild`（默认行为不变，便于复用已验证 DLL）。
- `tests/test_v206_vibration_and_chitu.py`（新增）：40 项强制测试。
- `tests/test_feedback_engine.py`、`test_feedback_controls.py`、`test_feedback_stability.py`：按“环境背景默认关闭 + split DSP”新语义调整旧断言，保护机制验证目标不变。

用户原有的其它未提交修改均保留；未执行 Git 提交或推送。

## 5. Windows EXE 交付

- 输出目录：`dist/v206-vibration-fix/`
- 文件：`PetitPad.exe`（26.34 MB）、`build-info.json`
- 构建方式：PyInstaller onefile，非管理员版，`-SkipNativeBuild` 复用已验证的 `build/haptics/PetitAudio.dll`。
- 校验：`verify_windows_bundle.py full` 通过，包含菜单导航可用性与资源完整性检查。
- 原有 `dist/V2.0.2`、`dist/v204-stability-fix`、`dist/v205-control`、`dist/v206-service` 等发布版本未改动。

## 6. 已知问题与未验证项

1. **无真机验证**：当前环境没有魔派赤兔、DualSense、Switch 等实体手柄。所有“通过”均为软件模拟/协议层通过，不等于真机体感通过。赤兔四种连接模式需用户实测后再标记为完全适配。
2. **抛竿自动提示**：`FishingCast` 已具备独立开关、强度与手动试听，但自动触发依赖可靠区分“钓鱼抛竿”与普通工具按键。当前输入层两者都表现为 `use_tool`，因此未在无真机条件下伪造自动抛竿事件；上钩/收线仍由真实音频状态机驱动。
3. **环境背景默认关闭**：老用户升级后环境背景震动不会自动开启；这是有意设计，避免 BGM/对话持续震动的投诉复现。
4. **构建环境限制**：完整 Windows SDK Lib 缺失，原生 DLL 使用生成导入库与 `/MD` 重建；`build_haptic_native.ps1` 原流程在该环境不可直接运行，故打包时复用已验证 DLL。
5. 未修改 Android、未注入游戏、未读取游戏内存、未 Hook、未绕过安全机制。
