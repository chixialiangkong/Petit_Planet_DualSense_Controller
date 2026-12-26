# PetitPad Android 映射引擎验收与测试报告

> 报告日期：2026-12-25  
> 工程版本：`1.0.0-rc7` (`versionCode = 19`, `applicationId = io.petitpad.poc`, `minSdk = 33`, `targetSdk = 35`, `compileSdk = 37`)  
> 架构状态：已完成五层解耦（**Input Engine / Mapping Engine / Touch Engine / Feedback Engine / Game Profile**）与输入采集/标准化管线重构  
> 构建环境：Windows · JDK `21.0.13.1` · Gradle `9.8.2` · AGP `9.4.1` · Kotlin Compose `2.2.10`  
> 真机连接核查：`adb devices -l` 返回空列表（当前环境未接入物理 Android 设备或运行中模拟器；所有真机实测项均如实标注为 **待真机实测**）

---

## 1. 映射引擎五大验收维度总览

| 验收维度 | 自动化离线验收（JVM 全链路） | 实体真机实测状态 | 关键覆盖证据 |
|---|---|---|---|
| **1. Xbox / DualSense / Switch Pro / 国产手柄** | **通过** | **待真机实测** | `MappingEngineAcceptanceTest`、`InputCaptureAndClassificationTest`、`GamepadAndMappingRuntimeTest`：覆盖 Xbox Series (`045E:0B13`)、PS5 DualSense (`054C:0CE6` + Touchpad 伴生节点过滤)、Switch Pro (`057E:2009` 布局与数字扳机)、PXN-P50S / 8BitDo / Flydigi / GameSir / Betop 及键盘型手柄（保守分类→学习→生效）与普通键盘负向隔离 |
| **2. 蓝牙链路测试** | **通过** | **待真机实测** | `MappingEngineAcceptanceTest`、`Rc7StabilityRegressionTest`：覆盖 `bus 0005` 蓝牙发现、同型号蓝牙+USB 共存分流、同型号双蓝牙防抢占槽位（`ControllerBindingManager`）、蓝牙高频批处理 `MotionEvent` 历史样本顺序消费、`EV_SYN SYN_REPORT` 斜向同步与 `SYN_DROPPED` 恢复 |
| **3. 手机和平板测试** | **通过** | **待真机实测** | `MappingEngineAcceptanceTest`、`DualEngineAndScreenAdaptationTest`：覆盖 9 种手机与平板分辨率（16:9 / 19.5:9 / 20:9 / 魅族 18 Pro 3200×1440 / 21:9 超长屏 / 16:10 平板 / 3:2 平板 / 4:3 平板），正反横屏 + 刘海 + 导航栏 insets + 动态旋转/分屏尺寸变化释放旧触点，全部触控坐标与虚拟光标严格落在 `ContentRect` 内 |
| **4. 摇杆、扳机、组合键测试** | **通过** | **待真机实测** | `MappingEngineAcceptanceTest`、`InputNormalizationAxesTriggersAndRegressionTest`、`InputNormalizationButtonsTest`、`PcPetitPlanetSchemeTest`：360° 径向死区与边缘连续性、非对称轴范围/反转/缺失轴不覆盖、`[-1,1]`/`[0,1]`/`BRAKE+GAS` 多轴去重扳机迟滞、数字扳机、HAT+DPAD 仲裁防卡键、《星布谷地》全部 `LB/RB` 组合键与修饰键先松手防误触、350ms 长短按互斥、建造模式 3 工具组与撤销/重做、R3 菜单虚拟光标 + 扳机隔离 |
| **5. 断连重连、切后台与高负载压测** | **通过** | **待真机实测** | `MappingEngineAcceptanceTest`、`Rc7StabilityRegressionTest`、`StressAndStabilityTest`：操作中手柄断连立即释放全部按键与触点（残留 = 0）、新 `deviceId` 重连恢复原槽位与 `DeviceProfile` 校准、SystemUI/IME 瞬态窗口不误断、切桌面立即 `releaseAll()` 与阻断后台触控、息屏清零、无障碍 `onCancelled()` 立即重发 DOWN 恢复、5,000 帧高负载压测零丢弃零卡键且内部调度均值 < 5ms |

---

## 2. 构建、R8 混淆与 Lint 验证记录

执行命令：
```powershell
.\gradlew.bat :app:testDebugUnitTest :app:assembleDebug :app:assembleRelease :app:lintDebug :receiver:assembleDebug
```

- **退出码**：`0`（`BUILD SUCCESSFUL in 55s`）
- **Release R8 混淆与资源压缩**：`:app:minifyReleaseWithR8`、`:app:lintVitalRelease`、`:app:optimizeReleaseResources` 全部通过
- **Android Lint**：`:app:lintDebug` 通过（报告：`app/build/reports/lint-results-debug.html`）

### 产出 APK 路径与 SHA-256

| 产物 | 路径 | 大小 (Bytes) | SHA-256 | 安装状态 |
|---|---|---:|---|---|
| **可安装 Debug APK** | `app/build/outputs/apk/debug/app-debug.apk` | `40,251,537` | `5E13E65465441252FC5C34F0727B3F5143C15F2BF0025448AF80574771AB15F5` | **可直接安装至真机验收**（调试签名） |
| **未签名 R8 Release APK** | `app/build/outputs/apk/release/app-release-unsigned.apk` | `16,903,526` | `635384046B5B3443AB6A232A3E4E33AE0B9F3960DD2FE7F59493589DA842DF9F` | **未签名**（当前环境未配置 `PETITPAD_KEYSTORE_*`，已通过 R8 校验；签名后可分发） |
| **靶场 Receiver Debug APK** | `receiver/build/outputs/apk/debug/receiver-debug.apk` | `2,485,586` | `4B59BF9389B7C8DF87EA47D242D8F83DB3FF02397DB391BD754B9BF175D4FB11` | **可直接安装用于对照验收** |

