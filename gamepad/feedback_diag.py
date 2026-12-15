"""One-click vibration diagnostics and privacy-safe report generator.

Strictly excludes raw audio, personal file paths, device serial numbers,
hardware audio endpoint IDs, and usernames from all generated reports.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import sys
import time

from . import __version__
from .feedback_audio import DLL, windows_audio_capabilities
from .feedback_config import action_gain, output_gain


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def count_other_petitpad_processes() -> int:
    """Count other running PetitPad*.exe instances without reading paths or memory."""
    if sys.platform != "win32":
        return 0
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32NextW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        invalid = ctypes.c_void_p(-1).value
        if snap in (None, 0, invalid):
            return 0
        try:
            me = os.getpid()
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            other = 0
            if k32.Process32FirstW(snap, ctypes.byref(entry)):
                while True:
                    exe = (entry.szExeFile or "").lower()
                    if entry.th32ProcessID != me and exe.startswith("petitpad") and exe.endswith(".exe"):
                        other += 1
                    if not k32.Process32NextW(snap, ctypes.byref(entry)):
                        break
            return other
        finally:
            k32.CloseHandle(snap)
    except (AttributeError, OSError):
        return 0


def run_diagnostics(
    service,
    daemon_snap: dict | None = None,
    *,
    os_caps: dict | None = None,
    other_instances: int | None = None,
) -> dict:
    """Run all 12 vibration diagnostic checks and return structured Chinese guidance."""
    snap = daemon_snap if isinstance(daemon_snap, dict) else {}
    state = service.state(full=True)
    cfg = state.get("config") or {}
    caps = state.get("capabilities") or {}
    win = os_caps if isinstance(os_caps, dict) else (state.get("osAudio") or windows_audio_capabilities())
    others = count_other_petitpad_processes() if other_instances is None else int(other_instances)

    checks: list[dict] = []
    why: list[str] = []
    working: list[str] = []
    limited: list[str] = []
    recs: list[str] = []

    def add_check(cid: str, label: str, status: str, detail: str) -> None:
        checks.append({"id": cid, "label": label, "status": status, "detail": detail})

    # 1. Windows version & process loopback capability
    loopback_ok = bool(win.get("processLoopbackSupported", False))
    os_label = str(win.get("osName") or win.get("platform") or "未知系统")
    if loopback_ok:
        add_check("windows", "系统版本与进程采音", "ok", f"{os_label} · 支持进程树回环采音")
        working.append("游戏进程音频识别（砍树、采矿、跳跃落地、鱼上钩）")
    else:
        add_check("windows", "系统版本与进程采音", "warn", f"{os_label} · 不支持 WASAPI 进程回环采音（需 Windows 11 或 Win10 20348+）")
        limited.append("音频精准识别（砍树命中/采矿命中/精确落地/鱼上钩）受当前 Windows 版本限制")
        if cfg.get("mode") in ("audio", "event") or not cfg.get("allowFallback", True):
            why.append("当前 Windows 版本不支持进程回环采音，且未启用智能备用震动")
            recs.append("请将驱动模式设为「智能自动模式」并开启「允许使用备用震动」")
        else:
            working.append("手柄动作备用震动（走路、奔跑、起跳、工具挥动、拾取、建造）")

    # 2. Controller input status
    dev = snap.get("device") if isinstance(snap.get("device"), dict) else None
    dev_connected = bool(state.get("usb") or (dev and dev.get("connected")))
    data_ok = bool(snap.get("data_ok", True)) if dev else bool(state.get("usb"))
    dev_name = str(state.get("deviceName") or (dev.get("name") if dev else "") or "未连接")
    if not dev_connected:
        add_check("input", "手柄输入状态", "error", "未检测到已连接的手柄")
        why.append("当前未检测到手柄连接")
        recs.append("请插好 USB 数据线或重新配对手柄，再点击「刷新设备」")
    elif not data_ok:
        add_check("input", "手柄输入状态", "warn", f"{dev_name} 已连接但暂未收到有效输入帧")
        recs.append("请按一下手柄任意按键，若仍无反应请重新插拔或切换连接模式")
    else:
        add_check("input", "手柄输入状态", "ok", f"{dev_name} 输入正常")
        working.append("手柄按键与摇杆映射")

    # 3. Controller vibration protocol & capabilities
    rumble_ok = bool(state.get("usb") and caps.get("rumbleSupported", True))
    protocol = str(caps.get("outputProtocol") or state.get("format") or "未就绪")
    if not dev_connected:
        add_check("protocol", "手柄震动输出协议", "error", "无可用输出设备")
    elif rumble_ok:
        hw_tag = "（已实机验证）" if caps.get("hardwareVerified") else "（标准协议支持）"
        add_check("protocol", "手柄震动输出协议", "ok", f"{protocol}{hw_tag}")
        working.append(f"握把震动输出（{protocol}）")
        if caps.get("adaptiveTriggers"):
            working.append("自适应扳机（可在震动控制页自主开启）")
        else:
            limited.append("自适应扳机（仅 DualSense / DualSense Edge 支持）")
        if not caps.get("hdHaptics"):
            limited.append("4 声道高清音频触觉（仅 USB 有线 DualSense 支持，当前自动使用双马达/握把震动）")
    else:
        hint = str(caps.get("hint") or "当前手柄协议仅支持输入，不支持震动输出")
        add_check("protocol", "手柄震动输出协议", "error", f"{protocol} · {hint}")
        why.append(hint)
        recs.append(str(caps.get("requiredConnection") or "请将手柄切换至 PC / XInput 模式或使用 USB 连接"))

    # 4. Auto feedback toggle & emergency stop
    paused = bool(state.get("paused"))
    auto_on = bool(cfg.get("enabled", False))
    if paused:
        add_check("auto", "自动触觉反馈开关", "error", "用户已点击「停止全部」（紧急停止中）")
        why.append("触觉引擎处于紧急停止状态")
        recs.append("请点击右上角「恢复反馈」按钮解除停止状态")
    elif not auto_on:
        add_check("auto", "自动触觉反馈开关", "error", "自动触觉反馈已关闭（手动测试可用，但进入游戏不会自动震动）")
        why.append("「自动触觉反馈」总开关当前处于关闭状态")
        recs.append("请在「震动控制」页打开「自动触觉反馈」并点击「保存设置」")
    else:
        add_check("auto", "自动触觉反馈开关", "ok", "已开启")

    # 5. Grip master & L/R intensity
    gain = float(cfg.get("gain", 0.0))
    grips_on = bool(cfg.get("grips", True))
    lg = output_gain(cfg, "left") if "outputs" in cfg else 0.0
    rg = output_gain(cfg, "right") if "outputs" in cfg else 0.0
    if gain <= 0:
        add_check("grips", "握把强度与开关", "error", "全局强度为 0%")
        why.append("全局震动强度已设为 0%")
        recs.append("请将「全局强度」调高至 40%–70%")
    elif not grips_on or (lg <= 0 and rg <= 0):
        add_check("grips", "握把强度与开关", "warn", "握把震动已关闭或左右强度均为 0%")
        if not cfg.get("triggers", False):
            why.append("握把震动和自适应扳机均已静音，无有效输出通道")
            recs.append("请开启「握把震动」并确认左/右握把强度大于 0%")
        else:
            limited.append("握把震动已关闭（当前仅保留自适应扳机）")
    else:
        add_check(
            "grips",
            "握把强度与开关",
            "ok",
            f"全局 {round(gain * 100)}% · 左握把 {round(lg * 100)}% · 右握把 {round(rg * 100)}%",
        )

    # 6. Action & track switches
    effects = cfg.get("effects", {})
    main_ids = ("Footstep", "JumpTakeoff", "Landing", "TreeChop", "MiningHit", "FishingBite", "FishingPull")
    enabled_actions = [effects[k]["name"] for k in main_ids if k in effects and action_gain(cfg, effects[k]) > 0]
    muted_actions = [effects[k]["name"] for k in main_ids if k in effects and action_gain(cfg, effects[k]) <= 0]
    if not enabled_actions:
        add_check("actions", "动作与分轨开关", "error", "所有核心动作震动均已关闭或所属分轨已静音")
        why.append("所有核心动作震动均处于关闭/静音状态")
        recs.append("请在「震动控制」页开启需要的动作开关，并在「设备与反馈」检查分轨未被静音")
    elif muted_actions:
        add_check("actions", "动作与分轨开关", "ok", f"已启用 {len(enabled_actions)} 项，已关闭：{'、'.join(muted_actions)}")
    else:
        add_check("actions", "动作与分轨开关", "ok", f"全部 {len(enabled_actions)} 项核心动作已启用")

    # 7. Game process detection
    game_running = bool(state.get("gameRunning") or snap.get("game_running") or state.get("pid"))
    pid = int(state.get("pid") or snap.get("game_pid") or 0)
    pid_reason = str(state.get("pidReason") or snap.get("game_pid_reason") or "")
    uipi_blocked = bool(snap.get("uipi_blocked", False))
    if not game_running:
        add_check("game", "游戏进程识别", "warn", "未检测到运行中的《星布谷地》(PetitPlanet.exe)")
        why.append("游戏尚未启动（启动并切回游戏窗口后自动开始震动）")
        recs.append("请启动《星布谷地》并切入游戏画面")
    elif not pid:
        reason_text = (
            "游戏以管理员权限运行而 PetitPad 为普通权限，无法读取进程音频"
            if (uipi_blocked or pid_reason == "access_denied")
            else "已找到游戏窗口但暂无法验证进程 PID"
        )
        add_check("game", "游戏进程识别", "warn", reason_text)
        if not state.get("usingFallback"):
            why.append(reason_text)
        if uipi_blocked or pid_reason == "access_denied":
            recs.append("请右键以「管理员身份运行」PetitPad 管理员版，以恢复游戏音频识别与键鼠映射")
    else:
        add_check("game", "游戏进程识别", "ok", f"已验证游戏进程（PID {pid}）")

    # 8. Game foreground status
    fg = bool(state.get("foreground") or snap.get("foreground"))
    pause_unfocused = bool(cfg.get("pause", True))
    if not game_running:
        add_check("foreground", "游戏前台状态", "warn", "等待游戏启动")
    elif fg:
        add_check("foreground", "游戏前台状态", "ok", "游戏位于前台")
    elif pause_unfocused:
        add_check("foreground", "游戏前台状态", "warn", "游戏当前不在前台（已开启「失焦时暂停」，切回游戏后自动恢复）")
        why.append("当前你在浏览器工作台而非游戏窗口中，切回游戏画面后震动会自动激活")
    else:
        add_check("foreground", "游戏前台状态", "ok", "游戏在后台（已关闭失焦暂停，仍保持响应）")

    # 9. Audio capture & active driver status
    active_driver = str(state.get("activeDriver") or cfg.get("mode") or "smart")
    using_fallback = bool(state.get("usingFallback", False))
    capturing = bool(state.get("capturing", False))
    audio_silent = bool(state.get("audioSilent", False))
    cap_text = str(state.get("capture") or "")
    if active_driver == "controller" and not using_fallback:
        add_check("capture", "游戏音频采集与驱动", "ok", "当前为手动选择的「手柄动作驱动」模式（不依赖进程采音）")
    elif using_fallback:
        fb_reason = str(state.get("fallbackReason") or cap_text or "音频不可用")
        add_check("capture", "游戏音频采集与驱动", "warn", f"正在使用手柄动作备用震动（原因：{fb_reason}）")
        limited.append(f"音频识别暂不可用（{fb_reason}），已自动降级为手柄动作备用震动")
    elif capturing and audio_silent:
        add_check("capture", "游戏音频采集与驱动", "ok", "进程采音正常，当前游戏音频暂时静音（保持音频模式）")
    elif capturing:
        add_check("capture", "游戏音频采集与驱动", "ok", f"正在采集游戏进程音频（驱动：{active_driver}）")
    elif game_running and auto_on and not paused and (fg or not pause_unfocused):
        add_check("capture", "游戏音频采集与驱动", "error", cap_text or "游戏音频采集未成功启动")
        why.append(f"音频采集未就绪：{cap_text or '未知原因'}")
        recs.append("可将驱动模式设为「智能自动模式」并开启「允许使用备用震动」，避免无震动")
    else:
        add_check("capture", "游戏音频采集与驱动", "ok", cap_text or "待命（游戏进入前台后自动启动）")

    # 10. Native PetitAudio.dll status
    dll_loaded = bool(state.get("dllLoaded", False))
    dll_error = str(state.get("dllError") or "")
    if dll_loaded:
        add_check("dll", "原生音频模块 (PetitAudio.dll)", "ok", "已正常加载")
    else:
        exists_note = "文件存在但加载失败" if DLL.is_file() else "未找到组件文件"
        add_check("dll", "原生音频模块 (PetitAudio.dll)", "error", f"{exists_note}：{dll_error or '请检查杀毒软件是否误删'}")
        limited.append("高清波形合成与游戏进程音频识别不可用（已启用纯 Python 安全兜底）")
        recs.append("请确认杀毒软件未拦截 PetitPad，并从官方 GitHub Releases 重新下载完整 EXE")

    # 11. Historical vibration write errors
    hid_errors = int(state.get("hidErrors", 0) or 0)
    motor_err = str(state.get("motorError") or "")
    last_write_err = str(state.get("lastWriteError") or "")
    if motor_err or hid_errors > 0:
        detail = motor_err or last_write_err or f"累计写入失败 {hid_errors} 次"
        add_check("write_errors", "历史震动写入状态", "warn" if rumble_ok else "error", f"{detail}（累计 {hid_errors} 次）")
        if not rumble_ok or motor_err:
            why.append(f"震动写入曾出现错误：{detail}")
            recs.append("请检查 USB 线材/蓝牙稳定性，或确认手柄电量充足、未被其他手柄软件独占")
    else:
        add_check("write_errors", "历史震动写入状态", "ok", "无写入错误记录")

    # 12. Duplicate / legacy PetitPad processes
    if others > 0:
        add_check("duplicates", "旧版/重复进程检测", "warn", f"检测到另外 {others} 个 PetitPad 进程正在运行，可能抢占手柄或音频")
        why.append(f"后台存在 {others} 个重复或旧版 PetitPad 进程")
        recs.append("请先在系统托盘或任务管理器中关闭全部旧版 PetitPad，再仅运行当前新版")
    else:
        add_check("duplicates", "旧版/重复进程检测", "ok", "仅运行当前单个实例")

    # 13. XInput slot, VID/PID, virtual controller suspicion & XInputSetState return code
    vid_str = str(state.get("vid") or caps.get("vid") or "未知")
    pid_str = str(state.get("pidHex") or caps.get("pid") or "未知")
    xslot = state.get("xinputSlot")
    xslot_str = f"槽位 {xslot + 1} (index {xslot})" if isinstance(xslot, int) else "非 XInput"
    xset_code = state.get("xinputSetCode")
    if xset_code is None:
        xset_str = "尚未写入"
    elif xset_code == 0:
        xset_str = "0 (ERROR_SUCCESS，注意：仅表示系统下发成功，不代表实体马达必然起振)"
    else:
        xset_str = f"失败 (错误码 {xset_code})"
    target_m = state.get("targetMotors") or [0.0, 0.0]
    written_m = state.get("writtenMotors") or [0.0, 0.0]
    active_preset = str(state.get("activeDevicePreset") or cfg.get("devicePreset") or "auto")
    preset_src = "手动指定" if state.get("devicePresetSource") == "manual" else "自动识别"
    suspected_virtual = bool(state.get("suspectedVirtual", False))

    if suspected_virtual:
        add_check(
            "xinput_slot",
            "XInput 槽位与虚拟手柄检测",
            "warn",
            f"{xslot_str} · VID/PID={vid_str}/{pid_str} · 该槽位尚未产生按键活动，可能被 Steam/reWASD 虚拟手柄占用",
        )
        why.append("当前选中的 XInput 槽位尚未检测到真实按键活动，可能是虚拟手柄占位")
        recs.append("请按一下实体手柄按键，或在「设备诊断」中手动切换到真实手柄所在的 XInput 槽位")
    elif isinstance(xslot, int):
        status_x = "error" if (xset_code not in (None, 0)) else "ok"
        add_check(
            "xinput_slot",
            "XInput 槽位与写入回报",
            status_x,
            f"{xslot_str} · VID/PID={vid_str}/{pid_str} · 预设={active_preset}({preset_src}) · XInputSetState={xset_str}",
        )
        if xset_code not in (None, 0):
            why.append(f"XInputSetState 返回失败（错误码 {xset_code}），系统未能将震动送达手柄")
            recs.append("请确认手柄未断开、处于 PC/XInput 模式，并尝试插到电脑主板后置 USB 口")
    else:
        add_check("xinput_slot", "设备标识与预设", "ok", f"VID/PID={vid_str}/{pid_str} · 预设={active_preset}({preset_src})")

    # 14. Motor startup threshold & physical spin reminder (especially for BETOP Kunpeng 50)
    betop_cfg = cfg.get("betop") or {}
    betop_active = bool(state.get("betopActive", False) or active_preset == "betop_kunpeng_50")
    min_start = min(float(betop_cfg.get("minStartLeft", 0.18)), float(betop_cfg.get("minStartRight", 0.18))) if betop_active else float(cfg.get("xinputStart", 0.12))
    if state.get("deviceKind") == "xinput":
        if min_start < 0.14:
            add_check(
                "motor_start",
                "马达起振阈值评估",
                "warn",
                f"当前最低起振强度 {round(min_start * 100)}% 偏低，传统偏心马达可能无法在弱动作下起振",
            )
            recs.append("建议使用「校准马达起振强度」(5%→40%) 测出真实起振点；北通鲲鹏 50 建议开启专用预设（推荐起振 18%–22%）")
        else:
            add_check(
                "motor_start",
                "马达起振阈值评估",
                "ok",
                f"当前起振下限 {round(min_start * 100)}% · 目标 L/R={round(target_m[0] * 100)}%/{round(target_m[1] * 100)}% · 最近写入 L/R={round(written_m[0] * 100)}%/{round(written_m[1] * 100)}%",
            )
        if betop_active or "北通" in dev_name or "kunpeng" in dev_name.lower() or "鲲鹏" in dev_name:
            recs.append("北通鲲鹏 50 用户请确认手柄 2 英寸智控屏或「北通游戏厅」中未将机身震动设为 0（关闭）")
    else:
        add_check("motor_start", "马达起振阈值评估", "ok", "当前非 XInput 双马达通道，无需起振阈值补偿")

    if not recs:
        recs.append("当前配置与状态正常。切回《星布谷地》画面移动或挥动工具即可体验震动。")

    if not why:
        if game_running and fg and auto_on and not paused and rumble_ok:
            summary = "软件震动链路已就绪（具体实体手感请通过左右测试/起振校准在实体手柄上确认）。"
        else:
            summary = "基础震动通道就绪，按下方提示操作即可在游戏中体验震动。"
    else:
        summary = "检测到影响游戏震动的问题：" + "；".join(why[:2]) + "。"

    last_int = state.get("lastInterrupt")
    last_int_text = (
        f"{last_int.get('reason', '')} ({last_int.get('detail', '')})"
        if isinstance(last_int, dict) else "无"
    )
    last_act_text = (
        f"{state.get('lastAction')} ({state.get('lastActionSource')})"
        if state.get("lastAction") else "暂无"
    )

    # Build privacy-safe copyable diagnostic report (no paths, serials, audio, endpoint IDs).
    lines = [
        f"=== PetitPad V{__version__} 手柄震动诊断报告 ===",
        f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"结论: {summary}",
        f"系统: {os_label} | 进程回环支持: {'是' if loopback_ok else '否'} | 权限: {'管理员' if snap.get('is_admin') else '普通'}",
        f"手柄: {dev_name} | VID/PID: {vid_str}/{pid_str} | 协议: {protocol} | 槽位: {xslot_str}",
        f"预设: {active_preset} ({preset_src}) | 疑似虚拟手柄: {'是' if suspected_virtual else '否'} | 震动就绪: {'是' if rumble_ok else '否'}",
        f"马达遥测: 目标 L/R={round(target_m[0] * 100)}%/{round(target_m[1] * 100)}% | 最近成功写入 L/R={round(written_m[0] * 100)}%/{round(written_m[1] * 100)}% | XInputSetState={xset_str}",
        f"配置: 自动反馈={'开' if auto_on else '关'} | 模式={cfg.get('mode')} | 实际驱动={active_driver} | 备用震动={'是' if using_fallback else '否'}",
        f"强度: 全局={round(gain * 100)}% | 握把={'开' if grips_on else '关'}(L:{round(lg * 100)}%/R:{round(rg * 100)}%) | 扳机={'开' if cfg.get('triggers') else '关'}",
        f"游戏: 运行={'是' if game_running else '否'} | 前台={'是' if fg else '否'} | PID={'已验证' if pid else '未验证(' + (pid_reason or 'none') + ')'}",
        f"最近动作: {last_act_text} | 最近中断: {last_int_text}",
        f"状态码: {state.get('statusCode', '')} ({state.get('statusLabel', '')}) | 写入错误={hid_errors} | 重试/卡顿={state.get('stalls', 0)}",
        "",
        "[逐项检查]",
    ]
    icon_map = {"ok": "OK", "warn": "WARN", "error": "FAIL"}
    for item in checks:
        lines.append(f"- [{icon_map.get(item['status'], '?')}] {item['label']}: {item['detail']}")
    if why:
        lines.append("")
        lines.append("[当前无法震动/受限原因]")
        for item in why:
            lines.append(f"- {item}")
    if recs:
        lines.append("")
        lines.append("[建议解决方法]")
        for idx, item in enumerate(recs, 1):
            lines.append(f"{idx}. {item}")

    return {
        "ok": len(why) == 0,
        "summary": summary,
        "whyNoVibration": why,
        "workingFeatures": working,
        "limitedFeatures": limited,
        "recommendations": recs,
        "checks": checks,
        "telemetry": {
            "deviceName": dev_name,
            "protocol": protocol,
            "vid": vid_str,
            "pid": pid_str,
            "xinputSlot": xslot,
            "activeDevicePreset": active_preset,
            "devicePresetSource": preset_src,
            "targetMotors": target_m,
            "writtenMotors": written_m,
            "xinputSetCode": xset_code,
            "writeErrors": hid_errors,
            "suspectedVirtual": suspected_virtual,
            "lastAction": last_act_text,
            "lastInterrupt": last_int_text,
        },
        "reportText": "\n".join(lines),
    }
