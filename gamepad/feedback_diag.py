"""One-click vibration diagnostics and privacy-safe report generator.

Strictly excludes raw audio, personal file paths, device serial numbers,
hardware audio endpoint IDs, and usernames from all generated reports.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import re
import sys
import time

from . import __version__
from .feedback_audio import DLL, windows_audio_capabilities
from .feedback_config import action_gain, output_gain


_DIAG_REDACT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # Quoted paths (may include spaces in usernames / folder names)
    (re.compile(r"(['\"])[A-Za-z]:[\\/][^'\"]+\1"), "'<path>'"),
    (re.compile(r"(['\"])\\\\[^'\"]+\1"), "'<path>'"),
    (re.compile(r"(['\"])/(?:Users|home|tmp|var|opt|etc)/[^'\"]+\1"), "'<path>'"),
    # Unquoted Win32 device / UNC / drive paths
    (re.compile(r"\\\\[?.]\\[^\s'\"<>|]+"), "<device-path>"),
    (re.compile(r"\\\\[^\s\\'\"<>|]+\\[^\s'\"<>|]+"), "<path>"),
    (re.compile(r"[A-Za-z]:[\\/][^\s'\"<>|,;()]+"), "<path>"),
    # Relative or POSIX user home paths
    (re.compile(r"(?i)(?:^|(?<=[\s'\"(\\/]))(?:Users|home)[\\/][^\\/\s'\"<>|,;()]+(?:[\\/][^\s'\"<>|,;()]*)*"), "<path>"),
    # WASAPI hardware audio endpoint IDs & raw GUIDs
    (re.compile(r"\{[0-9a-fA-F.]+\}\.\{[0-9a-fA-F-]+\}"), "<endpoint>"),
    (re.compile(r"\{[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\}"), "<guid>"),
)


def sanitize_diag_text(text: str) -> str:
    """Strip local file paths, usernames, device paths, and audio endpoint IDs."""
    cleaned = str(text or "")
    if not cleaned:
        return ""
    for pattern, repl in _DIAG_REDACT_RULES:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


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


def _norm_path(value: str) -> str:
    return str(value or "").replace("/", "\\").rstrip("\\").lower()


def _is_petitpad_exe(exe: str) -> bool:
    name = str(exe or "").lower()
    return name.startswith("petitpad") and name.endswith(".exe")


def classify_petitpad_instances(
    processes,
    *,
    current_pid: int,
    current_exe_path: str = "",
    instance_info: dict | None = None,
) -> dict:
    """Group PetitPad processes into instances and exclude the current onefile tree.

    PyInstaller --onefile runs a same-image bootloader parent plus a child process
    for ONE instance. A process is treated as part of the current instance only
    when it is an ancestor/descendant of current_pid AND uses the same executable
    path (or same image name when paths are unavailable). Other onefile instances
    are grouped by parent-child relationship into one instance each, so two
    processes of one old EXE never produce a false "2 other instances".
    """
    procs: dict[int, dict] = {}
    for raw in processes or ():
        try:
            pid = int(raw.get("pid") or 0)
        except (TypeError, ValueError):
            continue
        if pid <= 0:
            continue
        procs[pid] = {
            "pid": pid,
            "ppid": int(raw.get("ppid") or 0),
            "exe": str(raw.get("exe") or "").lower(),
            "path": str(raw.get("path") or ""),
        }
    current_pid = int(current_pid or 0)
    if current_pid and current_pid not in procs:
        procs[current_pid] = {"pid": current_pid, "ppid": 0, "exe": "", "path": ""}
    pet = {pid: e for pid, e in procs.items() if _is_petitpad_exe(e["exe"])}
    cur_path = _norm_path(current_exe_path)
    cur_proc = procs.get(current_pid) or {}
    cur_exe = Path(current_exe_path).name.lower() if current_exe_path else str(cur_proc.get("exe") or "").lower()

    def same_image_as_current(entry: dict) -> bool:
        if not cur_exe and not cur_path:
            return False
        if cur_path and entry["path"]:
            return _norm_path(entry["path"]) == cur_path
        if cur_path and not entry["path"]:
            return entry["exe"] == cur_exe if cur_exe else False
        return bool(cur_exe) and entry["exe"] == cur_exe

    children: dict[int, list[int]] = {}
    for entry in procs.values():
        children.setdefault(entry["ppid"], []).append(entry["pid"])

    same_tree: set[int] = set()
    if current_pid in pet and same_image_as_current(pet[current_pid]):
        same_tree.add(current_pid)
    # Ancestor chain (e.g. PyInstaller bootloader parent of the running child).
    visited: set[int] = set()
    pid = current_pid
    while pid and pid not in visited:
        visited.add(pid)
        entry = procs.get(pid)
        parent_pid = int(entry["ppid"]) if entry else 0
        parent = pet.get(parent_pid)
        if parent is not None and same_image_as_current(parent):
            same_tree.add(parent_pid)
        pid = parent_pid
    # Descendants of any same-instance process (e.g. when running inside the bootloader).
    queue = list(same_tree)
    while queue:
        parent_pid = queue.pop()
        for child_pid in children.get(parent_pid, []):
            if child_pid in same_tree:
                continue
            child = pet.get(child_pid)
            if child is not None and same_image_as_current(child):
                same_tree.add(child_pid)
                queue.append(child_pid)

    remaining = set(pet) - same_tree
    roots: list[dict] = []
    for pid in sorted(remaining):
        entry = pet[pid]
        parent = pet.get(entry["ppid"])
        if entry["ppid"] in remaining and parent is not None:
            same_path = (
                _norm_path(parent["path"]) == _norm_path(entry["path"])
                if parent["path"] and entry["path"] else parent["exe"] == entry["exe"]
            )
            if same_path:
                # PyInstaller onefile pair: child belongs to the same other instance.
                continue
        roots.append(entry)
    info = instance_info if isinstance(instance_info, dict) else {}
    try:
        info_pid = int(info.get("pid") or 0)
    except (TypeError, ValueError):
        info_pid = 0
    return {
        "other_instances": len(roots),
        "other_roots": roots,
        "same_instance_pids": sorted(same_tree),
        "instance_info_pid": info_pid,
        "instance_info_current": bool(info_pid and info_pid in same_tree),
    }


def _process_image_path(pid: int) -> str:
    """Read another process image path with query-only access; never touch memory."""
    if sys.platform != "win32":
        return ""
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        handle = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
            return ""
        finally:
            k32.CloseHandle(handle)
    except (AttributeError, OSError):
        return ""


def _enumerate_processes(me: int) -> list[dict]:
    if sys.platform != "win32":
        return []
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
            return []
        entries: list[dict] = []
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            if k32.Process32FirstW(snap, ctypes.byref(entry)):
                while True:
                    pid = int(entry.th32ProcessID)
                    exe = (entry.szExeFile or "").lower()
                    entries.append({
                        "pid": pid,
                        "ppid": int(entry.th32ParentProcessID),
                        "exe": exe,
                        "path": "",
                    })
                    if not k32.Process32NextW(snap, ctypes.byref(entry)):
                        break
        finally:
            k32.CloseHandle(snap)
        for item in entries:
            if item["pid"] == me or _is_petitpad_exe(item["exe"]):
                item["path"] = _process_image_path(item["pid"])
        return entries
    except (AttributeError, OSError):
        return []


def _read_instance_info_safe() -> dict:
    try:
        from .instance_lock import read_instance_info
        return read_instance_info()
    except Exception:
        return {}


def count_other_petitpad_processes() -> int:
    """Count other running PetitPad instances (onefile parent/child pairs count once)."""
    if sys.platform != "win32":
        return 0
    try:
        me = os.getpid()
        frozen = bool(getattr(sys, "frozen", False))
        result = classify_petitpad_instances(
            _enumerate_processes(me),
            current_pid=me,
            current_exe_path=sys.executable if frozen else "",
            instance_info=_read_instance_info_safe(),
        )
        return int(result["other_instances"])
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
        checks.append({"id": cid, "label": label, "status": status, "detail": sanitize_diag_text(detail)})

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
    protocol = sanitize_diag_text(str(caps.get("outputProtocol") or state.get("format") or "未就绪"))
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

    policy = state.get("inputDiagnostics") or {}
    if state.get("dspWarning"):
        add_check("split_dsp", "声音分离", "warn", state["dspWarning"])
        limited.append(state["dspWarning"])
    if policy:
        detail = (f"预设 {policy.get('preset')}，松开确认 {policy.get('frames')} 帧，最短保持 {policy.get('holdMs')} ms，"
                  f"恢复低值 {policy.get('recoveredLows')}，丢帧 {policy.get('readGaps')}，断开 {policy.get('disconnects')}，"
                  f"上次左键释放 {policy.get('lastLeftUp') or '暂无'}")
        add_check("input_policy", "扳机策略", "ok", detail)
    if cfg.get("devicePreset") == "mobapad_chitu" or any(
            v == "mobapad_chitu" and not k.startswith(("chitu:", "session:"))
            for k, v in cfg.get("devicePresets", {}).items()):
        add_check("legacy_preset", "旧赤兔预设", "warn", "旧预设没有唯一设备标识，已保留配置。通用名称设备请重新指定赤兔预设。")

    # 6. Action & track switches
    effects = cfg.get("effects", {})
    main_ids = ("SlowWalk", "Walk", "Run", "FishingCast", "JumpTakeoff", "Landing", "TreeChop", "MiningHit", "FishingBite", "FishingPull")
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
    cap_text = sanitize_diag_text(str(state.get("capture") or ""))
    if active_driver == "controller" and not using_fallback:
        add_check("capture", "游戏音频采集与驱动", "ok", "当前为手动选择的「手柄动作驱动」模式（不依赖进程采音）")
    elif using_fallback:
        fb_reason = sanitize_diag_text(str(state.get("fallbackReason") or cap_text or "音频不可用"))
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
    dll_error = sanitize_diag_text(str(state.get("dllError") or ""))
    if dll_loaded:
        add_check("dll", "原生音频模块 (PetitAudio.dll)", "ok", "已正常加载")
    else:
        exists_note = "文件存在但加载失败" if DLL.is_file() else "未找到组件文件"
        add_check("dll", "原生音频模块 (PetitAudio.dll)", "error", f"{exists_note}：{dll_error or '请检查杀毒软件是否误删'}")
        limited.append("高清波形合成与游戏进程音频识别不可用（已启用纯 Python 安全兜底）")
        recs.append("请确认杀毒软件未拦截 PetitPad，并从官方 GitHub Releases 重新下载完整 EXE")

    # 11. Historical vibration write errors
    hid_errors = int(state.get("hidErrors", 0) or 0)
    motor_err = sanitize_diag_text(str(state.get("motorError") or ""))
    last_write_err = sanitize_diag_text(str(state.get("lastWriteError") or ""))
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
        add_check("duplicates", "旧版/重复进程检测", "warn", f"检测到另外 {others} 个 PetitPad 实例正在运行，可能抢占手柄或音频")
        why.append(f"后台存在 {others} 个重复或旧版 PetitPad 实例")
        recs.append("请先在系统托盘或任务管理器中关闭全部旧版 PetitPad，再仅运行当前新版")
    else:
        add_check("duplicates", "旧版/重复进程检测", "ok", "仅运行当前单个实例")

    # 14. Left-trigger binding conflicts (never rewrite the user's bindings).
    bindings_map = snap.get("bindings") if isinstance(snap.get("bindings"), dict) else {}

    def _chord(action: str) -> str:
        value = bindings_map.get(action, "")
        return str(value) if isinstance(value, str) else str(value.get("chord", ""))

    use_tool_chord = _chord("use_tool")
    wheel_chord = _chord("tool_wheel")
    l2_tool = "l2" in use_tool_chord.casefold()
    l2_wheel = "l2" in wheel_chord.casefold()
    r2_tool = "r2" in use_tool_chord.casefold()
    r2_wheel = "r2" in wheel_chord.casefold()
    if l2_tool and l2_wheel:
        add_check(
            "lt_binding", "左扳机绑定冲突", "warn",
            "使用手持工具与工具环同时绑定 LT/L2；按住左扳机钓鱼时可能同时打开工具环。PetitPad 不会擅自改键。",
        )
        recs.append("若左扳机用于钓鱼，请在键位中关闭工具环的 LT 绑定或把它改到其它按键")
        limited.append("左扳机同时承载钓鱼与工具环时会互相干扰（绑定未被自动修改）")
    elif l2_tool and r2_wheel:
        add_check("lt_binding", "左右扳机绑定", "warn", "左右扳机已交换：LT 使用工具、RT 打开工具环，请确认这是你想要的布局。")
        limited.append("左右扳机交换使用，可能与默认操作习惯不同")
    else:
        add_check("lt_binding", "左扳机绑定冲突", "ok", "未检测到左扳机同时承载钓鱼与工具环的冲突")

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
    target_m = list(state.get("targetMotors") or [None, None])
    written_m = list(state.get("writtenMotors") or [None, None])
    while len(target_m) < 2:
        target_m.append(None)
    while len(written_m) < 2:
        written_m.append(None)
    written_known = bool(state.get("writtenMotorsKnown", any(v is not None for v in written_m)))
    if not written_known:
        written_m = [None, None]
    continuous_s = float(state.get("continuousVibrationSeconds", 0.0) or 0.0)
    protection_hits = int(state.get("protectionHits", 0) or 0)
    bg_limits = int(state.get("bgLimits", 0) or 0)
    voice_limits = int(state.get("voiceLimits", 0) or 0)
    source_key = str(state.get("vibrationSource") or "none")
    source_label = str(state.get("vibrationSourceLabel") or source_key)
    trigger_action = str(state.get("triggerAction") or state.get("lastAction") or "")
    vibration_actions = state.get("vibrationActions") or []
    driver_mode = str(state.get("driverMode") or cfg.get("mode") or "")
    active_driver = str(state.get("activeDriver") or cfg.get("mode") or "smart")
    output_path = str(state.get("outputPath") or "")
    output_path_label = str(state.get("outputPathLabel") or protocol)
    stop_failures = int(state.get("stopFailures", 0) or 0)
    stop_retrying = bool(state.get("stopRetrying", False))
    pending_stops = int(state.get("pendingStops", 0) or 0)
    last_stop = state.get("lastStop") if isinstance(state.get("lastStop"), dict) else None
    last_stop_ok = state.get("lastStopOk")
    if last_stop is None:
        last_stop_text = "尚未执行"
    elif last_stop_ok:
        last_stop_text = f"成功（第 {last_stop.get('attempts', 1)} 次尝试）"
    else:
        last_stop_text = (
            f"失败（第 {last_stop.get('attempts', 1)} 次尝试："
            f"{sanitize_diag_text(str(last_stop.get('error') or '写入失败'))}）"
        )

    def fmt_motor(value) -> str:
        if value is None:
            return "无遥测"
        return f"{round(float(value) * 100)}%"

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
                f"当前起振下限 {round(min_start * 100)}% · 目标 L/R={fmt_motor(target_m[0])}/{fmt_motor(target_m[1])} · 最近写入 L/R={fmt_motor(written_m[0])}/{fmt_motor(written_m[1])}",
            )
        if betop_active or "北通" in dev_name or "kunpeng" in dev_name.lower() or "鲲鹏" in dev_name:
            recs.append("北通鲲鹏 50 用户请确认手柄 2 英寸智控屏或「北通游戏厅」中未将机身震动设为 0（关闭）")
    else:
        add_check("motor_start", "马达起振阈值评估", "ok", "当前非 XInput 双马达通道，无需起振阈值补偿")

    # 15. Stop reliability & continuous protection telemetry
    if stop_retrying or state.get("unresolvedStops"):
        add_check(
            "stop_telemetry",
            "停震结果与重试状态",
            "warn",
            f"最近停震：{last_stop_text} · 累计失败 {stop_failures} 次 · 仍有 {pending_stops} 台设备等待重试停震 · 未解决归零任务 {state.get('unresolvedStops', 0)} 个",
        )
        why.append("仍有设备未确认停止震动，正在后台重试归零写入（驱动写入成功不等于物理马达已确认停止）")
        recs.append("请检查手柄连接稳定性；若仍持续震动，请断开手柄连接或长按手柄电源键关闭")
    elif stop_failures:
        add_check(
            "stop_telemetry",
            "停震结果与重试状态",
            "ok",
            f"最近停震：{last_stop_text} · 历史失败 {stop_failures} 次，当前无待重试设备",
        )
    else:
        add_check(
            "stop_telemetry",
            "停震结果与重试状态",
            "ok",
            f"最近停震：{last_stop_text} · 无停震失败记录",
        )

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
        f"{last_int.get('reason', '')} ({sanitize_diag_text(str(last_int.get('detail', '')))})"
        if isinstance(last_int, dict) else "无"
    )
    last_act_text = (
        f"{state.get('lastAction')} ({state.get('lastActionSource')})"
        if state.get("lastAction") else "暂无"
    )
    caps_diag = state.get("capabilities") if isinstance(state.get("capabilities"), dict) else {}
    if not auto_on:
        no_rumble_reason = "震动总开关已关闭"
    elif str(state.get("gameState", "")) in ("menu", "ui", "mouse", "unfocused",
                                             "exited", "device_unavailable"):
        no_rumble_reason = sanitize_diag_text(str(state.get("gateReason") or "当前状态禁止自动震动"))
    elif state.get("protectionLatched"):
        no_rumble_reason = "持续震动保护闩锁未解除，需重新获得有效动作/可信音频事件/状态变化"
    elif state.get("unresolvedStops"):
        no_rumble_reason = "存在未解决的归零任务，等待设备通信恢复"
    elif not rumble_ok:
        no_rumble_reason = "当前设备不具备可用震动输出能力（仅输入可用）"
    else:
        no_rumble_reason = "当前无有效动作"

    # Build privacy-safe copyable diagnostic report (no paths, serials, audio, endpoint IDs).
    lines = [
        f"=== PetitPad V{__version__} 手柄震动诊断报告 ===",
        f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"结论: {summary}",
        f"系统: {os_label} | 进程回环支持: {'是' if loopback_ok else '否'} | 权限: {'管理员' if snap.get('is_admin') else '普通'}",
        f"手柄: {dev_name} | VID/PID: {vid_str}/{pid_str} | 协议: {protocol} | 实际输出路径: {output_path_label} ({output_path or '—'}) | 槽位: {xslot_str}",
        f"预设: {active_preset} ({preset_src}) | 疑似虚拟手柄: {'是' if suspected_virtual else '否'} | 震动就绪: {'是' if rumble_ok else '否'}",
        f"马达遥测: 目标 L/R={fmt_motor(target_m[0])}/{fmt_motor(target_m[1])} | 最近成功写入 L/R={fmt_motor(written_m[0])}/{fmt_motor(written_m[1])}（{'有遥测' if written_known else '无遥测数据'}） | XInputSetState={xset_str}",
        f"震动来源: {source_label} ({source_key}) | 触发动作={trigger_action or '无'}" + (f" | 当前动作={','.join(map(str, vibration_actions))}" if vibration_actions else ""),
        f"连续震动时间: {round(continuous_s, 2)} s | 防持续震动保护触发: {protection_hits} 次（输出={bg_limits} / 动作={voice_limits}）",
        f"设备渲染器 {state.get('renderer')} | 初始化 {state.get('switchInit')} | 强制写入 {state.get('forcedWrites')} 次",
        f"输出尝试 {state.get('outputAttempts')} | Switch 最近一秒 {state.get('reportHz')} 包 | 最小间隔 {state.get('minReportMs')} ms",
        f"钓鱼会话 {state.get('fishingSession')} | 画面辅助 {state.get('fishingVision')}",
        f"最近事件 {state.get('lastDecision')} | 写入成功不代表已确认物理马达状态",
        f"停震状态: 最近结果={last_stop_text} | 失败 {stop_failures} 次 | 重试中={'是' if stop_retrying else '否'} | 待停设备={pending_stops}",
        f"归零任务: 未解决={'是' if state.get('unresolvedStops') else '否'} | 阶段={state.get('stopPhase') or '无'} | 设备层持续保护={state.get('deviceLimitHits', 0)} 次",
        f"游戏状态: {state.get('gameState', '')}（{sanitize_diag_text(str(state.get('gateReason') or ''))}） | 状态清理={sanitize_diag_text(str(state.get('haltReason') or '无'))}",
        f"设备层: 最终编码 L/R={fmt_motor((state.get('encodedMotors') or [None, None])[0])}/{fmt_motor((state.get('encodedMotors') or [None, None])[1])} | 代际={state.get('deviceGeneration', 0)} | 写入权限={caps_diag.get('writePermission')} | 输出后端健康={caps_diag.get('outputBackendHealthy')}",
        f"保护闩锁: {'已锁' if state.get('protectionLatched') else '未锁'} | 解除依据={sanitize_diag_text(str(state.get('rearmReason') or '无'))} | 最近异常={sanitize_diag_text(str(state.get('lastException') or '无'))}",
        f"钓鱼专项: 阶段={state.get('fishingPhase', '')} | 抛竿/咬钩/拉扯识别={int(bool(state.get('fishingCastRecognized')))}/{int(bool(state.get('fishingBiteRecognized')))}/{int(bool(state.get('fishingPullRecognized')))} | 阶段重置={sanitize_diag_text(str(state.get('fishingResetReason') or '无'))}",
        f"钓鱼证据: 等级={state.get('fishingEvidence', 'none')} | 抛竿来源={state.get('fishingCastSource') or '无'} | 依据={sanitize_diag_text(str(state.get('fishingEvidenceReason') or '无'))} | 等待输出事件={','.join(state.get('fishingPendingEvents') or ()) or '无'}",
        f"音频降级原因: {sanitize_diag_text(str(state.get('audioDegradeReason') or '无'))} | 当前未震动原因: {no_rumble_reason}",
        f"配置: 自动反馈={'开' if auto_on else '关'} | 模式={driver_mode} | 实际驱动={active_driver} | 备用震动={'是' if using_fallback else '否'}",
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

    why = [sanitize_diag_text(item) for item in why]
    limited = [sanitize_diag_text(item) for item in limited]
    summary = sanitize_diag_text(summary)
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
            "driverMode": driver_mode,
            "activeDriver": active_driver,
            "outputProtocol": protocol,
            "outputPath": output_path,
            "outputPathLabel": output_path_label,
            "vibrationSource": source_key,
            "vibrationSourceLabel": source_label,
            "triggerAction": trigger_action,
            "vibrationActions": list(vibration_actions),
            "vid": vid_str,
            "pid": pid_str,
            "xinputSlot": xslot,
            "activeDevicePreset": active_preset,
            "devicePresetSource": preset_src,
            "targetMotors": target_m,
            "writtenMotors": written_m,
            "writtenMotorsKnown": written_known,
            "writtenTelemetryAvailable": written_known,
            "continuousVibrationSeconds": round(continuous_s, 3),
            "protectionHits": protection_hits,
            "bgLimits": bg_limits,
            "voiceLimits": voice_limits,
            "stopFailures": stop_failures,
            "stopRetrying": stop_retrying,
            "pendingStops": pending_stops,
            "lastStopResult": last_stop_text,
            "lastStop": last_stop,
            "lastStopOk": last_stop_ok,
            "lastStopAt": state.get("lastStopAt", 0.0),
            "lastStopError": sanitize_diag_text(str(state.get("lastStopError") or "")),
            "xinputSetCode": xset_code,
            "writeErrors": hid_errors,
            "suspectedVirtual": suspected_virtual,
            "lastAction": last_act_text,
            "lastInterrupt": last_int_text,
            "otherInstances": others,
            "gameState": state.get("gameState", ""),
            "gateReason": sanitize_diag_text(str(state.get("gateReason") or "")),
            "haltReason": sanitize_diag_text(str(state.get("haltReason") or "")),
            "unresolvedStops": int(state.get("unresolvedStops", 0) or 0),
            "stopPhase": state.get("stopPhase", ""),
            "encodedMotors": list(state.get("encodedMotors") or [None, None]),
            "deviceGeneration": int(state.get("deviceGeneration", 0) or 0),
            "deviceLimitHits": int(state.get("deviceLimitHits", 0) or 0),
            "protectionLatched": bool(state.get("protectionLatched", False)),
            "rearmReason": sanitize_diag_text(str(state.get("rearmReason") or "")),
            "fishingPhase": state.get("fishingPhase", ""),
            "fishingCastRecognized": bool(state.get("fishingCastRecognized", False)),
            "fishingBiteRecognized": bool(state.get("fishingBiteRecognized", False)),
            "fishingPullRecognized": bool(state.get("fishingPullRecognized", False)),
            "fishingResetReason": sanitize_diag_text(str(state.get("fishingResetReason") or "")),
            "fishingEvidence": state.get("fishingEvidence", "none"),
            "fishingCastSource": state.get("fishingCastSource", ""),
            "fishingEvidenceReason": sanitize_diag_text(str(state.get("fishingEvidenceReason") or "")),
            "fishingPendingEvents": list(state.get("fishingPendingEvents") or ()),
            "neutralRepeatAttempts": int(state.get("neutralRepeatAttempts", 0) or 0),
            "neutralRepeatFailed": int(state.get("neutralRepeatFailed", 0) or 0),
            "audioDegradeReason": sanitize_diag_text(str(state.get("audioDegradeReason") or "")),
            "noRumbleReason": no_rumble_reason,
            "lastException": sanitize_diag_text(str(state.get("lastException") or "")),
            "writePermission": bool(caps_diag.get("writePermission", False)),
            "outputBackendHealthy": bool(caps_diag.get("outputBackendHealthy", False)),
        },
        "reportText": sanitize_diag_text("\n".join(lines)),
    }
