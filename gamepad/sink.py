"""把手柄动作与 DualSense 触控板事件落到《星布谷地》(PetitPlanet.exe) 的键鼠输入上。

不读写游戏进程、不注入 DLL；采用非阻塞帧计时点按脉冲（~48ms），
确保 120Hz 循环不卡顿，且 60fps Unity InputSystem 稳定捕获每一次点按与滑动手势。
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import contextlib
import ctypes
import math
import os
import sys
import threading
import time
from ctypes import wintypes

from .bounded_io import global_stuck_exhausted, register_stuck_thread
from .bindings import ACTIONS_BY_ID
from .engine import Command
from .input_mode import PETITPAD_EXTRA_INFO
from .model import Button

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
WHEEL_DELTA = 120

# 游戏窗口右上角第一个手机形/离开按钮的比例无关锚点（从 1920x1200 实机量取并改按右缘+高度 H 锚定）：
# 1920 * 0.622 = 1194.24 -> 距右边缘 725.76px -> 725.76 / 1200 = 0.6048 * H。
# 相比旧版 width * 0.622，按 right - H * right_h 锚定可自动适配 16:9 / 16:10 / 21:9 超宽屏与窗口化缩放。
CONTEXT_BUTTON_X = 0.622  # 保留常量向后兼容
CONTEXT_BUTTON_Y = 0.035
CONTEXT_BUTTON_RIGHT_H = 0.6048
CONTEXT_BUTTON_TOP_H = 0.035
# 3D 锁光标视角下，先按住 LALT 等待游戏放出自由光标再移动点击，避免视角抖动与光标重居中吞点击。
CONTEXT_ALT_WAIT_SECONDS = 0.055
CONTEXT_ALT_RELEASE_GRACE = 0.030
CONTEXT_ALT_JOB_TIMEOUT_SECONDS = 0.350
CONTEXT_CLICK_RETRY_SECONDS = 0.250
CLICK_RETRY_SECONDS = 0.250
CLICK_RETRY_MAX_ATTEMPTS = 8
# 聊天 Enter 安全间隔：当 LALT 刚处于按下态时，必须先松开 LALT 并等待 ≥3 个 60fps 帧再发 Enter，
# 避免 Windows / Unity 把同帧内的 LALT UP + ENTER DOWN 识别成 Alt+Enter（切换全屏/窗口）。
ENTER_ALT_PRE_DELAY_SECONDS = 0.055
ENTER_ALT_POST_GRACE_SECONDS = 0.045
# 两阶段延迟 Enter 最长等待时间：若 LALT 异常长期未释放，超时即作废，绝不跨场景补发。
ENTER_PENDING_MAX_AGE_SECONDS = 0.50


def resolve_context_button_pos(
    bounds: tuple[int, int, int, int],
    *,
    right_h: float = CONTEXT_BUTTON_RIGHT_H,
    top_h: float = CONTEXT_BUTTON_TOP_H,
) -> tuple[int, int]:
    """按游戏客户区右边缘 + 高度比例计算场景按钮物理像素坐标（适配 16:9 / 16:10 / 21:9）。"""
    left, top, right, bottom = bounds
    w = max(1, right - left)
    h = max(1, bottom - top)
    x = right - round(h * float(right_h))
    y = top + round(h * float(top_h))
    x = max(left + 4, min(right - 4, x))
    y = max(top + 4, min(bottom - 4, y))
    return (x, y)

# 虚拟桌面（可含多显示器）物理像素范围。
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION_CLASS = 20

GAME_EXE_NAMES = frozenset({"petitplanet.exe", "xingbugudi.exe", "petit planet.exe"})
GAME_TITLE_TOKENS = ("星布谷地", "petitplanet", "petit planet")
# Unity 默认窗口类，仅用于诊断展示（fg_class）。**不作为游戏身份判据**：
# 任何 Unity 游戏都可能是 UnityWndClass / UnityContainerWndClass，仅凭类名
# 会把无关 Unity 窗口误判为目标并向其注入键鼠（H1 缺陷）。身份只能由
# 进程名或窗口标题这类能区分具体游戏的信息确认。
GAME_CLASS_NAMES = frozenset({"unitywndclass", "unitycontainerwndclass"})

# 一旦通过强判据（进程名 / 标题）确认过游戏窗口，后续帧用句柄直接比较。
# 反作弊对进程名的拒绝是间歇性的，缓存可以避免映射在「读到 / 读不到」间抖动；
# 缓存命中时会复核身份，读到明确不匹配的进程/标题即失效（防句柄复用误投）。
_game_hwnd_cache: int = 0

# 《星布谷地》键鼠布局虚拟键码：24 项原生操作 + 7 项补充键位 + 方向键（保留兼容）。
# 补充键位来自实机截图与用户实机反馈（F2/F3/K/T/1/2/3），具体绑定由运行时 CDN 下发。
VK = {
    "W": 0x57, "A": 0x41, "S": 0x53, "D": 0x44,
    "F": 0x46, "SPACE": 0x20, "LCTRL": 0xA2, "SHIFT": 0xA0,
    "Z": 0x5A, "LALT": 0xA4, "R": 0x52, "ESC": 0x1B,
    "TAB": 0x09, "E": 0x45, "L": 0x4C, "X": 0x58,
    "C": 0x43, "M": 0x4D, "J": 0x4A, "Q": 0x51,
    "ENTER": 0x0D, "G": 0x47,
    # 7 项补充键位：F2/F3 功能键、K/T 字母键、1/2/3 数字键（种植模式）。
    "F2": 0x71, "F3": 0x72, "K": 0x4B, "T": 0x54,
    # 1/2/3 用于种植模式与建造工具；4 为建造模式「移动物品」（道路/印花工具）。
    "1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34,
    # 方向键虚拟键码：网格导航已改为鼠标跳格，此处保留供底层兼容与用户自定义改键。
    "UP": 0x26, "DOWN": 0x28, "LEFT": 0x25, "RIGHT": 0x27,
}
VK_NAMES = {code: name for name, code in VK.items()}

# 旧版兼容映射
ACTION_KEYS = {
    Button.SOUTH: VK["F"],
    Button.EAST: VK["ESC"],
    Button.NORTH: VK["SPACE"],
    Button.WEST: VK["E"],
    Button.BACK: VK["M"],
    Button.START: VK["ESC"],
}

MOVE_THRESHOLD = 0.24
LOOK_SPEED = 1500.0
TAP_HOLD_SECONDS = 0.048
# 切换式 click 队列上限与连点最小释放间隔：120Hz 下两对 click 只隔 1 帧
# （约 8.3ms），60fps 游戏按渲染帧采样会把 up→down 看成一帧内的同一次按下，
# 连点次数丢失。留约 1.5 帧间隔让每次点击都跨越一个渲染帧。
CLICK_QUEUE_LIMIT = 8
CLICK_GAP_SECONDS = 0.025
# 键盘 tap 队列上限与最小释放间隔：撤销/重做快速连按时，每次必须是独立的
# down→up；旧实现用 max() 顺延脉冲截止时间，会把两次点按合并成一次长按。
KEY_PULSE_QUEUE_LIMIT = 8
KEY_PULSE_GAP_SECONDS = CLICK_GAP_SECONDS
# 滚轮按住时的重复间隔：聊天列表 / 种地工具栏连续滚动，又不至于 120Hz 每帧一格。
WHEEL_REPEAT_SECONDS = 0.09
# 长按渐进加速：从 90ms 逐步缩短到 35ms（约 28 格/秒），松手即停，避免列表越滚越快失控。
WHEEL_REPEAT_MIN_SECONDS = 0.035
WHEEL_ACCEL_STEPS = 6
WHEEL_TAP_QUEUE_LIMIT = 6  # 失焦/暂停前排队的有效点按上限（非阻塞）
# 方向键虚拟键码集合：_key 发送时带 KEYEVENTF_EXTENDEDKEY 的通用防护，
# 避免系统把方向键当成小键盘 8/4/6/2（网格导航已不再走键盘方向键）。
ARROW_VKS = frozenset({VK["UP"], VK["DOWN"], VK["LEFT"], VK["RIGHT"]})


def resolve_output_vks(output: str) -> tuple[int, ...]:
    """把动作 output 解析为要同时按下的虚拟键码序列。

    - 普通单键（"Z" / "LCTRL"）返回 1 个 VK；
    - 组合键（"LCTRL+Z" / "LCTRL+SHIFT+Z"）返回全部 VK，修饰键在前，
      供 tap 脉冲与 held 同步一并按住/释放，游戏侧识别为 Ctrl+Z 等快捷键；
    - 特殊输出（mouse_left / WHEEL_UP / CONTEXT_BUTTON 等）返回空元组，由调用方另作处理。
    """
    if not output or "+" not in output:
        return (VK[output],) if output in VK else ()
    parts = [p for p in output.split("+") if p]
    if not parts or any(p not in VK for p in parts):
        return ()
    return tuple(VK[p] for p in parts)

def _quantize_axis(total: float, delta: float) -> int:
    """把浮点累积位移量化成整像素：确定性四舍五入 + 小数余量累加。

    移除主动注入的时间抖动量化，避免放大 60 FPS 帧间位移方差；
    小数余量（rem = total - round(total)）留在调用方累加，长期平均速率严格守恒。
    仅当本轴有非零输入时输出，且绝不发出与输入方向相反的脉冲。
    """
    if total == 0.0 or delta == 0.0:
        return 0
    out = int(round(total))
    if out != 0 and (out > 0) != (delta > 0):
        return 0
    return out


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wintypes.DWORD)]


class CURSORINFO(ctypes.Structure):
    """GetCursorInfo 用的结构体；flags 第 0 位 CURSOR_SHOWING 表示系统光标可见。"""

    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hCursor", ctypes.c_void_p),
        ("ptScreenPos", wintypes.POINT),
    ]


def _user32():
    if sys.platform != "win32":
        return None
    dll = ctypes.WinDLL("user32", use_last_error=True)
    dll.GetForegroundWindow.restype = wintypes.HWND
    dll.FindWindowW.restype = wintypes.HWND
    dll.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    dll.SendInput.restype = wintypes.UINT
    dll.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    dll.GetWindowThreadProcessId.restype = wintypes.DWORD
    return dll


def _kernel32():
    if sys.platform != "win32":
        return None
    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    dll.OpenProcess.restype = wintypes.HANDLE
    dll.CloseHandle.argtypes = [wintypes.HANDLE]
    dll.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]
    dll.GetCurrentThread.restype = ctypes.c_void_p
    dll.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
    return dll


def _advapi32():
    if sys.platform != "win32":
        return None
    dll = ctypes.WinDLL("advapi32", use_last_error=True)
    dll.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    return dll


USER32 = _user32()
KERNEL32 = _kernel32()
ADVAPI32 = _advapi32()

_FG_FAST_TTL_SECONDS = 0.50
LOOK_PACER_HZ = 500.0
LOOK_PACER_INTERVAL = 1.0 / LOOK_PACER_HZ
# 单步 dt 上限（<= 20ms，取 10ms 兼顾短暂阻塞恢复后不出现补偿性大跳与微步粒度）
LOOK_PACER_MAX_DT = 0.010
LOOK_PACER_WATCHDOG_SECONDS = 0.045
LOOK_MOTOR_OVERLAP_LIMIT = 0.070
# 单个 120 Hz 漏读最多跨过两次采样；绝不延长最后有效输入的截止时间。
LOOK_GAP_LIMIT_SECONDS = 0.020
LOOK_PACER_GLIDE_TAU = 0.006

_DPI_AWARENESS_READY = False


def enable_dpi_awareness() -> bool:
    """让本进程以物理像素读取光标 / 窗口 / 虚拟桌面坐标。

    跨电脑通用的关键：装有 125%/150% 缩放的机器，DPI-unaware 进程拿到的
    GetCursorPos / GetClientRect / GetSystemMetrics 全是「逻辑像素」，而参考
    截图与 SendInput 绝对定位用的是物理像素，两者混用会让格距差 1.25~1.5 倍。
    声明 per-monitor DPI aware 后所有 Win32 坐标统一为物理像素，与基准一致。
    进程已由 manifest 声明过时会返回失败，忽略即可（同样已是物理像素）。
    """
    global _DPI_AWARENESS_READY
    if _DPI_AWARENESS_READY or sys.platform != "win32":
        return _DPI_AWARENESS_READY
    # Win10 1703+：PER_MONITOR_AWARE_V2 = -4
    try:
        if ctypes.WinDLL("user32", use_last_error=True).SetProcessDpiAwarenessContext(-4):
            _DPI_AWARENESS_READY = True
            return True
    except (AttributeError, OSError):
        pass
    try:
        if ctypes.WinDLL("shcore", use_last_error=True).SetProcessDpiAwareness(2) == 0:
            _DPI_AWARENESS_READY = True
            return True
    except (AttributeError, OSError):
        pass
    try:
        if ctypes.WinDLL("user32", use_last_error=True).SetProcessDPIAware():
            _DPI_AWARENESS_READY = True
    except (AttributeError, OSError):
        pass
    return _DPI_AWARENESS_READY


enable_dpi_awareness()


def virtual_desktop() -> tuple[int, int, int, int]:
    """虚拟桌面 (left, top, width, height)，物理像素；多显示器也适用。"""
    if USER32 is None:
        return (0, 0, 1920, 1080)
    try:
        x = int(USER32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        y = int(USER32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        w = int(USER32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        h = int(USER32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        if w > 0 and h > 0:
            return (x, y, w, h)
    except (AttributeError, OSError, ValueError):
        pass
    return (0, 0, 1920, 1080)


def cursor_pos() -> tuple[int, int]:
    """当前系统光标的物理像素坐标。"""
    if USER32 is None:
        return (960, 540)
    try:
        pt = wintypes.POINT()
        if USER32.GetCursorPos(ctypes.byref(pt)):
            return (int(pt.x), int(pt.y))
    except (AttributeError, OSError):
        pass
    x, y, w, h = virtual_desktop()
    return (x + w // 2, y + h // 2)


def is_admin() -> bool:
    """检查当前 PetitPad 进程是否具备管理员权限。"""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.WinDLL("shell32").IsUserAnAdmin())
    except OSError:
        return False


def _window_title(hwnd: int) -> str:
    if USER32 is None or not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    length = USER32.GetWindowTextW(wintypes.HWND(hwnd), buf, len(buf))
    return buf.value[:length].strip() if length > 0 else ""


def _window_process_exe(hwnd: int) -> str:
    if USER32 is None or KERNEL32 is None or not hwnd or sys.platform != "win32":
        return ""
    pid = wintypes.DWORD(0)
    USER32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    if not pid.value:
        return ""
    proc = KERNEL32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not proc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if KERNEL32.QueryFullProcessImageNameW(proc, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value[: size.value]).lower()
        return ""
    finally:
        KERNEL32.CloseHandle(proc)


def is_window_elevated(hwnd: int) -> bool:
    if USER32 is None or KERNEL32 is None or ADVAPI32 is None or not hwnd or sys.platform != "win32":
        return False
    pid = wintypes.DWORD(0)
    USER32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    if not pid.value:
        return False
    proc = KERNEL32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not proc:
        return not is_admin()
    try:
        token = wintypes.HANDLE()
        if not ADVAPI32.OpenProcessToken(proc, TOKEN_QUERY, ctypes.byref(token)):
            return not is_admin()
        try:
            elev = TOKEN_ELEVATION()
            ret_len = wintypes.DWORD(0)
            ok = ADVAPI32.GetTokenInformation(
                token, TOKEN_ELEVATION_CLASS, ctypes.byref(elev),
                ctypes.sizeof(elev), ctypes.byref(ret_len),
            )
            return bool(ok and elev.TokenIsElevated)
        finally:
            KERNEL32.CloseHandle(token)
    finally:
        KERNEL32.CloseHandle(proc)


def _window_class(hwnd: int) -> str:
    if USER32 is None or not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(256)
        if USER32.GetClassNameW(wintypes.HWND(hwnd), buf, len(buf)):
            return buf.value.strip().lower()
    except (AttributeError, OSError):
        pass
    return ""


def _window_alive(hwnd: int) -> bool:
    if USER32 is None or not hwnd:
        return False
    try:
        return bool(USER32.IsWindow(wintypes.HWND(hwnd)))
    except (AttributeError, OSError):
        # 精简 user32 / 测试替身没有 IsWindow 时，退化为「句柄非零即有效」。
        return True


def _remember_game_window(hwnd: int) -> None:
    global _game_hwnd_cache
    if hwnd:
        _game_hwnd_cache = int(hwnd)


def _exe_matches_game(exe: str) -> bool:
    """进程名是否为目标游戏本体（不读窗口类，不猜宿主进程）。"""
    exe = (exe or "").lower()
    return exe in GAME_EXE_NAMES


def _title_matches_game(title: str) -> bool:
    """窗口标题是否含目标游戏标识。"""
    title = (title or "").lower()
    return bool(title) and any(tok in title for tok in GAME_TITLE_TOKENS)


def _matches_game(hwnd: int, *, cached: bool = False) -> bool:
    """A browser tab or launcher may contain the game name in its title."""
    if not hwnd:
        return False
    exe = _window_process_exe(hwnd)
    if _exe_matches_game(exe):
        return True
    if exe:
        return False
    # If process lookup is denied, corroborate the title with the window
    # class when available. The class alone cannot identify a particular game.
    cls = _window_class(hwnd)
    if cls and cls not in ("unitywndclass", "unitycontainerwndclass"):
        return False
    title = _window_title(hwnd)
    return _title_matches_game(title) if title else cached


def _cached_window_valid(hwnd: int) -> bool:
    return bool(hwnd and _window_alive(hwnd) and _matches_game(hwnd, cached=True))


def find_game_window() -> int:
    if USER32 is None:
        return 0
    fg = int(USER32.GetForegroundWindow() or 0)
    if _matches_game(fg):
        _remember_game_window(fg)
        return fg

    # 缓存的窗口可能仍在后台（例如控制面板被点到前台），仍应报告「游戏已运行」。
    # 但句柄可能被系统复用给别的进程，命中前必须复核身份。
    cached = int(_game_hwnd_cache or 0)
    if cached and _cached_window_valid(cached):
        return cached

    for title in ("星布谷地", "PetitPlanet", "Petit Planet"):
        hwnd = int(USER32.FindWindowW(None, title) or 0)
        if hwnd and _matches_game(hwnd):
            _remember_game_window(hwnd)
            return hwnd

    found = [0]
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        if USER32.IsWindowVisible(hwnd) and _matches_game(int(hwnd)):
            found[0] = int(hwnd)
            return False
        return True

    USER32.EnumWindows(WNDENUMPROC(_cb), 0)
    if found[0]:
        _remember_game_window(found[0])
    return found[0]


def is_game_foreground() -> bool:
    if USER32 is None:
        return False
    fg = int(USER32.GetForegroundWindow() or 0)
    if not fg:
        return False
    # 反作弊会间歇性拒绝进程名查询；只要前台仍是已确认过的那个窗口就继续注入。
    # 复核身份，避免窗口句柄被复用后继续向非游戏窗口投递输入。
    cached = int(_game_hwnd_cache or 0)
    if cached and fg == cached and _cached_window_valid(fg):
        return True
    if _matches_game(fg):
        _remember_game_window(fg)
        return True
    return False


_DEFAULT_IS_GAME_FOREGROUND = is_game_foreground


def game_audio_pid(hwnd: int) -> int:
    if not hwnd or USER32 is None:
        return 0
    pid = wintypes.DWORD()
    USER32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    if not pid.value:
        return 0
    if not _exe_matches_game(_window_process_exe(hwnd)):
        return 0
    confirmed = wintypes.DWORD()
    USER32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(confirmed))
    return pid.value if confirmed.value == pid.value else 0


def _game_pid_reason(hwnd: int, pid: int, elevated: bool, admin: bool) -> str:
    if not hwnd:
        return "no_window"
    if pid:
        return "ok"
    exe = _window_process_exe(hwnd)
    if not exe:
        return "access_denied" if (elevated and not admin) else "exe_unreadable"
    if not _exe_matches_game(exe):
        return "exe_unverified"
    return "pid_unstable"


def foreground_game_status() -> dict | None:
    """Independent minimal probe when enumerating all windows is blocked."""
    if USER32 is None:
        return None
    hwnd = int(USER32.GetForegroundWindow() or 0)
    pid = game_audio_pid(hwnd)
    if not pid or int(USER32.GetForegroundWindow() or 0) != hwnd:
        return None
    return dict(game_running=True, game_pid=pid, game_pid_reason="ok", game_hwnd=hwnd,
                foreground=True, fg_matched=True, uipi_blocked=False)


def game_status() -> dict:
    hwnd = find_game_window()
    admin = is_admin()
    fg = int(USER32.GetForegroundWindow() or 0) if USER32 is not None else 0
    fg_exe = _window_process_exe(fg)
    fg_title = _window_title(fg)
    fg_class = _window_class(fg)
    diag = {
        "fg_exe": fg_exe,
        "fg_title": fg_title,
        "fg_class": fg_class,
        "fg_matched": bool(fg and _matches_game(fg)),
    }
    if not hwnd:
        return {
            "game_running": False,
            "game_pid": 0,
            "game_pid_reason": "no_window",
            "game_hwnd": 0,
            "foreground": False,
            "game_title": "",
            "is_admin": admin,
            "game_elevated": False,
            "uipi_blocked": False,
            **diag,
        }
    fg = is_game_foreground()
    elevated = is_window_elevated(hwnd)
    pid = game_audio_pid(hwnd)
    return {
        "game_running": True,
        "game_pid": pid,
        "game_pid_reason": _game_pid_reason(hwnd, pid, elevated, admin),
        "game_hwnd": int(hwnd),
        "foreground": fg,
        "game_title": _window_title(hwnd) or "PetitPlanet.exe",
        "is_admin": admin,
        "game_elevated": elevated,
        "uipi_blocked": bool(elevated and not admin),
        **diag,
    }


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def game_window_metrics(hwnd: int | None = None) -> dict:
    """Query non-injective Win32 geometry, DPI, minimize, and monitor bounds for the game window."""
    if USER32 is None:
        return {
            "running": False,
            "hwnd": 0,
            "pid": 0,
            "title": "",
            "foreground": False,
            "minimized": False,
            "visible": False,
            "left": 0,
            "top": 0,
            "right": 0,
            "bottom": 0,
            "width": 0,
            "height": 0,
            "dpi": 96,
            "scale": 1.0,
            "monitor": [0, 0, 1920, 1080],
        }
    target = int(hwnd) if hwnd else find_game_window()
    if not target or not _window_alive(target):
        return {
            "running": False,
            "hwnd": 0,
            "pid": 0,
            "title": "",
            "foreground": False,
            "minimized": False,
            "visible": False,
            "left": 0,
            "top": 0,
            "right": 0,
            "bottom": 0,
            "width": 0,
            "height": 0,
            "dpi": 96,
            "scale": 1.0,
            "monitor": list(virtual_desktop()),
        }

    h = wintypes.HWND(target)
    minimized = False
    visible = True
    try:
        minimized = bool(USER32.IsIconic(h))
    except (AttributeError, OSError):
        pass
    try:
        visible = bool(USER32.IsWindowVisible(h))
    except (AttributeError, OSError):
        pass

    rect = wintypes.RECT()
    origin = wintypes.POINT()
    left = top = right = bottom = width = height = 0
    if not minimized and USER32.GetClientRect(h, ctypes.byref(rect)):
        if USER32.ClientToScreen(h, ctypes.byref(origin)):
            width = max(0, int(rect.right - rect.left))
            height = max(0, int(rect.bottom - rect.top))
            left = int(origin.x)
            top = int(origin.y)
            right = left + width
            bottom = top + height

    dpi = 96
    try:
        if hasattr(USER32, "GetDpiForWindow"):
            USER32.GetDpiForWindow.argtypes = [wintypes.HWND]
            USER32.GetDpiForWindow.restype = wintypes.UINT
            got_dpi = int(USER32.GetDpiForWindow(h) or 0)
            if got_dpi >= 72:
                dpi = got_dpi
    except (AttributeError, OSError, ValueError):
        dpi = 96

    monitor = list(virtual_desktop())
    try:
        if hasattr(USER32, "MonitorFromWindow") and hasattr(USER32, "GetMonitorInfoW"):
            USER32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            USER32.MonitorFromWindow.restype = wintypes.HANDLE
            USER32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)]
            USER32.GetMonitorInfoW.restype = wintypes.BOOL
            hmon = USER32.MonitorFromWindow(h, 2)  # MONITOR_DEFAULTTONEAREST
            if hmon:
                minfo = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
                if USER32.GetMonitorInfoW(hmon, ctypes.byref(minfo)):
                    rm = minfo.rcMonitor
                    monitor = [int(rm.left), int(rm.top), int(rm.right - rm.left), int(rm.bottom - rm.top)]
    except (AttributeError, OSError, ValueError):
        pass

    return {
        "running": True,
        "hwnd": target,
        "pid": game_audio_pid(target),
        "title": _window_title(target) or "PetitPlanet.exe",
        "foreground": is_game_foreground(),
        "minimized": minimized,
        "visible": visible,
        "left": left,
        "top": top,
        "right": right,
        "bottom": bottom,
        "width": width,
        "height": height,
        "dpi": dpi,
        "scale": round(dpi / 96.0, 3),
        "monitor": monitor,
    }


def foreground_game_client() -> tuple[int, int, int, int] | None:
    """Return the physical screen bounds of the foreground game's client area."""
    if USER32 is None:
        return None
    hwnd = USER32.GetForegroundWindow()
    rect, origin = wintypes.RECT(), wintypes.POINT()
    if not hwnd or _window_process_exe(hwnd) not in GAME_EXE_NAMES:
        return None
    if not USER32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return None
    if not USER32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(origin)):
        return None
    if USER32.GetForegroundWindow() != hwnd or rect.right <= 0 or rect.bottom <= 0:
        return None
    x, y, width, height = virtual_desktop()
    bounds = (origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom)
    return bounds if x <= bounds[0] < bounds[2] <= x+width and y <= bounds[1] < bounds[3] <= y+height else None


