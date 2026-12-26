# PetitPad 本地接口

沿用本机 HTTP 服务的 Host 和 Origin 检查。仅接受 JSON 对象。一般请求上限 64 KiB，WAV 导入接口上限 1,600,000 字节。错误返回 error。成功入队不等于硬件确认。接口不接受任意 PID、文件路径、HID 字节、音频设备 ID 或进程名称。

|方法与路径|请求和用途|
|---|---|
|GET /api/feedback|完整配置、样本索引和状态|
|GET /api/feedback/state|usb、pid、foreground、capturing、endpoint、verified、output、voices、processingMs、gait、period、impulses、queue、dropped、hidErrors、errors、log、波形和频谱|
|POST /api/feedback/save|config 为部分或完整配置，当前版本 3，兼容 1 和 2 的旧配置，校验后原子替换|
|POST /api/feedback/vision_icon|phase 为 cast / wait / reel，rect 为客户区归一化左上右下坐标，values 为 384 个 0–255 灰度整数。清除时只传 phase 与 clear=true|
|POST /api/feedback/reset|恢复触觉默认，保留样本与原键位|
|POST /api/feedback/import|data 为裸 Base64 WAV，返回 wav 哈希，用作效果的 wav 字段并将 wave 设为 wav|
|POST /api/feedback/wave 或 preview|id 为效果名。前者仅离线生成左右波形，后者预览已存效果|
|POST /api/feedback/rumble|可选 strength、duration（秒），按当前执行器模式转换|
|POST /api/feedback/motorLeft 或 motorRight|XInput、Switch Pro 和 USB Switch 2 Pro 单独测试左或右握把，默认 strength 为 0.32、duration 为 0.5 秒，遵守握把开关与通道强度|
|POST /api/feedback/l2 或 r2|按各侧设置测试两秒，需要总扳机开关及对应轨道|
|POST /api/feedback/ch3、ch4、verify|逐侧试播后人工确认当前校验键|
|POST /api/feedback/cut、stop、resume|清除当前效果、紧急停止并锁定、解除锁定|
|POST /api/feedback/record|延迟 6 秒录制 2 秒，未标注前只在进程内保留最近片段|
|POST /api/feedback/label|event 为素材 ID，positive 为布尔值|
|POST /api/feedback/remove、export|前者按 key 删除本地标注，后者写入本机 ZIP 并返回 path|

## 震动控制字段

`deviceKind` 为 `xinput` 时，`config.xinputStart` 控制马达起振比例，范围 0–0.40，默认 0.12。`config.xinputCurve` 取 `auto`（默认）、`linear` 或 `boost`。状态中的 `xinputBoost` 表示弱震增强是否生效。保存默认值时省略相应字段以兼容旧版。

设备键有效时可通过 xinputProfiles 保存 xinputStart、xinputCurve、xinputSeparate 和 xinputRight。只有槽位信息时回退到通用配置。同键手柄共用同一份设置。

config.fishingVision 控制画面辅助。状态 fishingVision 给出校准阶段 stages、active、status、confidence、fps 和 elapsedMs。图标单独保存在本地，校准接口不接收图片路径或完整截图。

两代 Nintendo 设备分别上报 `switch_pro` 和 `switch2_pro`。它们通过 HID 输出，`supportsHd` 仅表示是否支持四声道音频触觉，不能用来判断 Nintendo HD Rumble 能力。`motorError` 显示最近一次写入失败提示，成功写入非零震动或重连后清除。

`tuning` 为内置波形版本，当前值为 2。载入缺少此字段的设置时，匹配旧版默认波形的项目自动升级。自定义波形、动作开关、强度和扳机路由保留。客户端应读取当前配置后按需提交更改。上钩默认使用 Impact，旧的 Interaction 路由也可读取。旧程序可能拒绝包含新增字段的设置，回退前应退出程序并保留新版配置副本。

支持部分更新。布尔值 `grips`、`triggers` 和 `jump` 分别控制握把、扳机和跳跃两阶段。覆盖总开关时保留子项。`outputs` 的 `left`、`right`、`l2`、`r2` 各有布尔值 `enabled` 和 0–1 的 `gain`。每个 `effects` 项新增 0–1 的 `gain`。缺省的通道均开启，新增增益均为 1。新配置默认开启自动反馈，扳机和画面辅助默认关闭。

关闭脚步与跳跃、将 R2 调到 60% 的请求体如下。

```json
{"config":{"jump":false,"effects":{"SlowWalk":{"enabled":false},"Walk":{"enabled":false},"Run":{"enabled":false}},"outputs":{"r2":{"gain":0.6}}}}
```

保存会清空播放队列。自动触发遵守动作开关、总开关和物理通道。抛竿、咬钩、收线跳过逻辑轨道限制。旧环境开关和背景增益不再产生输出。手动素材预览绕过自动条件，保留通道控制。动作识别与播放状态分开，静音时仍可检测并进入下一阶段。

stats 数组依次为待取帧数、采集不足块数、采集溢出包数、最近实取帧数和渲染队列见空次数。full 是渲染空间不足次数。gait 的 0/1/2/3 表示未定、慢走、普通、奔跑。period 为毫秒估计值。impulses 是声音冲击计数，不是游戏步数。log 中 confidence 为相似度。

原 /api/rumble 保留。旧 /api/haptics 配置及 events 字典保留兼容，不作为新系统的真值来源。新配置位于 %LOCALAPPDATA%/PetitPad/feedback/settings.json，未写入时从 assets/haptics 初始化。支持旧文件缺少字段，拒绝未知版本和非法值。无法解析时恢复默认需显式操作并另存 settings.backup.json。
