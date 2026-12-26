# 第三方开源依赖、许可证与分发义务清单

> 与打包资源 `app/src/main/assets/licenses/NOTICE.txt` 保持一致。所有直接引入的依赖均已完成许可证兼容性核查；GPL-3.0 与无许可证参考仓库**未复制任何源码**。

---

## 1. 应用运行时直接依赖（打包进 APK）

| 组件 | 版本 | 来源 | 许可证 | 分发义务 |
|---|---|---|---|---|
| `libadb-android` | `3.1.1` | https://github.com/MuntashirAkon/libadb-android/tree/3.1.1 | Apache-2.0 | 保留版权声明、Apache-2.0 许可文本与 NOTICE（已随 APK 附带 `assets/licenses/Apache.txt` 与 `NOTICE.txt`） |
| `spake2-android` | `2.2.1` | https://github.com/MuntashirAkon/spake2-java/tree/2.2.1 | LGPL-3.0 | 以未修改的独立库形式集成；随包附带 LGPL-3.0 与 GPL-3.0 文本（`assets/licenses/SPAKE2.txt`、`GPL.txt`），并声明允许用户出于调试修改该库之目的进行替换与逆向 |
| `conscrypt-android` | `2.5.3` | https://github.com/google/conscrypt/tree/2.5.3 | Apache-2.0 | 随包附带 `assets/licenses/Conscrypt.txt` 与 `Apache.txt` |
| `bcprov-jdk15to18` (Bouncy Castle) | `1.81` | https://www.bouncycastle.org/ | MIT-like (Bouncy Castle License) | 随包附带 `assets/licenses/BouncyCastle.txt` |
| `dev.rikka.shizuku:api` & `provider` | `13.1.5` | https://github.com/RikkaApps/Shizuku-API | MIT | 随包附带 `assets/licenses/ShizukuAPI.txt` |
| Jetpack Compose / AndroidX Activity / Material3 | BOM `2025.02.00` / `1.10.1` | Google Maven (`androidx.*`) | Apache-2.0 | 随包附带 Apache-2.0 许可文本 |
| Kotlin Standard Library & Coroutines | `2.2.10` | Maven Central | Apache-2.0 | 随包附带 Apache-2.0 许可文本 |

---

## 2. 仅测试阶段依赖（不打包进 Release APK）

| 组件 | 版本 | 许可证 | 用途 |
|---|---|---|---|
| `junit:junit` | `4.13.2` | EPL-1.0 | JVM 单元测试 |
| `org.jetbrains.kotlinx:kotlinx-coroutines-test` | `1.10.1` | Apache-2.0 | `ActivationManager` 协程状态机确定性单测 |
| `org.json:json` | `20240303` | The JSON License | JVM 配置迁移 (`ProfileCodec`) 单测 |

---

## 3. 调研参考但未引入/未复制源码的仓库

- `RikkaApps/Shizuku`（Apache-2.0）：仅参考 mDNS 本机端口占用校验思路，未复制源码。
- `Genymobile/scrcpy`（Apache-2.0）：仅参考多点触控状态机与系统服务反射校验思路，未复制源码。
- `gufarina/tapanchor`（MIT）：仅评估 `EVIOCGRAB` 与 SELinux 风险，未采用。
- `libsdl-org/SDL`（Zlib）：评估后不引入原生 SDL 库，避免 APK 体积与维护成本上升。
- `Shyri/TouchMapper`（GPL-3.0）、`emanuele-f/TouchInjector`（GPL-3.0）、`keymapperorg/KeyMapper`（GPL-3.0）：**GPL 传染风险，严格零代码复制**。
- `king0929zion/Zploy`（无开源许可证）：**无授权许可，严格零代码复制**。
