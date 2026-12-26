# 震动系统稳定性专项报告

版本：V2.0.4 · 日期：2026-12-17

## 1. 逐项结论

| 审查线索 | 复核结论 | 处理 |
|---|---|---|
| 暂停后持续写 120 次零报文 | 当前 `Writer._run` 已用 `last != state` 去重；重复 `set()` 只写一次 RESET | 新增回归测试锁定，无代码改动 |
| 旧设备停震重试无法结束 | **确认存在**：`_pending_stops` 失败重试无次数上限，永久失效设备会无限重试/泄漏 | 已修复 |
| DS4 蓝牙简化报文误判为 USB | 当前 `hid_native.py` 已有 `report_mode` 判定（bt-simple/usb-full）与内容启发式 | 属此前修复，本次未重复改动 |
| 连接代次隔离 | 已有 `connection_generation`；`desired` 用了代次，`pending_stops` 未用 | 本次补强（见下） |

## 2. 本次修复：停震重试上限（问题8）

- 新增 `MAX_STOP_ATTEMPTS = 8`：指数退避 15ms→200ms 封顶，约 1.3s 后放弃该停震任务，记入 `last_error` / `stop_failures`。
- 设备断连（`connected is False`）时立即放弃，不再重试。
- 放弃时释放队列条目，避免对象泄漏与错误计数无限增长。
- `force_stop`（紧急停止）仍对仍可访问的设备强制执行，不受影响。

测试：`test_permanently_failed_stop_is_eventually_abandoned`（永久失败设备最终放弃，尝试次数 < 30）。

## 3. 保活与多设备保护

- 蓝牙保活报文 `KEEPALIVE_INTERVAL = 8.0` 未改动，不会被停震上限影响。
- 旧连接停震不误伤新连接：`_run` 中 `if not item["force"] and p_reader is desired_now: pop` 保留。
- 120Hz 输入循环不直接做阻塞 HID 写入：写入仍由独立 `petitpad-hid-output` 线程处理。
- 程序退出前 `Writer._run` 的 `finally` 仍对目标设备做最多 5 次 RESET 尽力停震。

## 4. 功能无回归（现有 537 项测试全通过）

覆盖：Xbox 标准双马达、飞智、北通鲲鹏50、PXN-P50S、盖世小鸡、八位堂、DualSense USB/蓝牙、自适应扳机、DS4、Switch Pro / Switch 2 实验支持、左右马达独立测试、强度调节、动作震动、音频震动、校准、全局紧急停止、断线重连恢复。

## 5. 待实机验证

1. 各型号在真实断线/重连/2.4G→USB 切换下的停震与恢复。
2. DS4 蓝牙简化报告在真实手柄上的 report_mode 判定。
3. 鲲鹏 20 双马达在三种连接模式的实际手感（能力标记 `hardware_verified=False`）。
4. 长时间（>1h）连续震动下的写入错误与资源占用。