@dataclass
class _SendChannel:
    accepted: int = 0
    rejected: int = 0
    last_accepted: float | None = None
    last_rejected: float | None = None
    error: int = 0
    ok: bool = True

    def record(self, ok: bool, err: int) -> None:
        self.ok = ok
        if ok:
            self.accepted += 1
            self.last_accepted = time.monotonic()
        else:
            self.rejected += 1
            self.last_rejected = time.monotonic()
            self.error = err


def _send_channel(item: INPUT) -> str:
    if item.type != INPUT_MOUSE:
        return "key_channel"
    flags = item.mi.dwFlags
    if flags & MOUSEEVENTF_MOVE:
        return "pointer_channel" if flags & MOUSEEVENTF_ABSOLUTE else "look_channel"
    if flags & MOUSEEVENTF_WHEEL:
        return "wheel_channel"
    if flags & (MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_LEFTUP):
        return "left_channel"
    if flags & (MOUSEEVENTF_RIGHTDOWN | MOUSEEVENTF_RIGHTUP):
        return "right_channel"
    return "middle_channel"


@dataclass
class _QueuedClick:
    expires: float
    action: str | None
    hwnd: int | None
    point: tuple[int, int] | None
    attempts: int = 0


class InputSink:
    """维护按下状态与非阻塞点按脉冲队列，失焦或退出时保证全部释放。"""

    def __init__(self) -> None:
        self._keys: set[int] = set()
        self.last_left_up = ""
        self.release_reason = "释放输入"
        self._left = False
        self._right = False
        self._middle = False
        self._key_pulse_until: dict[int, float] = {}
        # 待发键盘脉冲：每组 (vk 元组, 到期时刻)。当前脉冲到期并真正松手后才
        # 发下一组，保证快速连按的撤销 / 重做每次都是独立快捷键。
        self._key_pulse_queue: list[tuple[tuple[int, ...], float]] = []
        self._key_pulse_released_at = 0.0
        self._left_pulse_until = 0.0
        self._right_pulse_until = 0.0
        # 普通点按按入队时间过期，场景点击独占带窗口校验的目标槽。
        self._clicks: dict[str, deque[_QueuedClick]] = {"left": deque(), "right": deque()}
        self.frame_clicks: set[str] = set()
        # 上一次 click 松开时刻：连点之间强制最小释放间隔，见 _sync_mouse_clicks。
        self._left_click_released_at = 0.0
        self._right_click_released_at = 0.0
        # 聊天 Enter 安全状态机：若触发前 LALT 正按下（或刚松开不足安全间隔），
        # 先松开 LALT 并等待 ENTER_ALT_PRE_DELAY_SECONDS 后再入队发送 ENTER，
        # 且在 ENTER 排队/按下/松开后宽限期内一律禁止重新按住 LALT。
        self._enter_alt_suppress_until = 0.0
        self._lalt_released_at = -1.0
        self._pending_enter_job: dict | None = None
        self._carry_x = 0.0
        self._carry_y = 0.0
        self._last_delta_x = 0.0  # 上一帧连续输入方向，用于识别真正的换向
        self._last_delta_y = 0.0
        # 场景按钮点击的待核验目标：真正按下左键前再核对前台窗口与光标位置。
        self._context_click_target: tuple[tuple[int, int, int, int], int, int] | None = None
        # 3D 锁光标场景按钮状态机：None 或 {"phase": "alt_wait"|"click_hold", "until": float, "bounds": ..., "x": int, "y": int}
        self._context_hwnd = None
        self._context_retry_until = None
        self._context_alt_job: dict | None = None
        self._wheel_next_at = 0.0  # 滚轮 hold 重复节流的下一次可发送时刻
        self._wheel_hold_dir = 0  # 当前长按方向（1 上 / -1 下 / 0 松开）
        self._wheel_hold_steps = 0  # 连续长按已发送的格数，用于渐进加速
        self._wheel_tap_queue: list[int] = []  # 有上限的非阻塞点按队列（极少使用，预留给同帧多别名）
        # 滚轮发送计数：界面可实时看到事件是否真的送达系统，区分「没触发」与「游戏不响应」。
        self.wheel_up_sent = 0
        self.wheel_down_sent = 0
        self.last_wheel_at = 0.0
        self.active = False
        self.last_send_ok = True
        self._channels = {name: _SendChannel() for name in (
            "key_channel", "left_channel", "right_channel", "middle_channel", "wheel_channel", "pointer_channel"
        )}
        self._move_stats_lock = threading.Lock()
        # 500Hz 视角相对位移使用独立计数，避免与 120Hz 按键/鼠标点击争用 _stats_lock
        self._move_accepted = self._move_rejected = self._move_rejection_error = 0
        self._move_last_accepted_at = self._move_last_rejected_at = None
        self._move_last_ok = True
        self._move_consecutive_failures = 0
        self._move_fail_since: float | None = None
        # 帧级发送健康度：本帧是否出现过任何 SendInput 失败。last_send_ok 只表示
        # 最后一次发送，建造/震动等状态变更不能只看它（K 失败后同帧 RT 成功会
        # 把 last_send_ok 覆盖为 True，导致误入建造模式）。apply_actions 每帧重置。
        self.frame_key_downs: set[int] | None = None
        self._frame_send_failed = False
        self.frame_send_error = 0
        self.last_error = 0
        self.on_synthetic_output = None
        self.on_send_event = None
        self._send_lock = threading.RLock()
        self._stats_lock = threading.Lock()
        # 前台窗口 (hwnd, pid) 快速核验缓存，消除 120Hz 每帧 OpenProcess + GetWindowTextW 抖动
        self._fg_ok_hwnd = 0
        self._fg_ok_pid = 0
        self._fg_ok_until = 0.0
        # 500Hz 右摇杆微步插值投递器：每代独立持有停止事件与会话代次，严禁新旧线程同时发送鼠标位移或污染统计
        self._pacer_lock = threading.Lock()
        self._pacer_tls = threading.local()
        self._pacer_gen = 0
        self._pacer_stop = threading.Event()
        self._pacer_wake = threading.Event()
        self._pacer_thread: threading.Thread | None = None
        self._pacer_old_threads: list[threading.Thread] = []
        self._pacer_target: tuple[float, float, float, bool] = (0.0, 0.0, 0.0, False)
        self._motor_poll = None
        # 500Hz 视角输出遥测环形缓冲区（仅由 pacer 线程单写，无锁，零磁盘开销）
        self._look_intervals_ms: deque[float] = deque(maxlen=500)
        self.look_interrupt_count: int = 0

    def delivery_status(self) -> tuple[bool, bool, int]:
        """返回整体状态、相对移动状态和最近仍未恢复的错误，错误码 0 也可能发送失败。"""
        with self._stats_lock:
            failed = [(c.last_rejected, c.error) for c in self._channels.values() if not c.ok]
        with self._move_stats_lock:
            move_ok = self._move_last_ok
            if not move_ok:
                failed.append((self._move_last_rejected_at or 0., self._move_rejection_error))
        return not failed, move_ok, max(failed)[1] if failed else 0

    @property
    def effective_send_ok(self) -> bool:
        return self.delivery_status()[0]

    @property
    def effective_last_error(self) -> int:
        return self.delivery_status()[2]

    @property
    def pacer_active(self) -> bool:
        with self._pacer_lock:
            return bool(
                self._pacer_thread is not None
                and self._pacer_thread.is_alive()
                and not self._pacer_stop.is_set()
            )

    def start_look_pacer(self) -> None:
        """启动 500Hz 右摇杆微步投递线程（每代独立停止事件与代次，绝不复活旧阻塞线程）。"""
        with self._pacer_lock:
            self._pacer_old_threads[:] = [t for t in self._pacer_old_threads if t.is_alive()]
            if (
                self._pacer_thread is not None
                and self._pacer_thread.is_alive()
                and not self._pacer_stop.is_set()
            ):
                return
            # One replacement is enough. Repeated restarts must not leak senders.
            if len(self._pacer_old_threads) >= 2 or global_stuck_exhausted():
                return
            with self._move_stats_lock:
                self._pacer_gen += 1
                gen = self._pacer_gen
            stop_ev = threading.Event()
            wake_ev = threading.Event()
            self._pacer_stop = stop_ev
            self._pacer_wake = wake_ev
            self._pacer_target = (0.0, 0.0, 0.0, False)
            thread = threading.Thread(
                target=self._look_pacer_loop,
                args=(gen, stop_ev, wake_ev),
                name=f"petitpad-look-pacer-g{gen}",
                daemon=True,
            )
            self._pacer_thread = thread
            thread.start()

    def stop_look_pacer(self) -> None:
        """安全停止当前代次 500Hz 视角线程；即使旧线程底层阻塞超时，也不会在重启后恢复发包或污染新代统计。"""
        with self._pacer_lock:
            self._pacer_target = (0.0, 0.0, 0.0, False)
            with self._move_stats_lock:
                self._pacer_gen += 1
            self._pacer_stop.set()
            self._pacer_wake.set()
            thread = self._pacer_thread
            self._pacer_thread = None
            if thread is not None and thread.is_alive():
                self._pacer_old_threads.append(thread)
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=0.5)
        if thread is not None and thread.is_alive():
            register_stuck_thread(thread)
        with self._pacer_lock:
            self._pacer_old_threads[:] = [t for t in self._pacer_old_threads if t.is_alive()]

    def set_look_velocity(
        self, vx: float, vy: float, *, allow_any_window: bool = False
    ) -> None:
        """更新右摇杆目标角速度（像素/秒），带 45ms 看门狗过期保护。"""
        if vx == 0.0 and vy == 0.0:
            self._pacer_target = (0.0, 0.0, 0.0, False)
            return
        now = time.perf_counter()
        _, _, previous_deadline, _ = self._pacer_target
        self._pacer_target = (
            float(vx),
            float(vy),
            now + LOOK_PACER_WATCHDOG_SECONDS,
            bool(allow_any_window),
        )
        # 比较必须在发布后进行，线程可能在取得 now 后被抢占至旧目标过期。
        if time.perf_counter() >= previous_deadline:
            self._pacer_wake.set()

    def begin_motor_poll(self, windows, slot: int) -> None:
        target = self._pacer_target
        now = time.perf_counter()
        if not target[3] and now < target[2]:
            self._motor_poll = (target, windows, slot, now)

    def end_motor_poll(self) -> None:
        self._motor_poll = None

    def _waiting_on_motor(self, target, now: float) -> bool:
        # Only bridge a slow write overlapping the same in-game input poll.
        # Neither a new target nor another slot can renew the original deadline.
        poll = self._motor_poll
        if poll is None or poll[0] is not target:
            return False
        _, windows, slot, started = poll
        if now >= target[2] - LOOK_PACER_WATCHDOG_SECONDS + LOOK_MOTOR_OVERLAP_LIMIT:
            return False
        window = windows.get(slot)
        if window is None:
            return False
        begin, end = window
        return (end is None or now - end <= .003) and (
            (now if end is None else end) - max(started, begin) >= .008)

    def limit_look_gap(self) -> None:
        """保留最后有效速度，按原采样时间缩短保护期限，不刷新看门狗。"""
        vx, vy, expires, any_win = self._pacer_target
        cutoff = expires - LOOK_PACER_WATCHDOG_SECONDS + LOOK_GAP_LIMIT_SECONDS
        if any_win or time.perf_counter() >= cutoff:
            self.set_look_velocity(0.0, 0.0)
        else:
            self._pacer_target = (vx, vy, cutoff, False)

    def _look_pacer_loop(
        self,
        gen: int | None = None,
        stop_ev: threading.Event | None = None,
        wake_ev: threading.Event | None = None,
    ) -> None:
        if gen is None:
            gen = self._pacer_gen
        if stop_ev is None:
            stop_ev = self._pacer_stop
        if wake_ev is None:
            wake_ev = self._pacer_wake
        self._pacer_tls.gen = gen
        try:
            self._look_pacer_loop_body(gen, stop_ev, wake_ev)
        finally:
            self._pacer_tls.gen = None

    def _look_pacer_loop_body(
        self,
        gen: int,
        stop_ev: threading.Event,
        wake_ev: threading.Event,
    ) -> None:
        if KERNEL32 is not None:
            try:
                KERNEL32.SetThreadPriority(KERNEL32.GetCurrentThread(), 2)  # THREAD_PRIORITY_HIGHEST
            except OSError:
                pass
        cur_vx = 0.0
        cur_vy = 0.0
        carry_x = 0.0
        carry_y = 0.0
        last_dx = 0.0
        last_dy = 0.0
        last_t = 0.0
        last_emit_at = 0.0
        deadline = time.perf_counter()
        while not stop_ev.is_set() and self._pacer_gen == gen:
            target = self._pacer_target
            tvx, tvy, expires, any_win = target
            now = time.perf_counter()
            if now >= expires and not self._waiting_on_motor(target, now):
                if tvx != 0.0 or tvy != 0.0:
                    with self._move_stats_lock:
                        if self._pacer_gen != gen:
                            break
                        self.look_interrupt_count += 1
                tvx = 0.0
                tvy = 0.0
            if tvx == 0.0 and tvy == 0.0:
                cur_vx = 0.0
                cur_vy = 0.0
                carry_x = 0.0
                carry_y = 0.0
                last_dx = 0.0
                last_dy = 0.0
                last_t = 0.0
                last_emit_at = 0.0
                wake_ev.clear()
                # 先清信号再核对快照，避免在进入等待前丢失恢复帧或停止信号。
                if target is self._pacer_target and not stop_ev.is_set() and self._pacer_gen == gen:
                    wake_ev.wait(0.05)
                deadline = time.perf_counter()
                continue
            # 正在执行右上角场景按钮绝对坐标点击时暂不叠加相对位移，防止偏移点击落点
            if self._context_click_target is not None or self._context_alt_job is not None:
                last_t = now
                last_emit_at = 0.0
                time.sleep(LOOK_PACER_INTERVAL)
                deadline = time.perf_counter()
                continue
            if not any_win and USER32 is not None:
                fg = int(USER32.GetForegroundWindow() or 0)
                ok_hwnd = self._fg_ok_hwnd or int(_game_hwnd_cache or 0)
                if not fg or (ok_hwnd and fg != ok_hwnd):
                    cur_vx = 0.0
                    cur_vy = 0.0
                    carry_x = 0.0
                    carry_y = 0.0
                    last_dx = 0.0
                    last_dy = 0.0
                    last_t = 0.0
                    last_emit_at = 0.0
                    time.sleep(LOOK_PACER_INTERVAL)
                    deadline = time.perf_counter()
                    continue

            if last_t <= 0.0:
                sub_dt = LOOK_PACER_INTERVAL
            else:
                elapsed = now - last_t
                if elapsed <= 0.0:
                    time.sleep(LOOK_PACER_INTERVAL)
                    deadline = time.perf_counter()
                    continue
                sub_dt = min(LOOK_PACER_MAX_DT, elapsed)
            last_t = now
            if cur_vx == 0.0 and cur_vy == 0.0:
                cur_vx = tvx
                cur_vy = tvy
            else:
                # 快速反向立即截断旧方向速度与残余，彻底消除反向拖尾
                if cur_vx * tvx < 0.0:
                    cur_vx = 0.0
                    carry_x = 0.0
                if cur_vy * tvy < 0.0:
                    cur_vy = 0.0
                    carry_y = 0.0
                alpha = 1.0 - math.exp(-sub_dt / LOOK_PACER_GLIDE_TAU)
                cur_vx += (tvx - cur_vx) * alpha
                cur_vy += (tvy - cur_vy) * alpha
                if tvx == 0.0 and abs(cur_vx) < 1.0:
                    cur_vx = 0.0
                if tvy == 0.0 and abs(cur_vy) < 1.0:
                    cur_vy = 0.0

            step_x = cur_vx * sub_dt
            step_y = cur_vy * sub_dt
            if step_x == 0.0 and step_y == 0.0:
                carry_x = 0.0
                carry_y = 0.0
                last_dx = 0.0
                last_dy = 0.0
                dx = 0
                dy = 0
            else:
                if step_x == 0.0:
                    carry_x = 0.0
                    last_dx = 0.0
                    dx = 0
                else:
                    if last_dx * step_x < 0.0:
                        carry_x = 0.0
                    last_dx = step_x
                    total_x = carry_x + step_x
                    dx = _quantize_axis(total_x, step_x)
                    carry_x = total_x - dx

                if step_y == 0.0:
                    carry_y = 0.0
                    last_dy = 0.0
                    dy = 0
                else:
                    if last_dy * step_y < 0.0:
                        carry_y = 0.0
                    last_dy = step_y
                    total_y = carry_y + step_y
                    dy = _quantize_axis(total_y, step_y)
                    carry_y = total_y - dy

            if dx or dy:
                if stop_ev.is_set() or self._pacer_gen != gen:
                    break
                moved = self._move(dx, dy)
                # SendInput 可能在驱动中阻塞后才返回；返回后必须再次核验代次，
                # 严禁旧代次线程在重启后污染新代次的间隔缓冲或中断计数。
                with self._move_stats_lock:
                    if stop_ev.is_set() or self._pacer_gen != gen:
                        break
                    if moved:
                        if last_emit_at > 0.0 and now > last_emit_at:
                            self._look_intervals_ms.append((now - last_emit_at) * 1000.0)
                        last_emit_at = now
                    else:
                        # 模拟鼠标被系统拒绝（如 UIPI 错误码 5）：不得计入正常投递间隔，且必须记为中断。
                        self.look_interrupt_count += 1
                        last_emit_at = 0.0

            deadline += LOOK_PACER_INTERVAL
            after = time.perf_counter()
            if after - deadline > LOOK_PACER_INTERVAL * 2.0:
                deadline = after
            rem = deadline - after
            if rem > 0.0002:
                time.sleep(rem)

    def _is_target_foreground(self, ts: float) -> bool:
        """热路径前台校验：同一 (hwnd, pid) 在 500ms 内免重复 OpenProcess/GetWindowTextW。"""
        if is_game_foreground is not _DEFAULT_IS_GAME_FOREGROUND or USER32 is None:
            return is_game_foreground()
        fg = int(USER32.GetForegroundWindow() or 0)
        if not fg:
            self._fg_ok_hwnd = 0
            self._fg_ok_pid = 0
            return False
        pid = wintypes.DWORD(0)
        try:
            if hasattr(USER32, "GetWindowThreadProcessId"):
                USER32.GetWindowThreadProcessId(wintypes.HWND(fg), ctypes.byref(pid))
        except Exception:
            pid = wintypes.DWORD(0)
        if (
            fg == self._fg_ok_hwnd
            and pid.value
            and pid.value == self._fg_ok_pid
            and ts < self._fg_ok_until
        ):
            return True
        # Focus can change during process/title lookup. Never cache a verdict
        # about the new foreground window against the previous handle.
        ok = is_game_foreground() and int(USER32.GetForegroundWindow() or 0) == fg
        if ok:
            self._fg_ok_hwnd = fg
            self._fg_ok_pid = int(pid.value)
            self._fg_ok_until = ts + _FG_FAST_TTL_SECONDS
        else:
            self._fg_ok_hwnd = 0
            self._fg_ok_pid = 0
            self._fg_ok_until = 0.0
        return ok

    def foreground_client_size(self) -> tuple[int, int]:
        """前台窗口客户区 (宽, 高)，物理像素（本进程已 DPI aware）。

        用于把基准 1917×1198 的格距分别等比换算到当前窗口 / 分辨率。
        只查询 Win32 窗口句柄，不读取游戏进程内存、不注入、不截图。
        """
        if USER32 is None:
            return (0, 0)
        try:
            hwnd = int(USER32.GetForegroundWindow() or 0)
            if not hwnd:
                return (0, 0)
            rect = wintypes.RECT()
            if not USER32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
                return (0, 0)
            return (max(0, int(rect.right - rect.left)), max(0, int(rect.bottom - rect.top)))
        except Exception:
            return (0, 0)

    def foreground_client_width(self) -> int:
        """兼容旧调用：只返回客户区宽度。"""
        return self.foreground_client_size()[0]

    def cursor_visible(self) -> bool:
        """系统鼠标光标是否可见：游戏菜单里通常显示光标，自由行走时隐藏。

        这是系统级 Win32 查询（GetCursorInfo），不读游戏进程、不做屏幕截图识别。
        带内核反作弊或自绘光标的游戏可能不准，故只作为辅助信号并可在工作台关闭。
        """
        if USER32 is None:
            return False
        try:
            info = CURSORINFO()
            info.cbSize = ctypes.sizeof(CURSORINFO)
            if not USER32.GetCursorInfo(ctypes.byref(info)):
                return False
            return bool(info.flags & 0x00000001)  # CURSOR_SHOWING
        except Exception:
            return False

    @staticmethod
    def _describe_input(item: INPUT) -> str:
        if item.type == INPUT_KEYBOARD:
            vk = int(item.ki.wVk)
            name = VK_NAMES.get(vk, f"VK_0x{vk:02X}")
            return f"KEY_{'UP' if (item.ki.dwFlags & KEYEVENTF_KEYUP) else 'DOWN'} {name}"
        if item.type == INPUT_MOUSE:
            flags = int(item.mi.dwFlags)
            if flags & MOUSEEVENTF_LEFTDOWN:
                return "MOUSE_LEFT_DOWN"
            if flags & MOUSEEVENTF_LEFTUP:
                return "MOUSE_LEFT_UP"
            if flags & MOUSEEVENTF_RIGHTDOWN:
                return "MOUSE_RIGHT_DOWN"
            if flags & MOUSEEVENTF_RIGHTUP:
                return "MOUSE_RIGHT_UP"
            if flags & MOUSEEVENTF_MIDDLEDOWN:
                return "MOUSE_MIDDLE_DOWN"
            if flags & MOUSEEVENTF_MIDDLEUP:
                return "MOUSE_MIDDLE_UP"
            if flags & MOUSEEVENTF_WHEEL:
                return "MOUSE_WHEEL"
            if flags & MOUSEEVENTF_MOVE:
                return f"MOUSE_MOVE({item.mi.dx},{item.mi.dy})"
        return "INPUT"

    def _record_move(self, ok: bool, err: int, *, pacer_gen: int | None = None) -> bool:
        # 同步回退和视角线程共享移动结果。锁只保护计数，不跨 SendInput 或回调。
        # 若来自旧代次视角线程的迟到返回（pacer_gen != _pacer_gen），直接丢弃绝不污染新代状态！
        with self._move_stats_lock:
            if pacer_gen is not None and pacer_gen != self._pacer_gen:
                return False
            if ok:
                self._move_accepted += 1
                self._move_last_accepted_at = time.monotonic()
                self._move_last_ok = True
                self._move_consecutive_failures = 0
                self._move_fail_since = None
            else:
                now_m = time.monotonic()
                self._move_rejected += 1
                self._move_rejection_error = err
                self._move_last_rejected_at = now_m
                self._move_last_ok = False
                self._move_consecutive_failures += 1
                if self._move_fail_since is None:
                    self._move_fail_since = now_m
            return True

    def _send(self, item: INPUT, *, update_status: bool = True) -> bool:
        if USER32 is None:
            return False
        # 同步按键和点击依旧串行；500Hz 独立视角线程只发相对位移（update_status=False），
        # 完全无锁直达 SendInput 且使用独立统计字段，彻底避免与钓鱼按键/左键点击锁竞争。
        if update_status:
            with self._send_lock:
                ctypes.set_last_error(0)
                sent = USER32.SendInput(1, ctypes.byref(item), ctypes.sizeof(INPUT))
                err = ctypes.get_last_error() if sent != 1 else 0
                ok = sent == 1
                self.last_send_ok = ok
                self.last_error = err
                if not ok and not self._frame_send_failed:
                    self.frame_send_error = err
                    self._frame_send_failed = True
                channel = _send_channel(item)
                if channel == "look_channel":
                    self._record_move(ok, err)
                else:
                    with self._stats_lock:
                        self._channels[channel].record(ok, err)
            trace_cb = self.on_send_event
            if trace_cb is not None:
                try:
                    trace_cb(self._describe_input(item), ok, err)
                except Exception:
                    pass
        else:
            pacer_gen = getattr(self._pacer_tls, "gen", None)
            if pacer_gen is not None and pacer_gen != self._pacer_gen:
                return False
            ctypes.set_last_error(0)
            sent = USER32.SendInput(1, ctypes.byref(item), ctypes.sizeof(INPUT))
            err = ctypes.get_last_error() if sent != 1 else 0
            ok = sent == 1
            if not self._record_move(ok, err, pacer_gen=pacer_gen):
                # 旧代次视角线程在 SendInput 阻塞后迟到返回：不污染新代统计也不触发回调
                return False
        if not ok:
            return False
        cb = self.on_synthetic_output
        if cb is not None:
            try:
                cb()
            except Exception:
                pass
        return True

    def _key(self, vk: int, down: bool) -> bool:
        """发送一次按键/松键事件，返回 SendInput 是否成功（H3）。

        调用方据此决定是否提交内部状态：失败时不得把「按下/释放」记为已完成，
        否则下一帧不会重试（按下丢失）或内部已清空但游戏仍认为键按着（松手卡键）。
        """
        scan = int(USER32.MapVirtualKeyW(vk, 0)) if USER32 else 0
        flags = KEYEVENTF_SCANCODE | (0 if down else KEYEVENTF_KEYUP)
        # 方向键带扩展键标志，且 wVk 必须给虚拟键码（不能为 0），
        # 否则 Unity InputSystem 读不到 / 当成小键盘数字。
        if vk in ARROW_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        item = INPUT(type=INPUT_KEYBOARD)
        item.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=PETITPAD_EXTRA_INFO)
        return self._send(item)

    def _mouse_button(self, which: str, down: bool) -> bool:
        """发送鼠标按键事件，返回 SendInput 是否成功（H3）。"""
        if which == "left":
            flags = MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP
        elif which == "right":
            flags = MOUSEEVENTF_RIGHTDOWN if down else MOUSEEVENTF_RIGHTUP
        else:
            flags = MOUSEEVENTF_MIDDLEDOWN if down else MOUSEEVENTF_MIDDLEUP
        item = INPUT(type=INPUT_MOUSE)
        item.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=PETITPAD_EXTRA_INFO)
        sent = self._send(item)
        if sent and which == "left" and not down:
            self.last_left_up = self.release_reason
        return sent

    @property
    def _left_clicks_pending(self) -> int:
        return len(self._clicks["left"]) + int(self._context_click_target is not None)

    @property
    def _right_clicks_pending(self) -> int:
        return len(self._clicks["right"])

    def _queue_mouse_click(self, which: str, ts: float, action: str | None = None) -> None:
        queue = self._clicks[which]
        while queue and ts >= queue[0].expires:
            queue.popleft()
        if len(queue) < CLICK_QUEUE_LIMIT:
            point = cursor_pos() if action == "confirm_click" else None
            queue.append(_QueuedClick(ts + CLICK_RETRY_SECONDS, action, self._foreground_hwnd(), point))

    @staticmethod
    def _foreground_hwnd():
        get_window = getattr(USER32, "GetForegroundWindow", None)
        return get_window() if get_window else None

    def _cancel_context_click(self) -> None:
        self._context_click_target = None
        self._context_retry_until = None
        self._context_alt_job = None
        self._context_hwnd = None

    def _context_click_still_valid(self, ts: float) -> bool:
        target = self._context_click_target
        if target is None or (self._context_retry_until is not None and ts >= self._context_retry_until):
            return False
        if self._context_hwnd is not None and self._foreground_hwnd() != self._context_hwnd:
            return False
        if self._context_alt_job and VK["LALT"] not in self._keys:
            return False
        if (self._context_alt_job or self._context_hwnd is not None) and not self.cursor_visible():
            return False
        bounds, x, y = target
        if foreground_game_client() != bounds:
            return False
        try:
            cx, cy = cursor_pos()
        except (OSError, ValueError, TypeError):
            return False
        # 运行期允许 2px 的取整 / DPI 误差；明显位移则宁可取消也不点错。
        return abs(cx - x) <= 2 and abs(cy - y) <= 2

    def _sync_mouse_clicks(self, which: str, ts: float, held_down: bool) -> None:
        """消费切换式 click 队列：保证每次点击都有独立的 down 与 up。

        held_down 表示该鼠标键同时被某个 hold 动作按住（如鼠标左键的「使用工具」），
        此时不发送 click 脉冲并**丢弃积压**：hold 的持续按住优先，积压的切换点击
        在按住状态下发出只会与 hold 打架（等效一次无效点击），保留反而会在松手
        后突然补发。
        """
        attr = "_right" if which == "right" else "_left"
        queue = self._clicks[which]
        until_attr = f"_{which}_pulse_until"
        released_attr = f"_{which}_click_released_at"
        is_down = getattr(self, attr)
        while queue and ts >= queue[0].expires:
            queue.popleft()
        if held_down:
            if which == "left":
                self._cancel_context_click()
            queue.clear()
            setattr(self, until_attr, 0.0)
            if not is_down and self._mouse_button(which, True):
                setattr(self, attr, True)
            return

        if is_down:
            # 已成功按下的按钮必须持续重试释放，不受待发点击有效期限制。
            if ts >= getattr(self, until_attr) and self._mouse_button(which, False):
                setattr(self, attr, False)
                setattr(self, released_attr, ts)
            return

        context = which == "left" and self._context_click_target is not None
        if not (context or queue) or ts - getattr(self, released_attr) < CLICK_GAP_SECONDS:
            return
        if context:
            if not self._context_click_still_valid(ts):
                self._cancel_context_click()
                return
        else:
            click = queue[0]
            if click.hwnd is not None and self._foreground_hwnd() != click.hwnd:
                queue.popleft()
                return
            if click.point is not None:
                x, y = cursor_pos()
                if abs(x - click.point[0]) > 2 or abs(y - click.point[1]) > 2:
                    queue.popleft()
                    return
        if self._mouse_button(which, True):
            setattr(self, attr, True)
            setattr(self, until_attr, ts + TAP_HOLD_SECONDS)
            if context:
                self._context_click_target = None
                self._context_retry_until = None
                self.frame_clicks.add("context_exit")
            else:
                action = queue.popleft().action
                if action:
                    self.frame_clicks.add(action)
        elif context:
            if self._context_retry_until is None:
                self._context_retry_until = ts + CONTEXT_CLICK_RETRY_SECONDS
        else:
            queue[0].attempts += 1
            if queue[0].attempts >= CLICK_RETRY_MAX_ATTEMPTS:
                queue.popleft()

    def _move(self, dx: int, dy: int) -> bool:
        """相对位移：仅用于行走态右摇杆转视角 / 触控板手势。

        采用确定性四舍五入 + 小数余量累加量化，500Hz 视角线程走无锁直发路径。
        """
        if not dx and not dy:
            return False
        item = INPUT(type=INPUT_MOUSE)
        item.mi = MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=MOUSEEVENTF_MOVE, time=0, dwExtraInfo=PETITPAD_EXTRA_INFO)
        # stop 可能已替换线程引用，旧线程仍须经过代次检查，不能回退到同步通道。
        from_pacer = (getattr(self._pacer_tls, "gen", None) is not None
                      or threading.current_thread() is self._pacer_thread)
        return self._send(item, update_status=not from_pacer)

    def _move_absolute(self, x: int, y: int) -> bool:
        """把光标移动到虚拟桌面上的物理坐标（SendInput 归一化到 0..65535）。"""
        vx, vy, vw, vh = virtual_desktop()
        nx = round((x - vx) * 65535 / max(1, vw - 1))
        ny = round((y - vy) * 65535 / max(1, vh - 1))
        nx = max(0, min(65535, nx))
        ny = max(0, min(65535, ny))
        item = INPUT(type=INPUT_MOUSE)
        item.mi = MOUSEINPUT(
            dx=nx, dy=ny, mouseData=0,
            dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
            time=0, dwExtraInfo=PETITPAD_EXTRA_INFO,
        )
        return self._send(item)

    def _click_context_button(
        self,
        *,
        ts: float | None = None,
        right_h: float = CONTEXT_BUTTON_RIGHT_H,
        top_h: float = CONTEXT_BUTTON_TOP_H,
    ) -> None:
        """点游戏右上角手机形/离开按钮：星海=回家、拜访星球=离开、普通场景=手机。

        3D 锁光标探索态下（cursor_visible()==False）会先按住 LALT 等待游戏放出光标，
        再移动光标并点击、最后松开 LALT，彻底避免「视角抖一下、鼠标闪一下就消失、点击被取消」。
        2D 菜单界面光标已可见时直接移动点击，无多余 Alt 闪烁。
        """
        if self._context_alt_job or self._left or self._left_clicks_pending:
            return
        hwnd = self._foreground_hwnd()
        bounds = foreground_game_client()
        if bounds is None or self._foreground_hwnd() != hwnd:
            return
        self._context_hwnd = hwnd
        x, y = resolve_context_button_pos(bounds, right_h=right_h, top_h=top_h)
        # 仅在真实 Win32 环境下检测到光标隐藏（3D 锁视角）且带时间戳时启用 Alt 解锁状态机；
        # 2D 界面光标已显示或无 USER32 的单测直发移动+点击。
        if USER32 is not None and ts is not None and not self.cursor_visible():
            self._context_alt_job = {
                "phase": "alt_wait",
                "deadline": float(ts) + CONTEXT_ALT_JOB_TIMEOUT_SECONDS,
                "until": float(ts) + CONTEXT_ALT_WAIT_SECONDS,
                "alt_confirmed_at": None,
                "bounds": bounds,
                "x": x,
                "y": y,
            }
            return
        if self._move_absolute(x, y):
            self._context_click_target = (bounds, x, y)
            self._context_retry_until = ts + CONTEXT_CLICK_RETRY_SECONDS if ts is not None else None

    def _advance_context_alt_job(self, ts: float) -> bool:
        """先确认 Alt 成功按下并等光标出现，按下鼠标后仍须完成松开。"""
        job = self._context_alt_job
        if job is None:
            return False
        if (foreground_game_client() != job["bounds"]
                or (self._context_hwnd is not None and self._foreground_hwnd() != self._context_hwnd)):
            self._cancel_context_click()
            return False
        # 左键松开由独立状态重试，不能让它无限延长临时 Alt 的持有时间。
        if ts >= job["deadline"]:
            self._cancel_context_click()
            return False
        if job["phase"] == "alt_wait":
            if self._left or self._left_clicks_pending:
                self._cancel_context_click()
                return False
            if VK["LALT"] not in self._keys:
                job["alt_confirmed_at"] = None
                return True
            if job["alt_confirmed_at"] is None:
                job["alt_confirmed_at"] = ts
                job["until"] = ts + CONTEXT_ALT_WAIT_SECONDS
            if ts < job["until"] or not self.cursor_visible():
                return True
            x, y = job["x"], job["y"]
            if not self._move_absolute(x, y):
                self._cancel_context_click()
                return False
            self._context_click_target = (job["bounds"], x, y)
            self._context_retry_until = min(job["deadline"], ts + CONTEXT_CLICK_RETRY_SECONDS)
            job["phase"] = "click_hold"
            job["until"] = ts + TAP_HOLD_SECONDS + CONTEXT_ALT_RELEASE_GRACE
            return True
        if self._left or self._context_click_target is not None or ts < job["until"]:
            return True
        self._cancel_context_click()
        return False

    def _wheel(self, direction: int) -> bool:
        """发送一格鼠标滚轮（direction>0 向上，<0 向下）。

        mouseData 用 WHEEL_DELTA 的正负补码表示滚动方向与格数；不触碰键盘、
        不做全局光标隐藏，只是一次标准 SendInput 滚轮事件。
        """
        delta = WHEEL_DELTA if direction > 0 else -WHEEL_DELTA
        item = INPUT(type=INPUT_MOUSE)
        item.mi = MOUSEINPUT(
            dx=0, dy=0,
            mouseData=delta & 0xFFFFFFFF,
            dwFlags=MOUSEEVENTF_WHEEL,
            time=0, dwExtraInfo=PETITPAD_EXTRA_INFO,
        )
        ok = self._send(item)
        if ok:
            if direction > 0:
                self.wheel_up_sent += 1
            else:
                self.wheel_down_sent += 1
            self.last_wheel_at = time.monotonic()
        return ok

    def wheel_test(self, direction: int = 1, count: int = 3) -> bool:
        """界面「滚轮测试」：绕过前台判断连发数格，用于确认注入链路本身是否可用。

        只用于诊断；不影响正常节流状态。返回是否每一格都发送成功。
        """
        ok = True
        steps = max(1, min(10, int(count)))
        for i in range(steps):
            if not self._wheel(direction):
                ok = False
            if i + 1 < steps:
                time.sleep(0.04)
        return ok

    def send_stats(self) -> dict:
        now = time.monotonic()

        def age(stamp):
            return None if stamp is None else round(max(0., now - stamp), 2)

        with self._stats_lock:
            channels = {name: dict(accepted=c.accepted, rejected=c.rejected,
                                   accepted_age=age(c.last_accepted), rejected_age=age(c.last_rejected),
                                   error=c.error, ok=c.ok) for name, c in self._channels.items()}
            failed = [(c.last_rejected, c.error) for c in self._channels.values() if not c.ok]
            last_acc = max((c.last_accepted for c in self._channels.values() if c.last_accepted is not None), default=None)
            last_rej, err = max(((c.last_rejected, c.error) for c in self._channels.values()
                                 if c.last_rejected is not None), default=(None, 0))
        with self._move_stats_lock:
            acc, rej = self._move_last_accepted_at, self._move_last_rejected_at
            channels["look_channel"] = dict(
                accepted=self._move_accepted, rejected=self._move_rejected,
                accepted_age=age(acc), rejected_age=age(rej), error=self._move_rejection_error,
                ok=self._move_last_ok, consecutive_failures=self._move_consecutive_failures,
                fail_duration_sec=age(self._move_fail_since) or 0.0,
            )
            if not self._move_last_ok:
                failed.append((rej or 0., self._move_rejection_error))
            if acc is not None and (last_acc is None or acc > last_acc):
                last_acc = acc
            if rej is not None and (last_rej is None or rej > last_rej):
                last_rej, err = rej, self._move_rejection_error
        return dict(ok=not failed, active_error=max(failed)[1] if failed else 0,
                    accepted=sum(c["accepted"] for c in channels.values()),
                    rejected=sum(c["rejected"] for c in channels.values()),
                    accepted_age=age(last_acc), rejected_age=age(last_rej), error=err, **channels)

    def look_stats(self, channel: dict | None = None) -> dict:
        """视角输出间隔与相对位移发送结果。"""
        if channel is None:
            channel = self.send_stats()["look_channel"]
        base = {k: channel[k] for k in ("accepted", "rejected", "consecutive_failures", "fail_duration_sec", "ok")}
        base["last_error"] = channel["error"]
        samples = sorted(self._look_intervals_ms)
        if not samples:
            return {
                "count": 0,
                "p50_ms": None,
                "p95_ms": None,
                "p99_ms": None,
                "max_ms": None,
                "interrupts": self.look_interrupt_count,
                **base,
            }
        n = len(samples)
        return {
            "count": n,
            "p50_ms": round(samples[n // 2], 3),
            "p95_ms": round(samples[min(n - 1, int(n * 0.95))], 3),
            "p99_ms": round(samples[min(n - 1, int(n * 0.99))], 3),
            "max_ms": round(samples[-1], 3),
            "interrupts": self.look_interrupt_count,
            **base,
        }

    def wheel_stats(self) -> dict:
        return {
            "wheel_up_sent": self.wheel_up_sent,
            "wheel_down_sent": self.wheel_down_sent,
            "last_wheel_at": self.last_wheel_at,
        }

    def has_pending_release(self) -> bool:
        """是否仍有未确认送达的松键 / 松鼠标事件。"""
        return bool(self._keys or self._left or self._right or self._middle)

    def has_pending_jobs(self) -> bool:
        """是否有待执行的延迟/排队任务（两阶段聊天 Enter、场景点击、脉冲或连点队列）。"""
        return bool(
            self._pending_enter_job is not None
            or self._context_alt_job is not None
            or self._context_click_target is not None
            or self._key_pulse_until
            or self._key_pulse_queue
            or self._left_clicks_pending > 0
            or self._right_clicks_pending > 0
        )

    def release_all_bounded(self, attempts: int = 3) -> bool:
        """退出时的有界松键尝试；返回是否全部释放成功。"""
        for _ in range(max(1, attempts)):
            self.release_all()
            if not self.has_pending_release():
                return True
        return False

    def _queue_key_pulse(self, vks: tuple[int, ...], until: float) -> None:
        if not vks:
            return
        if len(self._key_pulse_queue) >= KEY_PULSE_QUEUE_LIMIT:
            self._key_pulse_queue.pop(0)
        self._key_pulse_queue.append((vks, until))

    def _enter_is_pending_or_active(self) -> bool:
        """Only Enter counts as a chat pulse."""
        safe_vks = (VK["ENTER"],)
        if self._pending_enter_job and VK["ENTER"] in self._pending_enter_job["vks"]:
            return True
        if any(vk in self._key_pulse_until for vk in safe_vks):
            return True
        return any(any(vk in vks for vk in safe_vks) for vks, _until in self._key_pulse_queue)

    def cancel_pending_enter(self) -> None:
        """立即取消尚未发送或排队中的 Enter 任务（供改键、解绑聊天或复位时调用）。"""
        enter_vk = VK["ENTER"]
        self._pending_enter_job = None
        self._key_pulse_until.pop(enter_vk, None)
        self._key_pulse_queue = [
            (vks, until) for vks, until in self._key_pulse_queue if enter_vk not in vks
        ]
        if enter_vk in self._keys:
            if self._key(enter_vk, False):
                self._keys.discard(enter_vk)

    def _schedule_enter_pulse(self, vks: tuple[int, ...], ts: float, *, alt_requested: bool) -> None:
        """安排包含 ENTER 的按键脉冲，确保与 LALT 释放之间有足够帧间隔，杜绝 Alt+Enter 变视窗。"""
        # 聊天优先于 3D 场景按钮的临时 Alt 解锁任务，立刻取消后者避免争抢 LALT。
        self._cancel_context_click()
        alt_down_now = VK["LALT"] in self._keys
        alt_recent = (
            self._lalt_released_at >= 0.0
            and 0.0 <= (ts - self._lalt_released_at) < ENTER_ALT_PRE_DELAY_SECONDS
        )
        if VK["ESC"] in vks and (alt_down_now or alt_requested or alt_recent):
            # Esc 场景：Alt+Esc 会切换 Windows 窗口使游戏失焦，风险高于 Enter。
            # 同帧先真实抬起程序持有的 LALT，再把 Esc 放入本帧脉冲，使 _sync_keys
            # 的「先松后按」顺序保证 Esc 按下时 LALT 已不在按下态；随后设置宽限
            # 窗口阻止重按 LALT，杜绝跨帧补发形成 Alt+Esc。
            if alt_down_now and not self.release_alt(now=ts):
                self._pending_enter_job = dict(vks=vks, created_at=ts,
                                               ready_at=ts + ENTER_ALT_PRE_DELAY_SECONDS)
                return
            self._enter_alt_suppress_until = max(
                self._enter_alt_suppress_until,
                ts + TAP_HOLD_SECONDS + ENTER_ALT_POST_GRACE_SECONDS,
            )
            for vk in vks:
                self._key_pulse_until[vk] = ts + TAP_HOLD_SECONDS
            self._pending_enter_job = None
            return
        if alt_down_now or alt_requested or alt_recent:
            ready_at = (
                ts + ENTER_ALT_PRE_DELAY_SECONDS
                if (alt_down_now or alt_requested)
                else self._lalt_released_at + ENTER_ALT_PRE_DELAY_SECONDS
            )
            self._pending_enter_job = {"vks": vks, "ready_at": ready_at, "created_at": ts}
            self._enter_alt_suppress_until = max(
                self._enter_alt_suppress_until,
                ready_at + TAP_HOLD_SECONDS + ENTER_ALT_POST_GRACE_SECONDS,
            )
            return
        self._enter_alt_suppress_until = max(
            self._enter_alt_suppress_until,
            ts + TAP_HOLD_SECONDS + ENTER_ALT_POST_GRACE_SECONDS,
        )
        self._queue_key_pulse(vks, ts + TAP_HOLD_SECONDS)

    def _advance_pending_enter(self, ts: float) -> None:
        """推进两阶段聊天 Enter：必须等 LALT 确认抬起且满安全间隔后才真正入队按下 ENTER。"""
        job = self._pending_enter_job
        if job is None:
            return
        created_at = float(job.get("created_at", ts))
        if ts - created_at > ENTER_PENDING_MAX_AGE_SECONDS:
            # 超过安全等待窗口（如 LALT 异常未释放）：直接作废，绝不跨场景补发旧 Enter。
            self._pending_enter_job = None
            return
        if VK["LALT"] in self._keys:
            # LALT 尚未成功抬起（例如上帧 SendInput 失败），继续顺延等待，绝不带 Alt 发 Enter。
            job["ready_at"] = ts + ENTER_ALT_PRE_DELAY_SECONDS
            return
        if ts < job["ready_at"]:
            return
        vks = job["vks"]
        self._pending_enter_job = None
        if VK["ESC"] in vks:
            # Esc 一旦确认 LALT 已抬起且过了安全间隔，就立即在当前帧按下：
            # 直接写入 _key_pulse_until，使本帧 _sync_keys 即可发出，无需再等一次
            # 队列启动帧（Enter 保持原两阶段队列语义，避免影响聊天输入时序）。
            for vk in vks:
                self._key_pulse_until[vk] = ts + TAP_HOLD_SECONDS
        else:
            self._queue_key_pulse(vks, ts + TAP_HOLD_SECONDS)
        self._enter_alt_suppress_until = max(
            self._enter_alt_suppress_until,
            ts + TAP_HOLD_SECONDS + ENTER_ALT_POST_GRACE_SECONDS,
        )

    def release_alt(self, *, now: float | None = None, suppress_seconds: float = 0.0) -> bool:
        """立即释放 LALT（并取消 3D 场景按钮的临时 Alt 持有），供物理键盘打字/退出鼠标模式调用。"""
        ts = time.monotonic() if now is None else float(now)
        self._cancel_context_click()
        if suppress_seconds > 0.0:
            self._enter_alt_suppress_until = max(self._enter_alt_suppress_until, ts + float(suppress_seconds))
        if VK["LALT"] not in self._keys:
            return True
        if self._key(VK["LALT"], False):
            self._keys.discard(VK["LALT"])
            self._lalt_released_at = ts
            return True
        return False

    def _advance_key_pulses(self, ts: float) -> None:
        """把到期的当前脉冲释放，再按最小间隔启动下一组独立脉冲。"""
        if self._key_pulse_until and ts >= max(self._key_pulse_until.values()):
            had_enter = VK["ENTER"] in self._key_pulse_until
            self._key_pulse_until.clear()
            self._key_pulse_released_at = ts
            if had_enter:
                self._enter_alt_suppress_until = max(
                    self._enter_alt_suppress_until,
                    ts + ENTER_ALT_POST_GRACE_SECONDS,
                )
        if self._key_pulse_until or not self._key_pulse_queue:
            return
        if ts - self._key_pulse_released_at < KEY_PULSE_GAP_SECONDS:
            return
        vks, _queued_until = self._key_pulse_queue.pop(0)
        # 延迟发出时重新开始完整按下时长，不能沿用排队时算好的截止时间，
        # 否则队列稍一积压新脉冲会在启动的同一帧立刻过期。
        self._key_pulse_until = {vk: ts + TAP_HOLD_SECONDS for vk in vks}
        if VK["ENTER"] in vks:
            self._enter_alt_suppress_until = max(
                self._enter_alt_suppress_until,
                ts + TAP_HOLD_SECONDS + ENTER_ALT_POST_GRACE_SECONDS,
            )

    def _sync_keys(self, wanted: set[int], *, ts: float | None = None) -> None:
        """把内部按键状态同步到系统，只有发送成功的事件才提交状态（H3）。

        - 按下失败：不加入 self._keys，下一帧会重新尝试按下（避免首次失败后永久丢失）。
        - 释放失败：保留在 self._keys，下一帧继续尝试释放（避免卡键）。
        - 释放优先于按下：同一帧里先松开不再需要的键，降低卡键风险。
        迭代用快照，避免在集合上边遍历边改。
        """
        for vk in list(self._keys - wanted):
            if self._key(vk, False):
                self._keys.discard(vk)
                if vk == VK["LALT"]:
                    self._lalt_released_at = time.monotonic() if ts is None else float(ts)
        if VK["LALT"] in self._keys:
            wanted.difference_update((VK["ENTER"], VK["ESC"], VK["Z"]))
        for vk in list(wanted - self._keys):
            if self._key(vk, True):
                self._keys.add(vk)
                if self.frame_key_downs is not None:
                    self.frame_key_downs.add(vk)

    def apply_actions(
        self,
        *,
        move_x: float,
        move_y: float,
        look_x: float,
        look_y: float,
        held_actions: frozenset[str],
        tapped_actions: frozenset[str],
        touch_mouse_dx: float = 0.0,
        touch_mouse_dy: float = 0.0,
        touch_left_tap: bool = False,
        menu_click: bool = False,
        touch_right_tap: bool = False,
        hold_alt_override: bool = False,
        context_button_right_h: float = CONTEXT_BUTTON_RIGHT_H,
        context_button_top_h: float = CONTEXT_BUTTON_TOP_H,
        dt: float = 0.0,
        allow_any_window: bool = False,
        now: float | None = None,
    ) -> bool:
        """把解析后的游戏动作与触控板鼠标事件同步到前景窗口。"""
        started = time.monotonic()
        ts = started if now is None else now
        # 每帧开始重置帧级发送健康度，供建造状态机等按「本帧全部发送成功」判定。
        self._frame_send_failed = False
        self.frame_send_error = 0
        self.frame_clicks.clear()
        self.frame_key_downs = set()
        if not allow_any_window and not self._is_target_foreground(ts):
            self.release_reason = "游戏失焦"
            # 失焦时：
            # 1) 取消所有待发送任务（如两阶段延迟 Enter、场景按钮 Alt 等待、脉冲/点击队列），
            #    避免几秒后切回游戏时突然补发旧回车或旧点击；
            # 2) 若仍有未确认送达的松键/松鼠标（has_pending_release），继续每帧重试直至释放干净。
            self.set_look_velocity(0.0, 0.0)
            if self.has_pending_release() or self.has_pending_jobs() or self.active:
                self.release_all()
            return False
        self.active = True

        # 1) 登记本帧新触发的一次性点按脉冲（非阻塞）
        for act_id in tapped_actions:
            spec = ACTIONS_BY_ID.get(act_id)
            if spec is None:
                continue
            if spec.output == "CONTEXT_BUTTON":
                self._click_context_button(
                    ts=ts,
                    right_h=context_button_right_h,
                    top_h=context_button_top_h,
                )
                continue
            if spec.output in ("WHEEL_UP", "WHEEL_DOWN"):
                # 点按滚轮必须每次都产生一格：星订单里快速点两下应该是两格。
                # 长按的节流 (_wheel_next_at) 只约束「按住不放」的连续滚动，
                # 绝不能吞掉独立的点按。点按方向由本次动作决定，并同步节流
                # 基准，避免同帧刚点完又因长按重复多滚一格。
                direction = 1 if spec.output == "WHEEL_UP" else -1
                if self._wheel(direction) is not False:
                    self._wheel_next_at = ts + WHEEL_REPEAT_SECONDS
                continue
            if spec.output == "mouse_left":
                self._queue_mouse_click("left", ts, act_id)
            elif spec.output == "mouse_right":
                # 冲刺是切换式（点一下开、再点一下关）：每次按下 LB 都必须产生
                # 一个完整独立的右键 click（down→up），绝不能用 max() 把两次
                # 点击合并成一次长按——否则「取消冲刺」那次点击会丢失，游戏
                # 卡在持续冲刺、方向被锁定。
                self._queue_mouse_click("right", ts, act_id)
            else:
                # 单键或组合键（Ctrl+Z / Ctrl+Shift+Z）：组合里所有 VK 同时
                # 进入脉冲窗口，_sync_keys 一并按住再一并释放。进队列而不是
                # 直接顺延旧脉冲，保证两次快速连按是两次完整快捷键。
                vks = resolve_output_vks(spec.output)
                if vks:
                    if VK["ENTER"] in vks or VK["ESC"] in vks:
                        # Enter 与 Esc 都必须与程序持有的 LALT 分离发送：
                        # Alt+Enter 会切全屏/窗口，Alt+Esc 会切换 Windows 窗口导致游戏失焦。
                        # _schedule_enter_pulse 内部对任意 vks 通用（先确认 LALT 抬起，
                        # 跨过安全帧间隔再入队），因此这里对 Esc 同样适用。
                        self._schedule_enter_pulse(
                            vks,
                            ts,
                            alt_requested=bool(hold_alt_override or self._context_alt_job is not None),
                        )
                    else:
                        self._queue_key_pulse(vks, ts + TAP_HOLD_SECONDS)

        if touch_left_tap:
            self._queue_mouse_click("left", ts, "confirm_click" if menu_click else None)
        if touch_right_tap:
            self._queue_mouse_click("right", ts)

        # 先于键盘/鼠标按键 SendInput 刷新 500Hz 视角目标速度，避免钓鱼按键（RT 左键、E/Space）
        # 的同步发送延迟影响视角线程目标更新与看门狗续期。
        pacer_on = self.pacer_active
        if pacer_on:
            self.set_look_velocity(
                look_x * LOOK_SPEED,
                -look_y * LOOK_SPEED,
                allow_any_window=allow_any_window,
            )

        # 2) 汇总本帧需要按住的所有键盘键
        wanted: set[int] = set()
        if move_y > MOVE_THRESHOLD:
            wanted.add(VK["W"])
        if move_y < -MOVE_THRESHOLD:
            wanted.add(VK["S"])
        if move_x < -MOVE_THRESHOLD:
            wanted.add(VK["A"])
        if move_x > MOVE_THRESHOLD:
            wanted.add(VK["D"])

        held_left = False
        held_right = False
        wheel_held = False
        for act_id in held_actions:
            spec = ACTIONS_BY_ID.get(act_id)
            if spec is None:
                continue
            if spec.output in ("WHEEL_UP", "WHEEL_DOWN"):
                wheel_held = True
                # 按住 R1+十字键持续滚动。首次立即响应，随后渐进加速到 35ms/格；
                # 快速反向（上/下切换）立即改向并重置节流；松手后由下方重置逻辑清零。
                direction = 1 if spec.output == "WHEEL_UP" else -1
                if direction != self._wheel_hold_dir:
                    # 方向改变或新一轮长按：立即发一格，不继承旧的节流时间戳。
                    self._wheel_hold_dir = direction
                    self._wheel_hold_steps = 0
                    self._wheel_next_at = ts
                if ts >= self._wheel_next_at:
                    if self._wheel(direction) is not False:
                        self._wheel_hold_steps += 1
                        # 渐进加速：步数越多间隔越短，但设下限，避免失控。
                        step = min(self._wheel_hold_steps - 1, WHEEL_ACCEL_STEPS)
                        ratio = step / float(WHEEL_ACCEL_STEPS)
                        interval = WHEEL_REPEAT_SECONDS + (WHEEL_REPEAT_MIN_SECONDS - WHEEL_REPEAT_SECONDS) * ratio
                        self._wheel_next_at = ts + interval
                continue
            if spec.output == "mouse_left":
                held_left = True
            elif spec.output == "mouse_right":
                held_right = True
            else:
                wanted.update(resolve_output_vks(spec.output))

        if not wheel_held:
            # 松开滚轮组合键后立即清零长按状态：下一次按下从 90ms 起步并立即响应，
            # 不继承上次的加速档位，也不产生松手后继续滚动的惯性。
            self._wheel_hold_dir = 0
            self._wheel_hold_steps = 0

        # 3D 锁光标场景按钮状态机：期间保持 LALT 按住，等点击释放后再自动松开。
        context_alt_hold = self._advance_context_alt_job(ts)
        # 推进两阶段聊天 Enter：只有在 LALT 已确认松开且跨过安全帧间隔后才会入队 ENTER。
        self._advance_pending_enter(ts)
        # 仅触控板鼠标模式（DualSense）与 R3 鼠标模式自动按住 Alt 显现游戏内光标。
        if hold_alt_override or context_alt_hold:
            wanted.add(VK["LALT"])
        if "meal" in held_actions:
            self._enter_alt_suppress_until = max(self._enter_alt_suppress_until, ts + .06)
        if (ts < self._enter_alt_suppress_until or self._enter_is_pending_or_active()
                or self._pending_enter_job or VK["ESC"] in self._key_pulse_until
                or any(VK["ESC"] in keys for keys, _ in self._key_pulse_queue)):
            # 聊天 Enter 的前置等待、排队、按下→松开及后置宽限窗口内 Alt 必须全程保持抬起，
            # 否则系统会把它当成 Alt+Enter（游戏全屏/窗口切换），聊天输入框收不到回车。
            wanted.discard(VK["LALT"])

        # 先推进点按脉冲队列：到期的一组松手后，下一组才独立按下。
        self._advance_key_pulses(ts)

        # 合并尚未到期的点按脉冲键，顺手清理已过期项
        for vk, until in list(self._key_pulse_until.items()):
            if ts < until:
                wanted.add(vk)
            else:
                if vk in (VK["ENTER"], VK["ESC"]):
                    self._enter_alt_suppress_until = max(
                        self._enter_alt_suppress_until,
                        ts + ENTER_ALT_POST_GRACE_SECONDS,
                    )
                del self._key_pulse_until[vk]

        # 最终强不变量：同一帧绝不允许 LALT 与 ENTER 同时进入按下态。
        if VK["ENTER"] in wanted:
            wanted.discard(VK["LALT"])

        self._sync_keys(wanted, ts=ts)
        # 从 LALT 成功按下时起算解锁等待窗口。
        if self._context_alt_job is not None and self._context_alt_job.get("phase") == "alt_wait":
            if VK["LALT"] in self._keys and self._context_alt_job.get("alt_confirmed_at") is None:
                self._context_alt_job["alt_confirmed_at"] = float(ts)
                self._context_alt_job["until"] = float(ts) + CONTEXT_ALT_WAIT_SECONDS

        # 3) 鼠标左右键同步：hold 持续按住 + 切换式 click 队列统一由状态机处理。
        # 每次 tap 生成一对独立的 down→up，连点次数与真实点按一致（冲刺开关不丢帧）。
        # 同帧定位、键盘或另一侧鼠标发送也可能阻塞。待发点击按实际经过时间复核期限。
        left_ts = ts + max(0., time.monotonic() - started) if self._left_clicks_pending else ts
        self._sync_mouse_clicks("left", left_ts, held_left)
        right_ts = ts + max(0., time.monotonic() - started) if self._right_clicks_pending else ts
        self._sync_mouse_clicks("right", right_ts, held_right)

        # 4) 右摇杆 / 触控板鼠标：
        # - 运行时启用 500Hz 微步投递器时，右摇杆角速度已提前交由独立高频线程以 2ms 步进平滑输出；
        # - 未启动投递器时（如同步单测），保持原同步按帧投递逻辑。
        if not pacer_on and any(t.is_alive() for t in self._pacer_old_threads):
            # A stalled native send must never pull the mapping loop into the same call.
            delta_x = delta_y = 0.0
        elif pacer_on:
            delta_x = touch_mouse_dx
            delta_y = touch_mouse_dy
        else:
            look_dx = look_x * LOOK_SPEED * dt if dt > 0 else 0.0
            look_dy = -look_y * LOOK_SPEED * dt if dt > 0 else 0.0
            delta_x = look_dx + touch_mouse_dx
            delta_y = look_dy + touch_mouse_dy

        # 确定性四舍五入 + 小数余量累加器：
        # - 输入归零时清理残留小数余量，防止下次起手瞬跳；
        # - 方向翻转时清零旧方向余量，消除换向迟滞；
        # - 正常连续输入严格保持 total = delta + rem, out = round(total), rem = total - out。
        if delta_x == 0.0 and delta_y == 0.0:
            self._carry_x = 0.0
            self._carry_y = 0.0
            self._last_delta_x = 0.0
            self._last_delta_y = 0.0
            return True

        if delta_x == 0.0:
            self._carry_x = 0.0
            self._last_delta_x = 0.0
            dx = 0
        else:
            if self._last_delta_x * delta_x < 0.0:
                self._carry_x = 0.0
            self._last_delta_x = delta_x
            total_x = self._carry_x + delta_x
            dx = _quantize_axis(total_x, delta_x)
            self._carry_x = total_x - dx

        if delta_y == 0.0:
            self._carry_y = 0.0
            self._last_delta_y = 0.0
            dy = 0
        else:
            if self._last_delta_y * delta_y < 0.0:
                self._carry_y = 0.0
            self._last_delta_y = delta_y
            total_y = self._carry_y + delta_y
            dy = _quantize_axis(total_y, delta_y)
            self._carry_y = total_y - dy

        if dx or dy:
            self._move(dx, dy)
        return True

    def apply(self, command: Command, dt: float = 0.0, *, allow_any_window: bool = False) -> bool:
        """旧版接口兼容包装。"""
        held: set[str] = set()
        tapped: set[str] = set()
        if Button.R2 in command.pressed:
            held.add("use_tool")
        if Button.R1 in command.just_pressed:
            tapped.add("sprint")
        if Button.L2 in command.pressed:
            held.add("tool_wheel")
        if Button.SOUTH in command.pressed:
            held.add("interact")
        if Button.NORTH in command.pressed:
            held.add("vault")
        if Button.EAST in command.just_pressed:
            tapped.add("close_ui")
        if Button.WEST in command.just_pressed:
            tapped.add("bag")
        return self.apply_actions(
            move_x=command.move_x,
            move_y=command.move_y,
            look_x=command.look_x,
            look_y=command.look_y,
            held_actions=frozenset(held),
            tapped_actions=frozenset(tapped),
            dt=dt,
            allow_any_window=allow_any_window,
        )

    def release_all(self) -> None:
        """释放所有当前按下的键鼠；发送失败的保留状态，供后续帧重试（H3）。

        脉冲计时一律清空（避免过期脉冲继续注入），但实际按键/鼠标只有确认
        松键事件发送成功才从状态中移除，防止「内部已清空但系统仍按着」卡键。
        """
        now_ts = time.monotonic()
        for vk in list(self._keys):
            if self._key(vk, False):
                self._keys.discard(vk)
                if vk == VK["LALT"]:
                    self._lalt_released_at = now_ts
        self._key_pulse_until.clear()
        self._key_pulse_queue.clear()
        self._key_pulse_released_at = 0.0
        self._pending_enter_job = None
        self._left_pulse_until = 0.0
        self._right_pulse_until = 0.0
        for queue in self._clicks.values():
            queue.clear()
        self.frame_clicks.clear()
        self._left_click_released_at = 0.0
        self._right_click_released_at = 0.0
        if self._left and self._mouse_button("left", False):
            self._left = False
        if self._right and self._mouse_button("right", False):
            self._right = False
        if self._middle and self._mouse_button("middle", False):
            self._middle = False
        self._carry_x = 0.0
        self._carry_y = 0.0
        self._last_delta_x = 0.0
        self._last_delta_y = 0.0
        self.set_look_velocity(0.0, 0.0)
        self._fg_ok_until = 0.0
        self._enter_alt_suppress_until = 0.0
        self._cancel_context_click()
        self._wheel_next_at = 0.0  # 暂停 / 失焦后解除节流，恢复时第一帧即可滚动
        self._wheel_hold_dir = 0  # 清理长按方向/档位，避免失焦后残留惯性
        self._wheel_hold_steps = 0
        self._wheel_tap_queue.clear()
        self.active = False

    def pulse(self, vk: int, seconds: float = 0.06) -> None:
        self._key(vk, True)
        time.sleep(seconds)
        self._key(vk, False)
