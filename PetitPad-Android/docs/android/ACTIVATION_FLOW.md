# PetitPad Android 权限激活、配对与服务恢复流程设计

> 对应核心源码：`io.petitpad.poc.activation.*` 与 `io.petitpad.poc.local.*`

---

## 1. 总体激活方案

- **正式版默认后端**：内置无线调试 ADB 客户端（`ActivationBackendMode.BUILT_IN_ADB`）+ 本地 `app_process` 独立权限服务（`LocalInputMain` -> `ShizukuUserService`）。用户仅需一部手机、一个手柄与一个 APK，无需电脑、Root 或额外安装 Shizuku。
- **保留兼容后端**：外部 Shizuku 模式（`ActivationBackendMode.EXTERNAL_SHIZUKU`），使用官方 `Shizuku-API 13.1.5` 检测安装、Binder、运行状态、授权与非守护 UserService。

---

## 2. 18 状态机与转换规则（`ActivationManager`）

状态集合（`ActivationState`）：
`INACTIVE` · `CHECKING` · `DEVELOPER_OPTIONS_REQUIRED` · `WIRELESS_DEBUGGING_REQUIRED` · `DISCOVERING_PAIRING_SERVICE` · `WAITING_FOR_PAIRING` · `PAIRING` · `PAIRED` · `DISCOVERING_CONNECTION_SERVICE` · `CONNECTING` · `CONNECTED` · `PERMISSION_REQUIRED` · `STARTING_SERVICE` · `VERIFYING_PERMISSION` · `ACTIVE` · `DISCONNECTED` · `PERMISSION_REVOKED` · `RECOVERING` · `FAILED`

```mermaid
stateDiagram-v2
    [*] --> INACTIVE
    INACTIVE --> CHECKING: checkStatus()
    CHECKING --> DEVELOPER_OPTIONS_REQUIRED: 开发者选项关闭
    CHECKING --> WIRELESS_DEBUGGING_REQUIRED: 未连Wi-Fi或无线调试关闭
    CHECKING --> INACTIVE: 无本机凭据
    CHECKING --> PAIRED: 已有有效凭据(复用)
    CHECKING --> ACTIVE: 已验证复用

    INACTIVE --> DISCOVERING_PAIRING_SERVICE: startPairingDiscovery()
    DISCOVERING_PAIRING_SERVICE --> WAITING_FOR_PAIRING: 通知已发出/等待配对码
    WAITING_FOR_PAIRING --> PAIRING: submitPairingCode(6位码)
    PAIRING --> PAIRED: 真实配对成功 -> 触发ShowPairingSuccess
    PAIRING --> WAITING_FOR_PAIRING: 配对码错或过期(可重试)

    PAIRED --> DISCOVERING_CONNECTION_SERVICE: activateService()
    DISCOVERING_CONNECTION_SERVICE --> CONNECTING: 发现本机连接端口
    CONNECTING --> STARTING_SERVICE: ADB握手成功
    STARTING_SERVICE --> VERIFYING_PERMISSION: 启动app_process
    VERIFYING_PERMISSION --> ACTIVE: UID=2000+权限+输入+触控全通过 -> ShowActivationSuccess
    VERIFYING_PERMISSION --> PERMISSION_REQUIRED: 权限或接口缺失
    VERIFYING_PERMISSION --> PERMISSION_REVOKED: 凭据失效/被撤销
    VERIFYING_PERMISSION --> FAILED: 端口不可达/超时

    ACTIVE --> DISCONNECTED: 服务/连接断开(立即退出ACTIVE)
    ACTIVE --> PERMISSION_REVOKED: 授权撤销(立即退出ACTIVE)
    DISCONNECTED --> RECOVERING: recover(指数退避最多3次)
    RECOVERING --> ACTIVE: 恢复成功(不重播首次成功弹窗)
    RECOVERING --> DISCONNECTED: 重试耗尽
    RECOVERING --> PERMISSION_REVOKED: 凭据已失效
```

### 关键并发与正确性约束
1. **单飞互斥（Single-Flight）**：同一时间仅允许一个异步激活任务在飞，重复点击被安全忽略。
2. **会话代际令牌（`sessionGen: AtomicLong`）**：重置凭据、切换后端或断连时递增代际，旧异步回调自动丢弃，彻底杜绝乱序回调污染状态。
3. **持久状态与一次性事件分离**：持久 UI 状态通过 `StateFlow<ActivationSnapshot>` 发布；两次成功弹窗通过 `SharedFlow<ActivationEvent>(replay = 0)` 发布，屏幕旋转或 Activity 重建绝不重复弹窗或重复振动。

---

## 3. mDNS 本机发现与安全边界（`LocalDiscovery.kt`）

