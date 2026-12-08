"""把手柄动作与 DualSense 触控板事件落到《星布谷地》(PetitPlanet.exe) 的键鼠输入上。

不读写游戏进程、不注入 DLL；采用非阻塞帧计时点按脉冲（~48ms），
确保 120Hz 循环不卡顿，且 60fps Unity InputSystem 稳定捕获每一次点按与滑动手势。
"""
from __future__ import annotations

import ctypes
import os
import sys
import time
from ctypes import wintypes

from .bindings import ACTIONS_BY_ID
from .engine import Command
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
WHEEL_DELTA = 120

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION_CLASS = 20

GAME_EXE_NAMES = frozenset({"petitplanet.exe", "xingbugudi.exe"})
GAME_TITLE_TOKENS = ("星布谷地", "petitplanet", "petit planet")

# 完整覆盖《星布谷地》全部 24 项键鼠布局的虚拟键码
VK = {
    "W": 0x57, "A": 0x41, "S": 0x53, "D": 0x44,
    "F": 0x46, "SPACE": 0x20, "LCTRL": 0xA2, "SHIFT": 0xA0,
    "Z": 0x5A, "LALT": 0xA4, "R": 0x52, "ESC": 0x1B,
    "TAB": 0x09, "E": 0x45, "L": 0x4C, "X": 0x58,
    "C": 0x43, "M": 0x4D, "J": 0x4A, "Q": 0x51,
    "ENTER": 0x0D, "G": 0x47,
}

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


def _user32():
    if sys.platform != "win32":
        return None
    dll = ctypes.WinDLL("user32", use_last_error=True)
    dll.GetForegroundWindow.restype = wintypes.HWND
    dll.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    dll.GetWindowThreadProcessId.restype = wintypes.DWORD
    return dll


USER32 = _user32()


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
    if USER32 is None or not hwnd or sys.platform != "win32":
        return ""
    pid = wintypes.DWORD(0)
    USER32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    if not pid.value:
        return ""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not proc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(proc, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value[: size.value]).lower()
        return ""
    finally:
        kernel32.CloseHandle(proc)


def is_window_elevated(hwnd: int) -> bool:
    if USER32 is None or not hwnd or sys.platform != "win32":
        return False
    pid = wintypes.DWORD(0)
    USER32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    if not pid.value:
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not proc:
        return not is_admin()
    try:
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(proc, TOKEN_QUERY, ctypes.byref(token)):
            return not is_admin()
        try:
            elev = TOKEN_ELEVATION()
            ret_len = wintypes.DWORD(0)
            ok = advapi32.GetTokenInformation(
                token, TOKEN_ELEVATION_CLASS, ctypes.byref(elev),
                ctypes.sizeof(elev), ctypes.byref(ret_len),
            )
            return bool(ok and elev.TokenIsElevated)
        finally:
            kernel32.CloseHandle(token)
    finally:
        kernel32.CloseHandle(proc)


def _matches_game(hwnd: int) -> bool:
    if not hwnd:
        return False
    exe = _window_process_exe(hwnd)
    if exe in GAME_EXE_NAMES:
        return True
    title = _window_title(hwnd).lower()
    if title and any(tok in title for tok in GAME_TITLE_TOKENS):
        return True
    return False


def find_game_window() -> int:
    if USER32 is None:
        return 0
    fg = int(USER32.GetForegroundWindow() or 0)
    if _matches_game(fg):
        return fg
    for title in ("星布谷地", "PetitPlanet", "Petit Planet"):
        hwnd = int(USER32.FindWindowW(None, title) or 0)
        if hwnd and _matches_game(hwnd):
            return hwnd

    found = [0]
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        if USER32.IsWindowVisible(hwnd) and _matches_game(int(hwnd)):
            found[0] = int(hwnd)
            return False
        return True

    USER32.EnumWindows(WNDENUMPROC(_cb), 0)
    return found[0]


def is_game_foreground() -> bool:
    if USER32 is None:
        return False
    fg = int(USER32.GetForegroundWindow() or 0)
    return _matches_game(fg)


def game_status() -> dict:
    hwnd = find_game_window()
    admin = is_admin()
    if not hwnd:
        return {
            "game_running": False,
            "foreground": False,
            "game_title": "",
            "is_admin": admin,
            "game_elevated": False,
            "uipi_blocked": False,
        }
    fg = is_game_foreground()
    elevated = is_window_elevated(hwnd)
    return {
        "game_running": True,
        "foreground": fg,
        "game_title": _window_title(hwnd) or "PetitPlanet.exe",
        "is_admin": admin,
        "game_elevated": elevated,
        "uipi_blocked": bool(elevated and not admin),
    }


