# PetitPad Android 1.0.0-rc2 稳定性修复、蓝牙手柄兼容性优化与游戏映射引擎全链路升级报告

> 报告日期：2026-12-22  
> 候选版本：`1.0.0-rc2` (`versionCode = 14`, `applicationId = io.petitpad.poc`)  
> 交付包：[PetitPad-1.0.0-rc2.apk](../../releases/PetitPad-1.0.0-rc2.apk)（候选测试版 · Android Debug 签名，与 0.4.2 / rc1 证书一致，支持无损覆盖安装）  
> 校验文件：[PetitPad-1.0.0-rc2.apk.sha256](../../releases/PetitPad-1.0.0-rc2.apk.sha256)

---

## 1. 新版 APK 校验与构建指标

| 项目 | 结果 |
|---|---|
| 候选测试版 APK 路径 | `D:\Agent_Project\miHOYO\PetitPad-Android\releases\PetitPad-1.0.0-rc2.apk` |
| 文件大小 | `39,565,482` 字节 |
| SHA-256 | `9554DCAC261EE397A4B7DE16F0565DD56590E9E71C2A535948ECE8B238EEC2B7` |
| 签名类型与兼容性 | **测试签名（Android Debug 证书）**；APK Signature Scheme v2 验证通过；签名证书 SHA-256 `e7a31ab628ad67197ac1a6adf44ac7c52e9dbef08bc4b8de05cd0c3a53010c23` 与 `PetitPad-0.4.2.apk` 完全一致，支持覆盖安装保留数据 |
| 16 KB 对齐检查 | `zipalign -c -P 16 -v 4` -> **Verification successful** |
| Manifest 权限最小化 | 已移除第三方 `libadb-android` 隐式引入的 `WRITE_EXTERNAL_STORAGE`、`READ_EXTERNAL_STORAGE`、`READ_PHONE_STATE`，仅保留运行必需权限 |
| R8 Release 构建产物 | `app/build/outputs/apk/release/app-release-unsigned.apk`（`16,674,014` 字节，SHA-256 `74D3FD580936490BE6116A37DE1FF869D4AC4C2BEA2480F2F9BD134D3FC888FA`，未配置正式签名密钥，仅验证 R8 混淆与资源压缩） |
| 自动化单元测试 | **72 / 72 通过**（0 失败，0 错误，0 跳过） |
| Android Lint | **0 错误**，29 警告；`lintVitalRelease` 0 错误 |

---

## 2. 审查发现的 10 个问题逐项修复结果

