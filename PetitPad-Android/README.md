# PetitPad Android

当前源码中的主应用与输入靶场均要求 Android 14（API 34）及以上。极简直通模式支持双摇杆和六个按键。无障碍服务无法接收摇杆或输出手势时，可切换到无线调试或 Shizuku。

运行 `gradlew.bat :app:testDebugUnitTest :app:assembleDebug :receiver:assembleDebug` 可执行单元测试并生成两个调试包。

## 历史版本 0.4.2 · 手机与平板测试版

Android 13 及以上。安装 [PetitPad-0.4.2.apk](releases/PetitPad-0.4.2.apk) 即可使用内置本机连接，无需另装 Shizuku、测试靶场或键盘软件。调试签名，包名 io.petitpad.poc，保留此前 Kotlin 版的配置。不要在不可信的 Wi-Fi 上开启无线调试。

## 从 0.4.0 升级

直接覆盖安装，保留游戏、键位和本机连接设置。新安装和旧版纯键盘配置均保持纯键盘模式。若之前已在 0.4.1 保存混合键位，这些键位也会保留。

需要触控跑步、背包、任务及右摇杆滑动时，先在「游戏配置」中选中星布谷地和键盘，再打开「编辑手柄键位」→「星布谷地混合预设」→「保存」。该预设会替换手柄键位草稿。不同屏幕比例请先用本机全屏横屏截图校准。仅在探索画面使用，菜单、黑边和画面缩放可能改变触点位置。混合映射要求全屏横屏，旋转或窗口变化后请重新启动。若提示释放未确认，请先检查游戏是否有残留输入，关闭系统弹窗后重新启动映射。

## 首次连接

1. 在系统设置中启用开发者选项。连接可信 Wi-Fi，打开 PetitPad 的「本机连接」，点「发送配对通知并打开设置」，允许通知。
2. 在系统开发者选项中开启「无线调试」，进入详情页，点「使用配对码配对设备」。保持弹窗打开，下拉通知栏，在 PetitPad 通知里回复六位配对码。配对会授予 PetitPad 本机 ADB 调试权限，应用只向本机回环地址发起 ADB 连接。
3. 点配对成功通知返回，等待自动查找连接端口，点「验证并启用」。游戏期间保持无线调试开启。系统更新端口时，启动映射会尝试重新查找并保存验证成功的端口。
4. 手柄通过蓝牙连接后，首页点「使用手柄启动」。手柄模式无需悬浮窗。新安装默认使用《星布谷地》（com.miHoYo.Planet）。若升级后显示「输入靶场」，进入「游戏配置」选择「星布谷地」和「键盘」，再点「保存并选中」。

若自动配对未成功，可在通知中依次输入配对弹窗里的端口、空格、六位配对码。没有通知权限可用分屏，依次输入配对端口与六位码。验证时用的是无线调试**主页**中 IP 地址后的连接端口，可点「重新查找」或手填。手机重启或换网络后，请确认无线调试仍然开启。配对失效时需重新配对。

切出目标应用、息屏或断开手柄会停止映射。重连手柄后从首页重新启动。结束后可以关闭系统无线调试。若要撤销授权，在系统无线调试的「已配对设备」中取消 PetitPad 的配对。在应用内清除连接设置仅停用内置模式。已安装并授权 Shizuku 的用户可继续使用原连接方式。

## 蓝牙 DualSense 键位

| 手柄 | 默认键盘输出 |
| --- | --- |
| 左摇杆 | WASD，支持斜向和回中 |
| ×、□、○、△ | 空格、F、Esc、R |
| 十字键上、下、左、右 | M、Z、T、C |
| L1、R1、L2、R2 | 左 Shift、左 Ctrl、Tab、E |
| Options | Enter |
| Create、L3、R3、右摇杆 | 默认不映射，可自行设置 |

在首页「编辑手柄键位」中修改，保存到当前游戏。可选「不映射」。右摇杆可映射为方向键或触控滑动。原始手柄事件仍会到达前台应用，游戏若也原生处理手柄可能发生重复操作。目前手柄映射仅适配蓝牙标准 DualSense（054C:0CE6），请只连接一只。