class InputSink:
    """维护按下状态与非阻塞点按脉冲队列，失焦或退出时保证全部释放。"""

    def __init__(self) -> None:
        self._keys: set[int] = set()
        self._left = False
        self._right = False
        self._middle = False
        self._key_pulse_until: dict[int, float] = {}
        self._left_pulse_until = 0.0
        self._right_pulse_until = 0.0
        self._carry_x = 0.0
        self._carry_y = 0.0
        self.active = False
        self.last_send_ok = True
        self.last_error = 0

    def _send(self, item: INPUT) -> bool:
        if USER32 is None:
            return False
        ctypes.set_last_error(0)
        sent = USER32.SendInput(1, ctypes.byref(item), ctypes.sizeof(INPUT))
        if sent != 1:
            self.last_send_ok = False
            self.last_error = ctypes.get_last_error()
            return False
        self.last_send_ok = True
        self.last_error = 0
        return True

    def _key(self, vk: int, down: bool) -> None:
        scan = int(USER32.MapVirtualKeyW(vk, 0)) if USER32 else 0
        flags = KEYEVENTF_SCANCODE | (0 if down else KEYEVENTF_KEYUP)
        item = INPUT(type=INPUT_KEYBOARD)
        item.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
        self._send(item)

    def _mouse_button(self, which: str, down: bool) -> None:
        if which == "left":
            flags = MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP
        elif which == "right":
            flags = MOUSEEVENTF_RIGHTDOWN if down else MOUSEEVENTF_RIGHTUP
        else:
            flags = MOUSEEVENTF_MIDDLEDOWN if down else MOUSEEVENTF_MIDDLEUP
        item = INPUT(type=INPUT_MOUSE)
        item.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
        self._send(item)

    def _move(self, dx: int, dy: int) -> None:
        if not dx and not dy:
            return
        item = INPUT(type=INPUT_MOUSE)
        item.mi = MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=MOUSEEVENTF_MOVE, time=0, dwExtraInfo=0)
        self._send(item)

    def _sync_keys(self, wanted: set[int]) -> None:
        for vk in wanted - self._keys:
            self._key(vk, True)
        for vk in self._keys - wanted:
            self._key(vk, False)
        self._keys = wanted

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
        touch_right_tap: bool = False,
        hold_alt_override: bool = False,
        dt: float = 0.0,
        allow_any_window: bool = False,
        now: float | None = None,
    ) -> bool:
        """把解析后的游戏动作与触控板鼠标事件同步到前景窗口。"""
        if not allow_any_window and not is_game_foreground():
            if self.active:
                self.release_all()
            return False
        self.active = True
        ts = time.monotonic() if now is None else now

        # 1) 登记本帧新触发的一次性点按脉冲（非阻塞）
        for act_id in tapped_actions:
            spec = ACTIONS_BY_ID.get(act_id)
            if spec is None:
                continue
            if spec.output == "mouse_left":
                self._left_pulse_until = max(self._left_pulse_until, ts + TAP_HOLD_SECONDS)
            elif spec.output == "mouse_right":
                self._right_pulse_until = max(self._right_pulse_until, ts + TAP_HOLD_SECONDS)
            elif spec.output in VK:
                self._key_pulse_until[VK[spec.output]] = ts + TAP_HOLD_SECONDS

        if touch_left_tap:
            self._left_pulse_until = max(self._left_pulse_until, ts + TAP_HOLD_SECONDS)
        if touch_right_tap:
            self._right_pulse_until = max(self._right_pulse_until, ts + TAP_HOLD_SECONDS)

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

        wanted_left = ts < self._left_pulse_until
        wanted_right = ts < self._right_pulse_until

        for act_id in held_actions:
            spec = ACTIONS_BY_ID.get(act_id)
            if spec is None:
                continue
            if spec.output == "mouse_left":
                wanted_left = True
            elif spec.output == "mouse_right":
                wanted_right = True
            elif spec.output in VK:
                wanted.add(VK[spec.output])

        if hold_alt_override:
            wanted.add(VK["LALT"])

        # 合并尚未到期的点按脉冲键，顺手清理已过期项
        for vk, until in list(self._key_pulse_until.items()):
            if ts < until:
                wanted.add(vk)
            else:
                del self._key_pulse_until[vk]

        self._sync_keys(wanted)

        # 3) 鼠标左右键同步
        if wanted_left != self._left:
            self._mouse_button("left", wanted_left)
            self._left = wanted_left
        if wanted_right != self._right:
            self._mouse_button("right", wanted_right)
            self._right = wanted_right

        # 4) 右摇杆视角 + DualSense 触控板鼠标平滑移动
        if dt > 0:
            self._carry_x += look_x * LOOK_SPEED * dt
            self._carry_y -= look_y * LOOK_SPEED * dt
        self._carry_x += touch_mouse_dx
        self._carry_y += touch_mouse_dy

        dx, dy = int(self._carry_x), int(self._carry_y)
        if dx or dy:
            self._carry_x -= dx
            self._carry_y -= dy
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
        for vk in list(self._keys):
            self._key(vk, False)
        self._keys.clear()
        self._key_pulse_until.clear()
        self._left_pulse_until = 0.0
        self._right_pulse_until = 0.0
        if self._left:
            self._mouse_button("left", False)
            self._left = False
        if self._right:
            self._mouse_button("right", False)
            self._right = False
        if self._middle:
            self._mouse_button("middle", False)
            self._middle = False
        self._carry_x = 0.0
        self._carry_y = 0.0
        self.active = False

    def pulse(self, vk: int, seconds: float = 0.06) -> None:
        self._key(vk, True)
        time.sleep(seconds)
        self._key(vk, False)