| 编号 | 审查问题 | 根因 | rc2 修复实现 | 回归验证 |
|---|---|---|---|---|
| **1** | 多品牌手柄识别与实际游戏映射脱节 | 首页/`OverlayService`/`DualSenseReader` 硬编码 `054c:0ce6` + `!usbMatch` + 蓝牙 `0005`；同型号 USB+BT 共存误判 | 统一 `ControllerDeviceRegistry`（12+ 品牌）+ `ControllerTransportClassifier`（区分同型号 BT/USB）+ `GamepadEvdevIdentity` + `GamepadReader` + 首页多手柄选择器，全链路传递所选手柄 `VID/PID/Bus/Name` | `GamepadAndMappingRuntimeTest` 全部通过；DEX 符号检查确认 `GamepadReader` 与 `ControllerTransportClassifier` 已编入实际路径 |
| **2** | 切换 Shizuku 后仍可能使用旧无线调试端口 | `ActivationManager` 未清空 `connectionPort`；`OverlayService` 仅靠 `port == 0` 判断模式 | 持久化所选 `backendMode`；切换至 `EXTERNAL_SHIZUKU` 时清空快照 `connectionPort`（保留磁盘配对凭据）；`MainActivity` -> `OverlayService` 显式传递 `backendMode`，关闭无线调试绝不切回内置通道 | `Rc2AuditRegressionTest.externalShizukuClearsLocalPortAndIgnoresWirelessDebuggingOff` 通过 |
| **3** | 新版映射引擎及参数未接入实际游戏 | `OverlayService` 仅发旧按键表，`ShizukuUserService` 固定走 `DualSenseReader` + 32ms `PadGesture` | 新增 `GameRuntimeConfig` + `GameMappingRuntime`，通过扩展 AIDL/本地协议 `configureGamepad` + `startConfiguredGamepad` 真正接入 `ActionMappingEngine`、`LeftStickProcessor`、`RightStickCameraProcessor`（60/90/120Hz）、`TriggerProcessor`、`TouchEventDispatcher`、`ScreenCoordMapper`；并在 `GameProfileEditor` 开放全部参数 | `GamepadAndMappingRuntimeTest.tuningSettingsAffectActualGameRuntimeOutput` 验证反转 Y、灵敏度、刷新率、扳机阈值、建造模式均直接改变实际输出；DEX 检查确认全部已接入 |
| **4** | 冷启动遇到旧端口无法自动恢复 | `checkStatus(autoVerifyIfReady=true)` 将缓存 `savedPort` 错传为 `manualPort`，跳过了端口重发现 | 严格区分 `cachedPort` 与 `manualPort`；冷启动缓存端口失效自动调用 `discoverConnectionPort(exclude = cachedPort)` 重新发现、验证并保存新端口 | `Rc2AuditRegressionTest.staleCachedPortOnStartupAutoRediscoversAndSavesNewPort` 通过 |
| **5** | 蓝牙手柄断开被误判为权限服务断开 | `OverlayService.fail` 按 `"断开"` 字符串匹配，误调 `onServiceDisconnected` 清空权限状态 | 引入强类型 `SessionStopReason`；蓝牙断开仅释放全部按键/触点并进入 20s 前台自动重连等待（支持蓝牙重连后 Android `deviceId` 变化），保留有效 ADB/Shizuku 状态 | 代码审查 + `OverlayService` 生命周期路径核对 |
| **6** | 清除配对后旧通知回调仍能写回已配对 | 缺少配对会话 ID；旧异步回调在 `resetCredentials()` 后继续写盘与改状态 | 引入单调 `pairingSessionId`；`resetCredentials()` / `selectBackend()` 立即失效会话并取消在途协程；`PairingReply` 写盘前与 `ActivationManager` 更新前双重核验会话 ID | `Rc2AuditRegressionTest.staleNotificationAfterResetCannotWriteBackPairedState` 通过 |
| **7** | 激活成功提示与实际可用能力不一致 | 激活阶段直接硬编码 `touchReady = true` / Shizuku `inputReady = true` | 引入三态 `CapabilityState`（`已验证` / `待验证` / `不可用`），拆分为服务连接、按键输出、触控输出、目标窗口、映射运行 5 项实时状态；首页、向导、诊断三处严格一致，绝不向无关应用发测试事件 | `Rc2AuditRegressionTest.capabilitiesDistinguishServiceAuthFromUnverifiedTouchAndTargetWindow` 通过 |
| **8** | 配置备份、升级和恢复失败仍提示成功 | `ProfileRepository` 用 `runCatching` 吞掉备份/迁移/恢复写入异常 | 抽出 `ProfileFileStore` 与受检 `AtomicTextWriter`；备份失败保护原文件不改写；损坏文件绝不覆盖有效备份；恢复写盘失败明确标记 `persistedToDisk = false` 并提示用户 | `Rc2AuditRegressionTest.profileStoreHandlesBackupMigrationAndRecoveryWriteFailuresSafely` 通过 |
| **9** | 组合键与单键长按重复触发 | 组合键成立时未清理修饰键在 `pendingLongPress` 中的长按计时器 | 组合键触发立即移除修饰键所有待决长按任务并标记 `chordConsumedModifiers`，支持不同按键顺序 | `Rc2AuditRegressionTest.chordCancelsConsumedModifierLongPressTimer` 通过 |
| **10** | 多实体键映射同一输出时提前释放 | `ActionMappingEngine` 按规则而非 `OutputTarget` 追踪按住状态 | 改为 `outputHolders: LinkedHashMap<OutputTarget, MutableSet<ButtonBindingRule>>` 引用计数，仅 `0->1` 发 `DOWN`、仅 `1->0` 发 `UP` | `Rc2AuditRegressionTest.sharedOutputHoldsUntilLastPhysicalSourceReleases` 通过 |

---

## 3. 实际游戏映射调用路径说明（rc2 真实链路）

