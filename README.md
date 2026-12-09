# PetitPad · 《星布谷地》多协议原生手柄适配工作台

> **仓库**：`Petit_Planet_DualSense_Controller`  
> 《星布谷地》（*Petit Planet*）多协议原生手柄适配工作台（Windows EXE + Android APK）：USB/蓝牙直连 DualSense（含触控板四向手势与分半鼠标双模）、Xbox/国产手柄与 Switch Pro，内置 24 项全键位与 `LB/L1` 组合键防误触录制。

---

## 界面预览

| DualSense（原生 HID + 触控板双模） | Xbox / 国产手柄（自动归类） | Nintendo Switch Pro |
| :---: | :---: | :---: |
| ![DualSense](ui/preview-dualsense.png) | ![Xbox](ui/preview-xbox.png) | ![Switch Pro](ui/preview-switch.png) |

---

## 核心特性

- **Muse 风格纯白三栏工作台 + Steam 风格技术线稿**：统一渲染 DualSense、Xbox、Switch Pro 三套实时交互式线稿控制器，支持点击按键预览、摇杆死区圆环遥测、扳机进度条与震动测试。
- **多协议免驱动直连（免 Steam / 免 DS4Windows）**：
  - **Windows**：XInput 1.4 + 原生 HID（`hid.dll` / `setupapi.dll` 直接解析 USB / 蓝牙 DualSense `0x01`/`0x31`、DualShock 4 `0x01`/`0x11`、Switch Pro `0x30`/`0x3F` 报文，实时读取触控板与电量）+ WinMM 回退。
  - **Android**：系统原生 `InputDevice` / `KeyEvent` / `MotionEvent`（蓝牙与 OTG USB 手柄 + Android 12+ DualSense 触控板）+ 免 Root `AccessibilityService` 屏幕触控手势映射。
- **国产手柄精准识别并归入 Xbox 布局**：
  - 自动识别 **飞智 Flydigi**（含冰原狼 Direwolf / 黑武士 Vader / 八爪鱼 Apex / 沙漠狐）、**北通 BETOP**（阿修罗 / 宙斯 / 鲲鹏）、**盖世小鸡 GameSir**、**八位堂 8BitDo**、**墨将 BIGBIG WON**、**谷粒 GuliKit**、**雷神 Machenike**、**魔派 Mobapad**、**易速马 EasySMX** 等国产品牌，保留真实品牌/型号显示并统一归入 Xbox 按键布局。
- **《星布谷地》全部 24 项操作自动分配 + 组合键防误触 + 可视化改键**：
  - 支持单键与双键组合（例如按住 `LB/L1` 再按十字键与单独按十字键触发不同功能）；修饰键短按在松开时单独生效，参与组合后自动屏蔽，先松修饰键也不误触单键。
  - 在右侧功能列表点击任意操作，直接在实体手柄上按下单键或组合键即可完成改键并持久化保存（Windows 存于 `.exe` 同目录 `bindings.json`，Android 存于 `SharedPreferences`）。
- **DualSense 触控板双模式（物理按下触控板一键切换）**：
  - **快捷手势模式（默认，对马岛之魂风格）**：上滑地图（M）、下滑相机（C）、左滑络米足迹（L）、右滑备忘录（J），四个方向均可在界面自定义更换。
  - **分半鼠标模式**：单指滑动平滑控制指针、轻点左半 = 鼠标左键、轻点右半 = 鼠标右键，再按一次触控板切回快捷手势模式。

---

## 默认键位总览（《星布谷地》24 项键鼠操作 + 滚轮/光标扩展）

- **左摇杆**：移动（`W / A / S / D`） · **右摇杆**：视角移动

| 分组 | 游戏功能 | 原键鼠 | 触发方式 | 默认按键（Xbox / PS） |
| --- | --- | --- | --- | --- |
| 基础操作 | 使用手持工具 | 鼠标左键 | 按住 | `RT` / `R2` |
| 基础操作 | 冲刺 / 取消冲刺 | 鼠标右键 | 点按 | `LB` / `L1` |
| 基础操作 | 交互 / 拾取 | `F` | 按住 | `A` / `×` |
| 基础操作 | 确认点击 | 鼠标左键 | 点按 | `A` / `×` |
| 基础操作 | 翻越 / 跳跃 | `Space` | 按住 | `A` / `×` |
| 基础操作 | 关闭当前界面 | `Esc` | 点按 | `B` / `○` |
| 基础操作 | 慢走 | `LeftCtrl` | 按住 | `LS` / `L3` |
| 基础操作 | 便携餐食 | `Z` | 点按 | `↓` |
| 基础操作 | 显示鼠标 | `Alt` | 按住 | `RS` / `R3` |
| 基础操作 | 快速收起工具 | `R` | 点按 | 短按 `Back` / `Share` |
| 基础操作 | 滚轮上 / 下 | 滚轮 | 按住 | `RB + ↑/←` / `R1 + ↑/←`（下滚用 `↓/→`） |
| 菜单快捷键 | 工具环 | `Tab` | 按住 | `LT` / `L2` |
| 菜单快捷键 | 背包 | `E` | 点按 | `X` / `□` |
| 菜单快捷键 | 手机 | `Esc` | 点按 | `Menu` / `Options` |
| 菜单快捷键 | 地图 | `M` | 点按 | `↑`（或触控板上滑） |
| 菜单快捷键 | 相机 | `C` | 点按 | `→`（或触控板下滑） |
| 菜单快捷键 | 表情动作 | `Q` | 点按 | `←` |
| 菜单快捷键 | 星湾 | `X` | 点按 | `LB + ↑` / `L1 + ↑` |
| 菜单快捷键 | 生活指南 | `G` | 点按 | `LB + ↓` / `L1 + ↓` |
| 菜单快捷键 | 络米足迹 | `L` | 点按 | `LB + ←` / `L1 + ←`（或触控板左滑） |
| 菜单快捷键 | 备忘录 | `J` | 点按 | `LB + →` / `L1 + →`（或触控板右滑） |
| 菜单快捷键 | 聊天打字 | `Enter` | 点按 | `LB + Y` / `L1 + △` |
| 光标导航 | 上 / 下 / 左 / 右 | `↑/↓/←/→` | 按住 | `Back + 十字键` / `Share + 十字键` |

