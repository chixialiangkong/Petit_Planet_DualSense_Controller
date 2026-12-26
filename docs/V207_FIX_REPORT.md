# PetitPad Windows v2.0.7 专项修复交付

2026-12-18，Windows 普通权限完整包。改动限于 PetitPad Windows，基于已有的未提交工作继续编辑。没有改 Android、游戏客户端或个人配置，没有自动提交或推送。

## 确认的问题与修改位置

| 根因 | 修改位置与行为 |
|---|---|
| 旧 Footstep 在计算强度、生成备用事件及混音阶段仍可控制全部步态 | gamepad/feedback_config.py 的 migrate_to_v3、movement_gain、action_gain 以显式配置为准。feedback_fallback.py 的 ControllerActionFallback.step 与 feedback_mixer.py 的 play/render 使用独立动作。 |
| 音频冲击可单独触发脚步，原始尾音和旧 DLL 的混合背景可绕过开关 | feedback_capture.process_audio_capture 和 Mixer.render 使用有效移动与新起音，独立播放短波形，旧接口安全降级。feedback_driver_state 提供警告。 |
| 松开冲刺键即丢失步态，Python 与 DLL 使用不同提示 | feedback_config.next_gait、feedback_events.Detector.context、FeedbackService._drain_frames 和 Daemon.step 统一输入步态，兼容前台键盘，换设备清理旧帧。 |
| 抛竿只在部分设备读取 FishingPull，关闭某阶段可能干扰其他阶段 | feedback_capture 确认 cast 到 wait 后读取 FishingCast。Detector.detect 在等待与收线阶段隔离其他识别。feedback_tuning 保留北通专用曲线并服从分轨。 |
| 保存任何配置都会全局复位，可能中断其他声音或重触发长按 | feedback_manual.dispatch_command 仅对需要重建会话的更改执行复位。FeedbackService._tick 在工作线程按动作清理，保留识别。 |
| 赤兔首次连接漏用策略，手动预设与输入分离，切换后污染全局参数 | daemon.py 的 _sync_input_policy、select_device 和 _apply_scanned_devices_locked 统一解析。engine.py 的 trigger_policy 运行时覆盖。betop_kunpeng50.py、mobapad_chitu.py、profiles.py 和 feedback_manual.py 分离设备身份与预设。 |
| 两帧低值、同包重复读取、读失败叠加失焦与扫描抖动 | devices.py、model.py 保留包序号及复核短时缺失槽位。Engine._update_trigger 按新报告计数并有限时确认。Daemon.step 优先处理安全释放。sink.py 记录成功抬起原因。 |
| Switch 变化式报告可能被无限信任 | hid_native.NativeHidReader.read 和 input_stalled 结合句柄、读取线程及读循环健康状态，保留正常长按。 |
| 工作台重复控件、异步覆盖、HTTP 失败转用浏览器、诊断不准确 | ui/feedback.js 的 controls、picker、save、fetchState、renderLiveGrid 及 ui/workbench.js 的 triggerRumble。浏览器测试仅允许独立 file 页面显式 demo=1。feedback_diag、feedback_driver_state、devices.XInputFeedbackAdapter 区分目标与成功写入，任意一侧停震优先。 |

## 验收摘要

- Python 639 项通过，0 失败、0 跳过。JavaScript 语法与交互模拟通过，Git 差异检查通过。设备和游戏输入均在隔离环境模拟。
- 同一 60 秒音频回放，旧包静止、菜单各 1052 帧非零 XInput 目标，新版均为 0，走路与奔跑分别 600 和 750 帧。只开抛竿时，通用与北通从不触发恢复为各触发一次。原生 DSP 数据与矩阵见下方分报告。
- 首次扫描赤兔 3 帧 / 100 ms，切回普通手柄 2 帧 / 80 ms。模拟长按至 60 秒期间左键按下一次、抬起零次，松开后仅抬起一次。120 Hz 实时并发测试 P99 3.5077 ms，有 1 个长帧超过 8.33 ms。

## 发布包验证

- 发布路径为 `dist/v207-vibration-chitu-fix/PetitPad.exe`，27,825,778 字节。版本模块为 2.0.7，清单为 asInvoker，保留旧版。EXE SHA-256 为 `F24D4F7A73539E579300B386072628D7A791790624E112DBC13D486BF8A139CB`。
- 以 PyInstaller 6.22.3 执行 `scripts/build_exe.ps1 -NoAdmin -SkipNativeBuild -OutputDirectory dist/v207-vibration-chitu-fix`。本次没有修改工作区原有 native/dsp.cpp。原 DLL 与保留的 v2.0.6 发布包逐字节一致，构建前已用实际音频测试分离 ABI。包内解出的 DLL 也实际加载并调用了分离处理，检测到 pp_process_split、pp_mix_channels_split。DLL SHA-256 为 `6D9BFF47BE94AD9451CF39A8AF38059AC369C77AB436EA9452F0BCCFB0C3DA58`。
- `scripts/verify_windows_bundle.py dist/v207-vibration-chitu-fix/PetitPad.exe full --check-source` 校验 43 个 gamepad 模块的编译代码对象、6 个 UI 文件、16 个动作素材和 1 个 DLL。菜单导航完整。未发现个人配置、录音、注入载荷或额外可执行工具。为避免接管正在运行的映射，未直接启动桌面 EXE。

## 证据与剩余风险

[震动独立性与钓鱼矩阵](V207_VIBRATION_INDEPENDENCE.md) · [赤兔兼容和真机清单](V207_CHITU_COMPATIBILITY.md) · [扳机事件与释放延迟](V207_TRIGGER_STABILITY.md) · [回归记录](V207_REGRESSION_REPORT.md) · [性能记录](V207_PERFORMANCE_REPORT.md)

本次没有实体赤兔或游戏内验证。实际设备上报的身份、共轴扳机、仅变化式上报时丢失松开包、用户键位冲突和游戏声音差异仍需验证。软件只能根据合法输入和音频推断动作，无法观察被障碍物挡住、过场动画等游戏内部状态。未对没有可靠判据的动作伪造成功反馈。