```text
MainActivity (选择手柄 VID/PID/Bus + 显式激活通道 backendMode)
  └─> OverlayService (按 backendMode 启动 LocalSession 或 ShizukuManager；计算含刘海/导航栏 insets 的 ContentRect)
        └─> IInputSession.configureGamepad(GameRuntimeConfig JSON) + startConfiguredGamepad(left, top, w, h, rot)
              ├─> LocalInputMain (内置 ADB UID 2000 进程) 或 ShizukuUserService (外置 Shizuku UID 2000 进程)
              ├─> GamepadReader (单持久 getevent -v15 -l 流 + GamepadEvdevIdentity + EvdevLineParser 动态轴范围解析)
              └─> GameMappingRuntime
                    ├─> ActionMappingEngine (按键/长按/组合键/建造模式/输出引用计数)
                    ├─> LeftStickProcessor (360° 径向死区 + 曲线 + 键盘 WASD / 虚拟摇杆触控)
                    ├─> RightStickCameraProcessor (真实 dt 相对视角滑动 + 独立 XY 灵敏度 + Y 反转 + 边界平滑重定位，60/90/120Hz 按需调度)
                    ├─> TriggerProcessor (模拟/数字迟滞防抖 + 防重复触发)
                    ├─> ScreenCoordMapper (按 ContentRect 归一化还原手机/平板坐标)
                    └─> TouchEventDispatcher (PointerAllocator 多点 ID/Index 管理 + 安全 MOVE 合并 + LatencyTracker)
                          └─> InputManagerBridge (定向注入 IInputManager，高频模拟轴 80ms 前台校验缓存降延迟)
```

---

## 4. 新旧版本功能对比（rc1 → rc2）

| 能力维度 | 1.0.0-rc1 (versionCode 13) | 1.0.0-rc2 (versionCode 14) |
|---|---|---|
| 游戏可用手柄范围 | 仅蓝牙标准版 DualSense (`054C:0CE6`) | 统一支持 12+ 主流品牌蓝牙/USB 手柄 + 标准 HID + 多手柄选择 + 同型号 BT/USB 区分 |
| 激活通道隔离 | 切 Shizuku 后仍可能误用旧 ADB 端口 | 显式持久化与传递 `backendMode`，关闭无线调试不影响 Shizuku |
| 游戏内实际映射引擎 | 仅旧 `DualSenseReader` + 32ms 固定步长 `PadGesture` | 全链路接入 `GameMappingRuntime`（60/90/120Hz `dt` 视角、可调死区/灵敏度/Y反转/曲线/扳机阈值/组合键/建造模式） |
| 蓝牙中途断开行为 | 误判为权限服务断开，清空权限状态 | 立即释放全部输入、保留有效权限状态，游戏前台 20 秒内蓝牙重连（含新 `deviceId`）自动安全恢复 |
| 权限状态真实性 | 激活即标触控就绪 | 区分 5 项能力（服务连接/按键/触控/目标窗口/运行态），未实测项标「待验证」 |
| 配置安全 | 备份/恢复写盘失败静默吞错 | 备份失败保护原文件、损坏文件不覆盖有效备份、写盘失败显式提示 |
| 权限最小化 | 含第三方隐式引入的 3 项存储/电话权限 | 已移除 3 项冗余权限 |

---

## 5. 手柄兼容性列表（已内置规则，真机仍待逐一验证）

1. PS5 DualSense (`054C:0CE6`) — 蓝牙/USB
2. PS5 DualSense Edge (`054C:0DF2`) — 蓝牙/USB
3. PS4 DualShock 4 / v2 (`054C:05C4`, `054C:09CC`) — 蓝牙/USB
4. Xbox One 蓝牙/有线 (`045E:02EA`, `02FD`, `02E0`) — 蓝牙/USB
5. Xbox Series X|S & Elite 2 (`045E:0B12`, `0B13`, `0B00`, `0B05`) — 蓝牙/USB
6. Nintendo Switch Pro (`057E:2009`) & Switch 2 Pro (`057E:2069`) — 蓝牙/USB
7. 八位堂 8BitDo 系列 (`2DC8:*` 及名称识别，支持 XInput/Switch 模式区分)
8. 飞智 Flydigi 系列 (`04B4:*`, `2E24:*` 及 Vader/Apex/Direwolf 名称识别)
9. 盖世小鸡 GameSir 系列 (`3537:*` 及 Nova/Cyclone/G8 名称识别)
10. 北通 BeiTong 系列 (`20BC:*`, `11C0:*` 及 Asura/Zeus/Kunpeng 名称识别)
11. 莱仕达 PXN 系列 (`0079:181C`, `11FF:3331`, `20D6:A711` 及 PXN-P50S 识别)
12. 标准 Android HID 手柄（需同时具备 `SOURCE_GAMEPAD` 与摇杆轴；缺少描述的设备明确标为「暂未确认兼容」）