**A 键合并确认语义**：按用户决定，`A` / `×` 一次按下同时发 `F`（交互 / 拾取）、`Space`（翻越 / 跳跃）与鼠标左键点击（菜单确认）。「确认点击」与「使用手持工具」都输出鼠标左键，因此装备鱼竿时按 A 与按 `RT` / `R2` 都会抛竿；这是把确认点击绑回 A 的必然结果。若之后要彻底分开，可在界面把「确认点击」改绑到别的键。

**震动功能已移除**：情境触觉反馈（跳跃、跑步、钓鱼、捕虫）与自适应扳机震动已从主循环停用，运行时不会发送任何震动或扳机效果。界面上的手动「震动测试」按钮是设备连通性诊断（初版即有），与自动反馈无关。

---

## 下载与安装

前往本仓库的 [**Releases 页面**](https://github.com/chixialiangkong/Petit_Planet_DualSense_Controller/releases) 下载成品安装包：

### Windows 独立版（`PetitPad.exe`）

1. 下载并直接双击 `PetitPad.exe`；
2. 程序内置 UAC 管理员清单（`requireAdministrator`），可确保向 HoYoPlay 管理员权限启动的 `PetitPlanet.exe` 正常送达键鼠输入（无 Windows UIPI 拦截）；
3. 自动以 Edge / Chrome 无边框应用窗口打开工作台，无黑框控制台；按 `F8` 可随时暂停/恢复映射，左侧栏底部电源按钮可一键退出后台服务。

### Android 原生版（`PetitPad-android.apk`）

1. 支持 Android 8.0+（API 26+），直接安装或通过 ADB 安装：`adb install -r PetitPad-android.apk`；
2. 通过蓝牙或 OTG USB 连接手柄后打开 **PetitPad** 自动识别；
3. 按界面顶部提示前往系统「无障碍」设置开启 **PetitPad 手柄映射** 服务，即可免 Root 映射到游戏触控。

---

## 从源码运行与构建

### 源码运行（Windows + Python 3.10+）

```powershell
# 推荐：管理员模式启动并自动打开工作台
python -m gamepad --admin --open

# 运行单元测试与字节码检查
python tests\test_gamepad.py
python -m compileall -q gamepad tests
```

### 打包 Windows `.exe`（PyInstaller）

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1
```

### 打包签名 Android `.apk`（Android SDK + JDK 17/21）

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_apk.ps1
```

---

## 目录结构

```text
├── gamepad/                     # Windows 核心引擎（多协议发现、HID、组合键、触控板、本地服务）
│   ├── model.py                 # 按键枚举、触控板与设备数据结构
│   ├── profiles.py              # 三套主布局 + 国产手柄品牌/型号自动识别（归属 Xbox）
│   ├── bindings.py              # 《星布谷地》20 项动作档案、防误触组合键解析与 JSON 持久化
│   ├── touchpad.py              # DualSense 触控板四向手势 / 分半鼠标双模引擎
│   ├── hid_native.py            # DualSense / DualShock 4 / Switch Pro 原生 HID 解析
│   ├── devices.py               # XInput + 原生 HID + WinMM 多协议热插拔发现与震动
│   ├── engine.py                # 摇杆死区、曲线灵敏度、扳机阈值与按键边沿
│   ├── sink.py                  # Win32 SendInput 非阻塞键鼠送达（不读写游戏进程）
│   ├── daemon.py                # 120 Hz 守护循环、热插拔与 F8 快捷键
│   ├── ui.py                    # 仅监听 127.0.0.1 的本地状态与改键 API
│   └── __main__.py              # CLI 与独立 EXE 启动入口（单实例检测 + 无边框应用窗口）
├── ui/                          # Muse 风格纯白工作台与三套 Steam 线稿手柄预览图
├── android/                     # Android 原生工程（MainActivity、PadState、无障碍映射服务）
├── scripts/                     # 图标生成、Windows EXE 与 Android APK 一键打包脚本
├── assets/                      # 应用图标资产
├── tests/                       # 单元测试（覆盖协议解析、组合键、触控板与本地 API）
├── petitpad_entry.py            # PyInstaller 独立入口
└── 启动PetitPad(管理员).bat      # Windows 源码一键管理员启动脚本
```

---

## 合规说明

本项目仅通过 Windows 标准 HID / XInput / `SendInput` 与 Android 标准 `InputDevice` / `AccessibilityService.dispatchGesture` 工作，**不修改游戏客户端文件、不注入游戏进程、不绕过任何反作弊或系统权限保护**。