手机版游戏能否响应键盘尚未实测。先在探索场景试左摇杆移动、回中停步、× 跳跃、□ 交互。若没有反应，可关闭首页的手柄开关，允许悬浮窗后改用屏幕键盘测试同一组键位。两种方式都依赖游戏接受键盘。屏幕键盘的编辑与手柄键位相互独立。

## 可选的调试工具

仅在做输入测试时安装 [独立输入靶场](releases/Receiver-p4.apk)。首页右上角「调试工具」可进入原有 Shizuku 专用测试。要验证手柄模式，可在「游戏配置」中选择「输入靶场」和「键盘」，保存后回首页启动。Android 13 触控仅提供松手回放，14 和 15 未验证，实时触控仅在 Android 16 模拟器验证。

1. 点击「调试工具」→「输入」，允许悬浮窗。
2. 点「打开键盘靶场」，按住 W 查看 DOWN、重复与 UP。点「锁定」后按键可保持，再点同一按键释放。「结束」或前台通知可关闭所有窗口。如果厂商系统弹出打开应用确认，请先完成确认。
3. 「触控靶场 · 松手后回放」会在松开全部手指后重放时序，适合验证触点。点「双点」可查看交错释放。回放期间请勿触屏。Android 16 另有实时入口。旋转屏幕后需重新启动会话。
4. 在「游戏配置」中新增名称和包名，手动选择键盘或触控，保存并选中。自动模式只使用你明确确认过的结果，首次未确认时不启动。回到「输入」页点「启动 · 游戏名」。先通过测试确认目标应用能处理输入。
5. 「编辑键盘」内拖动按钮或调节滑块，选择键码、大小、旋转、样式和触控目标。自定义布局用「复制」添加按键。隐藏的键在编辑器内仍可选。选预设会替换当前草稿，点保存后生效。触控坐标按扣除系统栏后的可用区域归一化。WASD 和方向键共享摇杆。开启拖动摇杆后，实时触控模式使用 S 或下方向键所在位置作为摇杆区域。
6. 配置页下方通过系统文件选择器导出或导入 JSON。导入后先检查包名和模式，点「保存并选中」才会替换同包配置。单个配置最多 2 MB，图片会以缩略图形式保存在本地配置里。没有网络上传功能。

## 开发和测试

[0.4.2 测试记录与限制](docs/LOCAL_042.md) · [0.4.0 验收记录与已知限制](docs/LOCAL_040.md) · [0.3.0 验收记录与已知限制](docs/QUICK_START.md)

本机使用 JDK 21、SDK 37、Gradle 9.8.2、AGP 9.4.1。在本目录执行下列命令。

```powershell
.\gradlew.bat :app:assembleDebug :receiver:assembleDebug :receiver:assembleDebugAndroidTest :app:testDebugUnitTest :app:lintDebug :receiver:lintDebug
```

[架构审查](docs/ENGINE_REVIEW.md) · [P0 权限](docs/ENGINE_P0.md) · [P1 键盘](docs/ENGINE_P1.md) · [P2 触控](docs/ENGINE_P2.md) · [P3 编辑器](docs/ENGINE_P3.md) · [P4 验收及限制](docs/ENGINE_P4.md)

---

## 早期手柄 PoC 归档

以下内容仅用于复现旧手柄实验，对应旧安装包。使用新引擎请按上方步骤操作。
这是面向《星布谷地》的 Android 13+ 手柄适配可行性工程。当前交付为 Phase 0 技术研究和 Phase 1 验证程序。它能展示系统交付到前台窗口的手柄事件，检查 Shizuku Binder 及远端权限，在自有靶区复现触屏事件，采集限时的后台手柄样本。

## 安装与构建

使用 Android 13 或更新的手机。将 `releases/PetitPad-Android-0.1.2-poc-debug.apk` 复制到手机，在文件管理器点选安装，或使用 Android SDK Platform-Tools。