---

## 6. 自动化测试与压力测试结果（72 / 72 通过，0 失败）

- **原有测试回归**：38 项全通（含 `DualSenseKeysTest`、`SessionSafetyTest`、`PadGestureTest`、`PointerStateTest`、`KeyStateTest`、`LocalPortsTest` 等）。
- **激活与审计回归**：`ActivationManagerTest`（11 项）+ `Rc2AuditRegressionTest`（7 项，完整覆盖原 `RcAuditTest.kt` 5 项复现用例及问题 7、8）全通。
- **手柄、引擎与屏幕适配**：`MappingEngineTest`（5 项）+ `TouchAndMigrationTest`（4 项）+ `GamepadAndMappingRuntimeTest`（5 项，覆盖 12 品牌、BT/USB 共存、evdev 8/10/16-bit 轴解析、实时参数生效、全部 7 种手机/平板分辨率 `1920×1080` / `2340×1080` / `2400×1080` / `3200×1440` / `2560×1600` / `2880×1800` / `2732×2048` 与正反横屏安全区）全通。
- **性能与压力测试（`StressAndStabilityTest`，2 项）**：
  - 3,000 次 120Hz 高频双摇杆+按键并发 + 2,000 次随机模糊事件 + 定期模拟突发断连 `releaseAll()`：卡键 `0`、残留触点 `0`、丢弃事件 `0`、重复 `DOWN` / 孤立 `UP` `0`、引擎内部平均处理延迟 `< 5ms`（JVM 环境实测，不等同真机蓝牙端到端延迟）。
  - 30 次快速连续 `BUILT_IN_ADB ↔ EXTERNAL_SHIZUKU` 通道切换：无状态错乱或旧端口泄漏。

---

## 7. 尚未验证的真机项目与剩余风险

> 本机无物理 Android 手机/平板连接（`adb devices -l` 为空）且未安装 Android Emulator，因此**所有真机项目均未标记通过**，详见 [DEVICE_TEST_GUIDE.md](DEVICE_TEST_GUIDE.md)。

### 待真机重点验证项目
1. **手机与平板覆盖安装**：从 `0.4.2` / `rc1` 覆盖安装 `PetitPad-1.0.0-rc2.apk`，确认保留既有配对、键位与配置。
2. **多品牌真实蓝牙/USB 链路**：在手机与平板上分别实测 DualSense、Xbox、Switch Pro、八位堂/飞智/小鸡/北通/莱仕达的按键、双摇杆、扳机与断连自动重连（含 `deviceId` 变化）。
3. **《星布谷地》实机游玩与延迟**：实测左摇杆移动 + 右摇杆 60/90/120Hz 视角转动 + 按键/建造模式并发，测量真实蓝牙端到端延迟与确认游戏是否对原生手柄产生双重输入。
4. **双通道切换与冷启动恢复**：实测先内置配对、再切外部 Shizuku 并关闭无线调试启动游戏；实测重启手机、切换 Wi-Fi 与端口变化自动恢复。
5. **异常存储与长稳**：60 分钟连续运行与魅族 Flyme / 小米 / 平板多分辨率安全区坐标校准验证。

### 剩余风险与已知限制
- **候选测试签名**：`PetitPad-1.0.0-rc2.apk` 为 Debug 签名（允许调试，方便直接覆盖 0.4.2 实测）；正式公开发布前需配置发布签名环境变量生成签名版 Release APK。
- **游戏原生手柄重复响应**：非独占 `getevent` 方案不会拦截系统分发给前景游戏的原始手柄事件，如《星布谷地》对某手柄型号启用原生支持，可能出现双重输入，需真机实测确认。
- **OEM ROM 限制**：部分厂商系统对 UID 2000 读取 `/dev/input/event*` 或非公开 `IInputManager` 方法存在裁剪或后台冻结限制，兼容性以实机测试为准。