---

## 3. 全量 JVM 自动化测试明细（123 / 123 通过，0 失败，0 跳过）

| 测试类 | 用例数 | 失败 | 耗时 | 覆盖重点 |
|---|---:|---:|---:|---|
| `MappingEngineAcceptanceTest` *(验收专项)* | 5 | 0 | 2.110s | 4 类手柄、蓝牙共存/历史批处理/EV_SYN、9 种手机平板尺寸、摇杆/扳机/组合键/建造/菜单光标、断连重连/切后台/息屏/无障碍恢复与 5,000 帧压测 |
| `FiveLayerArchitectureTest` *(架构守护)* | 5 | 0 | 0.238s | 五层独立运行验证（无坐标 `MappingSession`、无品牌 `TouchExecutionSession`、无识别耦合 `FeedbackEngine`、可插拔 `GameRuleSet`）及源码 import 边界自动守护 |
| `InputCaptureAndClassificationTest` | 5 | 0 | 0.138s | 6 类设备分级识别、疑似键盘型手柄保守策略、普通键盘负向过滤、系统键保护、多设备隔离与有界保释放队列 |
| `InputNormalizationButtonsTest` | 5 | 0 | 0.039s | 全标准按钮、重复抑制、快点保留、取消键不卡键、未知键保留、学习开关门禁、HAT+DPAD 仲裁与断连释放 |
| `InputNormalizationAxesTriggersAndRegressionTest` | 8 | 0 | 0.160s | 非对称轴、非有限/越界、死区连续性与漂移守护、缺失轴不覆盖、历史样本、`[-1,1]`/`BRAKE+GAS` 去重扳机、`DeviceProfile` 持久化与 5 阶段诊断 |
| `Rc7StabilityRegressionTest` | 8 | 0 | 0.639s | 无障碍单流连续手势、`onCancelled()` 恢复、按键降级防抖、`ForegroundGameMonitor`、`ControllerBindingManager` 防抢占、重复键过滤顺序 |
| `PcPetitPlanetSchemeTest` | 10 | 0 | 0.418s | 《星布谷地》30+ 项动作、组合键防误触、建造模式、全触控/混合/纯键盘模式、evdev 十六进制解析与 v1→v2 迁移 |
| `ActivationManagerTest` + `Rc2AuditRegressionTest` | 18 | 0 | 0.788s | 18 状态激活状态机、配对码前导零、两次成功事件唯一性、退避恢复、断连/撤销权限处理 |
| `DualEngineAndScreenAdaptationTest` | 5 | 0 | 0.083s | 双引擎互斥切换、单流手势衔接、多分辨率锚点适配、菜单虚拟光标、震动节流 |
| `GamepadAndMappingRuntimeTest` + `MappingEngineTest` | 10 | 0 | 0.272s | 12+ 品牌注册表、运行期调优参数、径向死区、视角重定位、扳机迟滞 |
| `StressAndStabilityTest` | 2 | 0 | 0.818s | 高频 120Hz + 随机模糊压测、后端快速切换一致性 |
| `TouchAndMigrationTest` + `SessionSafetyTest` + 其余原有回归测试（10 类） | 42 | 0 | 0.844s | 多点触控并发乱序释放、配置原子迁移与损坏恢复、原有 DualSense/Pointer/Key/Router 全部回归 |
| **合计** | **123** | **0** | **6.547s** | **100% 通过** |

---

## 4. 真机验收执行清单（当前全部标注：待真机实测）

> 严格遵守“编译与单测通过不等于真机实测通过”原则，以下真机项目须安装 `app-debug.apk`（或已签名 Release APK）在实体手机/平板完成实测后方可勾选。

- [ ] **R01 · Xbox 手柄（蓝牙 / USB）**：打开「手柄与触控测试」核对 `CONFIRMED_GAMEPAD`、`Z/RZ` 右摇杆、`BRAKE/GAS` 无双触发；进入《星布谷地》验证左摇杆、右摇杆、RT 工具、LT 工具环、LB+方向键组合。
- [ ] **R02 · DualSense 手柄（蓝牙 / USB）**：确认 `DualSense Touchpad` 伴生节点被过滤；验证方向键与 HAT 不双触发不卡键、`R3` 虚拟光标开关与菜单操作。
- [ ] **R03 · Switch Pro 手柄（蓝牙）**：核对 Nintendo 布局位置化归一化与数字扳机 `L2/R2` 触发。
- [ ] **R04 · 国产手柄（标准 HID / 键盘模式）+ 普通蓝牙键盘负向测试**：标准国产手柄直连可用；键盘模式手柄进入「手柄与触控测试」完成学习并保存 `DeviceProfile` 后生效；普通蓝牙键盘敲击 WASD/空格/回车/音量/返回键绝不误触发。
- [ ] **R05 · 手机（含魅族 18 Pro Android 13 / Android 14+）与平板横屏**：验证全屏横屏、反向横屏、刘海/导航栏下摇杆保持圆形、所有按钮与光标不越界、旋转后无残留触点。
- [ ] **R06 · 断连重连、切后台与息屏**：推住左摇杆+按住 RT 期间关闭手柄电源、切回桌面、息屏、音量弹窗覆盖，核实触点残留 = 0；重新打开手柄电源后自动恢复同一设备配置。