- 严格区分 `_adb-tls-pairing._tcp`（配对端口）与 `_adb-tls-connect._tcp`（连接端口）。
- **本机端点双重校验**：
  1. `LocalEndpointValidator.matchesLocalInterface()` 校验解析出的 IP 属于本机回环或本机网卡；
  2. `LocalEndpointValidator.isLocalPortBound()` 校验 `127.0.0.1:port` 在本机确有守护进程占用；
  3. 所有 ADB 握手与执行流**强制硬连 `127.0.0.1`**，绝不连接局域网其他设备。
- 支持服务名去重、超时（默认 4.5s）、端口变更排除旧端口重发现（`exclude` 参数）、手动端口备用输入，以及 `finally` 块中可靠释放 `NsdManager.DiscoveryListener`。

---

## 4. 通知栏快捷配对与凭据安全（`PairingReply.kt` / `LocalAdb.kt`）

- **通知文案**：
  - 标题：`PetitPad 无线调试配对`
  - 正文：`请输入系统显示的六位配对码，即可完成设备配对。`
  - 输入提示：`输入六位配对码`
  - 按钮：`确认配对`
- **前导零与隐私保护**：按字符串正则 `^[0-9]{6}$` 校验保留前导零（如 `"001234"`）；用 `CharArray` 接收并在完成后立即覆写清零；配对码绝不写盘、绝不入日志。
- **Android 13 通知权限降级**：用户拒绝 `POST_NOTIFICATIONS` 时，向导自动展开应用内/分屏输入框，仍可完成配对。
- **无打扰回流**：用户在系统设置页完成通知栏配对后，取消输入通知（ID 71）并发送“配对成功”点击返回通知（ID 73），不强行后台拉起 Activity。
- **本机密钥对**：基于 `AndroidKeyStore` 生成 2048 位 RSA 密钥对（alias `petitpad.local.v2`），无硬编码或上传私钥；诊断页与向导均提供一键删除凭据入口（`LocalAdb.clearCredentials()`）。

---

## 5. 五步首次激活向导与两次真实成功反馈

1. **步骤 1 · 开启开发者选项**：机型适配图文说明（含魅族 Flyme、小米 HyperOS、OPPO、vivo、华为/荣耀、三星与原生 Android）+ 设置直达入口。
2. **步骤 2 · 开启无线调试**：检查 Wi-Fi 状态与无线调试状态（ROM 不可读时如实显示“待确认”）。
3. **步骤 3 · 完成设备配对**：引导打开系统配对码弹窗并通知栏输入，支持失败重试与手动端口输入；外部模式自动切换为 Shizuku 引导。
4. **步骤 4 · 启动手柄映射服务**：逐项显示本机凭据、服务启动（UID 2000）、系统输入权限（`INJECT_EVENTS`）与输入/触控后端校验结果。
5. **步骤 5 · 激活完成**：提供连接手柄、测试手柄、加载《星布谷地》键位与开始使用入口。

- **两次成功弹窗（`SuccessFeedbackDialog.kt`）**：共享绿色圆形 + 白色勾选约 400ms 动画（圆缩放 190ms + 勾选路径绘制 210ms），单次轻微触觉反馈，遵循系统 `ANIMATOR_DURATION_SCALE` 与深浅色主题。仅在真实收到本次配对成功或完整服务能力验证通过时触发。

---

## 6. 服务恢复与网络变更策略

- **冷启动静默复用（`checkOrAutoRecoverOnLaunch()`）**：重复打开应用或手机重启后，如已存在本机凭据，首页自动静默验证既有连接/重新发现端口，不要求重新配对，也不重播首次成功弹窗。
- **后台配对回流一致性（`consumePendingPairingSuccess()` + `onNewIntent`）**：用户在系统设置页通过通知栏完成配对时，标记一次性待消费确认位；点按「配对成功」通知或切回向导页时仅弹出一次配对成功弹窗，旋转屏幕绝不重复触发，同时自动清理配对通知。
- **Wi-Fi 网络监听（`ConnectivityManager.NetworkCallback`）**：向导运行期间实时监听 Wi-Fi 断开与切换，断开时立即转入「等待开启无线调试」并给出前往 Wi-Fi 设置的一键入口，切换网络时清除失效配对端口并触发重连/重新发现。
- 端口变更时自动排除旧端口重新 mDNS 发现；失败按指数退避（1s → 2s → 4s，最多 3 次）有限重试。
- 凭据失效或权限撤销立即终止重试并切入 `PERMISSION_REVOKED`，避免无效循环耗电。
- `OverlayService` 断开或异常失败时立即调用 `releaseAll()` 清理所有按键/触点并通知 `ActivationRuntime` 退出 `ACTIVE`。