```powershell
adb devices -l
adb install -r .\releases\PetitPad-Android-0.1.2-poc-debug.apk
```

用 Android Studio 打开本目录。使用兼容 AGP 9.4 的 Android Studio、JDK 17–21、Android SDK 37 和 Build Tools 36.0.0。IDE 会创建本机的 `local.properties`。命令行可用 `ANDROID_HOME` 指向 SDK。

```powershell
.\gradlew.bat :app:assembleDebug :app:testDebugUnitTest :app:lintDebug
```

Gradle 输出位于 `app/build/outputs/apk/debug/app-debug.apk`。PoC 包名为 `io.petitpad.poc`，可与现有 Java Android 原型并存。

## Shizuku 激活

1. 从 Shizuku 官网提供的渠道安装管理器。
2. 在手机的开发者选项启用无线调试。在 Shizuku 选择「配对」，回系统「无线调试」用配对码完成配对，再返回 Shizuku 启动服务。设备重启后重新启动服务。
3. 打开 PetitPad「服务与后台」，确认 Binder 已连接并点「请求授权」。非 Root 实验记录服务 UID 2000。另行记录 `INJECT_EVENTS`、`MONITOR_INPUT` 的远端结果。
4. 打开 Shizuku 的授权应用页撤销授权后，回到 PetitPad 检查授权状态。也可停止 Shizuku 观察 Binder 变化。

Shizuku 权限探针和无障碍手势验证使用各自的授权。无障碍服务可从 PetitPad 的「触控」页跳到系统设置启用。对限制侧载应用无障碍的 Android 系统，按设备系统设置提供的流程明示授权。

[Shizuku 官方安装与启动说明](https://shizuku.rikka.app/guide/setup/)

## 手柄映射和触控实验

- **手柄**。先在系统连接 DualSense。逐一操作 Cross/Circle/Square/Triangle、方向键、L1/R1、L2/R2、L3/R3、Create、Options、PS 及两根摇杆。核对归一化数值和 raw key/scan code。USB 与蓝牙分别记录。D-pad 的 X 为左右、Y 为上下，负方向分别为左和上。
- **触控**。启用 PetitPad 的无障碍服务，使靶区完整可见。先用手指试触，然后分别点「单击」「滑动」「长按」「双点」。点按钮后手离屏，等待系统回调及靶区判定。双点需要观察到两点共存和先后释放。
- **后台**。填写设备上实际安装的目标应用包名，点「开始 30 秒实验」，通过最近任务切到目标应用，按键和移动摇杆，再回 PetitPad 检查窗口观察、计数和样本。Android 14+ 可另开一轮选中摇杆采集，期间目标应用可能收不到 joystick 事件。
- **Shizuku 手柄采样**。用 ADB 身份启动并授权 Shizuku。在「服务与后台」点「Shizuku 采样 60 秒」，等界面显示已打开控制器后切到目标应用，移动摇杆并按键。结果显示 UserService UID、累计事件以及各轴实际采样范围。该实验仅匹配蓝牙 Sony DualSense `054C:0CE6`。
- **游戏左摇杆验证**。在魅族 18 Pro 的 3200×1440 探索画面启用无障碍并授权 Shizuku，点「验证游戏左摇杆」，切回游戏。让左摇杆先归中，再推杆并松手。此测试使用当前布局实测的移动区和 Shizuku shell 的系统触控命令，最长 60 秒，离开游戏窗口后结束。右摇杆和动作按钮仍待适配。

日志使用 `adb logcat -v threadtime -s PetitPad PetitPadTouch`。记录系统版本、系统构建号、控制器连接方式、游戏包名和版本，以及每个用例的实测结论。

[Windows 技术分析](docs/TECHNICAL_ANALYSIS.md) · [Android 输入研究](docs/ANDROID_INPUT_RESEARCH.md) · [兼容性](docs/COMPATIBILITY.md) · [PoC 测试报告](docs/POC_TEST_REPORT.md)

