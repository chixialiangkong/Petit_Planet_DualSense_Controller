"""原生 HID 协议解析与非阻塞读取：免 Steam / 免 DS4Windows 直连 DualSense、DualShock 4 与 Switch Pro。

全部使用 Windows 标准系统库（hid.dll / setupapi.dll / kernel32.dll），
不依赖第三方驱动，也不读写任何游戏进程。
"""
from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import replace

from . import switch2
from .model import Button, Kind, Reading

SONY_VID = 0x054C
NINTENDO_VID = 0x057E

DUALSENSE_PIDS = frozenset({0x0CE6, 0x0DF2, 0x0CDA})
DUALSHOCK4_PIDS = frozenset({0x05C4, 0x09CC, 0x0BA0})
SWITCH_PRO_PIDS = frozenset({0x2009})

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x01
FILE_SHARE_WRITE = 0x02
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
ERROR_OPERATION_ABORTED = 995
ERROR_IO_PENDING = 997
ERROR_NOT_FOUND = 1168
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

# 最后一帧有效输入的有效期（秒）。超过它仍未解析出新报文，就把按键/摇杆
# 恢复为安全中立状态，避免无效报文或读帧停滞时旧按键被无限期保留（H2）。
# 0.75s 足以容忍蓝牙偶发丢帧 / 手柄省电抖动，又不至于让失效输入长时间卡住。
HID_INPUT_STALE_SECONDS = 0.75
# Switch Pro 蓝牙 0x3F 简化 HID 模式仅在按键/摇杆状态变化时才上报（非连续流式），
# 需更宽的有效期并在收到 0x3F 时自动补发 0x30 完整流模式切换。
HID_BT_SIMPLE_SWITCH_STALE_SECONDS = 5.0
READ_WAIT_MS = 350

# 持续收到「无法解析的报告」时的失效判据。设备在线但一直发未知 report id，
# 不能再只更新 _last_packet_at 而不触发恢复：否则 read() 会一直返回过期中立帧，
# input_stalled() 又因为「还有包」永不重建 reader，形成在线假死（长时失效 P1-1）。
UNSUPPORTED_STREAK_MIN = 3
SWITCH_NACK_COOLDOWN = 1.0
SWITCH_NACK_MAX_RETRIES = 3


class OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


def _configure_kernel32(dll):
    """按 Win32 ABI 显式声明句柄与指针参数签名，避免 64 位截断。"""
    dll.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    dll.CreateFileW.restype = wintypes.HANDLE

    dll.CreateEventW.argtypes = [
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    dll.CreateEventW.restype = wintypes.HANDLE

    dll.ResetEvent.argtypes = [wintypes.HANDLE]
    dll.ResetEvent.restype = wintypes.BOOL

    dll.ReadFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(OVERLAPPED),
    ]
    dll.ReadFile.restype = wintypes.BOOL

    dll.WriteFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(OVERLAPPED),
    ]
    dll.WriteFile.restype = wintypes.BOOL

    dll.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    dll.WaitForSingleObject.restype = wintypes.DWORD

    dll.GetOverlappedResult.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(OVERLAPPED),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
    ]
    dll.GetOverlappedResult.restype = wintypes.BOOL

    dll.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(OVERLAPPED)]
    dll.CancelIoEx.restype = wintypes.BOOL

    dll.CloseHandle.argtypes = [wintypes.HANDLE]
    dll.CloseHandle.restype = wintypes.BOOL
    return dll


def _configure_hid(dll):
    dll.HidD_GetFeature.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
    dll.HidD_GetFeature.restype = wintypes.BOOL
    return dll


_KERNEL32 = None
_HID = None


def _get_kernel32():
    global _KERNEL32
    if _KERNEL32 is None and sys.platform == "win32":
        _KERNEL32 = _configure_kernel32(ctypes.WinDLL("kernel32", use_last_error=True))
    return _KERNEL32


def _get_hid():
    global _HID
    if _HID is None and sys.platform == "win32":
        _HID = _configure_hid(ctypes.WinDLL("hid", use_last_error=True))
    return _HID


# D-pad 4-bit hat switch -> 逻辑方向键
_HAT_MAP: dict[int, tuple[Button, ...]] = {
    0: (Button.DPAD_UP,),
    1: (Button.DPAD_UP, Button.DPAD_RIGHT),
    2: (Button.DPAD_RIGHT,),
    3: (Button.DPAD_RIGHT, Button.DPAD_DOWN),
    4: (Button.DPAD_DOWN,),
    5: (Button.DPAD_DOWN, Button.DPAD_LEFT),
    6: (Button.DPAD_LEFT,),
    7: (Button.DPAD_LEFT, Button.DPAD_UP),
}


def _norm_u8_axis(raw: int, *, invert_y: bool = False) -> float:
    val = (raw - 127.5) / 127.5
    if invert_y:
        val = -val
    return max(-1.0, min(1.0, val))


def _norm_12bit_axis(raw: int) -> float:
    # Switch Pro 12-bit 摇杆典型范围约 600..3500，中位约 2048
    val = (raw - 2048.0) / 1450.0
    return max(-1.0, min(1.0, val))


SWITCH_PRO_NEUTRAL_RUMBLE = bytes((0x00, 0x01, 0x40, 0x40))


def encode_switch_hd_rumble(amplitude: float, *, high_freq: float = 320.0, low_freq: float = 160.0) -> bytes:
    """Encode a 4-byte Switch Pro HD Rumble block (Nintendo / Linux hid-nintendo spec)."""
    amp = max(0.0, min(1.0, float(amplitude)))
    if amp < 0.015:
        return SWITCH_PRO_NEUTRAL_RUMBLE
    hf_hz = max(82.0, min(1253.0, float(high_freq)))
    lf_hz = max(41.0, min(626.0, float(low_freq)))
    hf_enc = max(0, min(0x7F, int(round(math.log2(hf_hz / 10.0) * 32.0)) - 0x60)) * 4
    lf_enc = max(0, min(0x7F, int(round(math.log2(lf_hz / 10.0) * 32.0)) - 0x40))
    if amp > 0.23:
        enc_amp = int(round(math.log2(amp * 8.7) * 32.0))
    elif amp > 0.12:
        enc_amp = int(round(math.log2(amp * 17.0) * 16.0))
    else:
        # The quiet end of the HD amplitude ladder is logarithmic, too.
        enc_amp = min(16, max(1, round(1 + 4 * math.log2(amp / .01))))
    enc_amp = max(0, min(0x64, enc_amp))
    hf_amp = min(0xC8, enc_amp * 2)
    lf_amp = (enc_amp // 2) + 0x40
    b0 = hf_enc & 0xFF
    b1 = (hf_amp & 0xFE) | ((hf_enc >> 8) & 0x01)
    b2 = lf_enc | ((enc_amp & 0x01) << 7)
    b3 = lf_amp & 0xFF
    return bytes((b0, b1, b2, b3))


def supports_native_hid(vid: int, pid: int) -> bool:
    """判断该 VID/PID 是否具备原生 HID 报文解析器。"""
    if vid == SONY_VID and (pid in DUALSENSE_PIDS or pid in DUALSHOCK4_PIDS):
        return True
    if vid == NINTENDO_VID and (pid in SWITCH_PRO_PIDS or pid == switch2.PRODUCT_ID):
        return True
    return False


# DualSense 输入报告模式。bt-simple 是「玩一会儿后按键全失效、只剩左摇杆」的根因：
# 蓝牙链路回落到 0x01 简化报告，而 Windows 仍按 78B 缓冲返回、尾部补零，
# 旧代码把 0x01 一律当 USB 64B 完整报告解析，摇杆偏移恰好一致、按钮却全错位。
REPORT_MODE_USB_FULL = "usb-full"
REPORT_MODE_BT_FULL = "bt-full"
REPORT_MODE_BT_SIMPLE = "bt-simple"

# 链路保活与主动恢复的节流：保活包是**零强度** output report，不产生任何震动。
KEEPALIVE_INTERVAL = 8.0
RECOVERY_COOLDOWN = 2.0


def bt_simple_hint(data: bytes) -> bool | None:
    """从 0x01 帧内容推断是否为蓝牙简化报告；无法判断返回 None。

    USB 完整报告尾部有触控板状态与电量字节：无触摸时 data[33] 的 bit7 恒为 1，
    data[53] 的电量/状态字节也几乎不可能为 0。蓝牙简化报告只有前 10 字节有效，
    Windows 按报告描述符的最大长度补齐后尾部整段为 0 —— 这与「长度」无关，
    是内容特征，因此可以在纯解析函数里兜底判定。
    """
    if len(data) < 12 or data[0] != 0x01:
        return None
    checked = False
    if len(data) >= 41:
        checked = True
        if any(b != 0 for b in data[33:41]):
            return False
    if len(data) > 53:
        checked = True
        if data[53] != 0:
            return False
    return True if checked else None


def parse_dualsense_report(
    data: bytes, *, name: str = "DualSense 无线控制器", bt_simple: bool | None = None
) -> tuple[Reading, int | None] | None:
    """解析 DualSense 输入报文，返回 (Reading, battery_percent_or_None)。

    USB 与蓝牙**共用 report id 0x01 但字节布局完全不同**，且蓝牙还有两种模式：

    ============  ======  =========  ==========  ==========  =============
    模式          长度    摇杆       按钮        扳机        其它
    ============  ======  =========  ==========  ==========  =============
    USB 0x01      64B     [1..4]     [8..10]     [5..6]      触控板/电量
    BT 0x31 完整  78B     [2..5]     [9..11]     [6..7]      触控板/电量
    BT 0x01 简化  78B     [1..4]     [5..7]      [8..9]      无
    ============  ======  =========  ==========  ==========  =============

    Windows HID 的 ReadFile 按报告描述符声明的最大长度返回（蓝牙 78 字节），
    尾部补零，因此「BT 0x01 简化」和「USB 0x01」都满足 len(data) >= 12，
    **不能靠长度区分**。判定优先级：调用方显式 bt_simple（依据报告历史 /
    InputReportByteLength / 设备路径）> 报文内容启发式（尾部整段补零）>
    短包保守回退。解析结果会在 Reading.report_mode 标出模式，供界面诊断。
    """
    if len(data) < 10:
        return None
    report_id = data[0]
    battery: int | None = None
    report_mode = ""

    touch_active = False
    touch_x = 0.0
    touch_y = 0.0
    touch_id = 0
    touch2_active = False

    # 蓝牙简化报告：显式指定，或用内容启发式（0x01 且尾部补零），
    # 或短包（旧蓝牙 basic report，仅 10 字节有效）。
    # 摇杆偏移与 USB 一致，但按钮/扳机整体互换 —— 误判会让按键全失效而摇杆还能动。
    if bt_simple is None and report_id == 0x01:
        bt_simple = bt_simple_hint(data)
    is_bt_simple = report_id == 0x01 and (
        bt_simple is True or (bt_simple is None and len(data) < 12)
    )

    if is_bt_simple:
        report_mode = REPORT_MODE_BT_SIMPLE
        lx = _norm_u8_axis(data[1])
        ly = _norm_u8_axis(data[2], invert_y=True)
        rx = _norm_u8_axis(data[3])
        ry = _norm_u8_axis(data[4], invert_y=True)
        b0, b1, b2 = data[5], data[6], data[7]
        l2 = data[8] / 255.0
        r2 = data[9] / 255.0
        # 简化报告不含触控板 / 电量数据，尾部补零绝不能当触控点解析。
    elif report_id == 0x01 and len(data) >= 12 and bt_simple is not True:
        # USB 64-byte full report
        report_mode = REPORT_MODE_USB_FULL
        lx = _norm_u8_axis(data[1])
        ly = _norm_u8_axis(data[2], invert_y=True)
        rx = _norm_u8_axis(data[3])
        ry = _norm_u8_axis(data[4], invert_y=True)
        l2 = data[5] / 255.0
        r2 = data[6] / 255.0
        b0, b1, b2 = data[8], data[9], data[10]
        if len(data) >= 41:
            touch_active = (data[33] & 0x80) == 0
            touch_id = data[33] & 0x7F
            tx_raw = data[34] | ((data[35] & 0x0F) << 8)
            ty_raw = (data[35] >> 4) | (data[36] << 4)
            touch_x = max(0.0, min(1.0, tx_raw / 1919.0))
            touch_y = max(0.0, min(1.0, ty_raw / 1079.0))
            touch2_active = (data[37] & 0x80) == 0
        if len(data) > 53:
            battery = min(100, (data[53] & 0x0F) * 10 + 5)
    elif report_id == 0x31 and len(data) >= 12:
        # Bluetooth 78-byte full report (payload starts at byte 2)
        report_mode = REPORT_MODE_BT_FULL
        lx = _norm_u8_axis(data[2])
        ly = _norm_u8_axis(data[3], invert_y=True)
        rx = _norm_u8_axis(data[4])
        ry = _norm_u8_axis(data[5], invert_y=True)
        l2 = data[6] / 255.0
        r2 = data[7] / 255.0
        b0, b1, b2 = data[9], data[10], data[11]
        if len(data) >= 42:
            touch_active = (data[34] & 0x80) == 0
            touch_id = data[34] & 0x7F
            tx_raw = data[35] | ((data[36] & 0x0F) << 8)
            ty_raw = (data[36] >> 4) | (data[37] << 4)
            touch_x = max(0.0, min(1.0, tx_raw / 1919.0))
            touch_y = max(0.0, min(1.0, ty_raw / 1079.0))
            touch2_active = (data[38] & 0x80) == 0
        if len(data) > 54:
            battery = min(100, (data[54] & 0x0F) * 10 + 5)
    else:
        return None

    pressed: set[Button] = set(_HAT_MAP.get(b0 & 0x0F, ()))
    if b0 & 0x10:
        pressed.add(Button.WEST)   # □
    if b0 & 0x20:
        pressed.add(Button.SOUTH)  # ×
    if b0 & 0x40:
        pressed.add(Button.EAST)   # ○
    if b0 & 0x80:
        pressed.add(Button.NORTH)  # △

    if b1 & 0x01:
        pressed.add(Button.L1)
    if b1 & 0x02:
        pressed.add(Button.R1)
    if b1 & 0x04:
        pressed.add(Button.L2)
    if b1 & 0x08:
        pressed.add(Button.R2)
    if b1 & 0x10:
        pressed.add(Button.BACK)   # Create
    if b1 & 0x20:
        pressed.add(Button.START)  # Options
    if b1 & 0x40:
        pressed.add(Button.L3)
    if b1 & 0x80:
        pressed.add(Button.R3)

    if b2 & 0x01:
        pressed.add(Button.GUIDE)     # PS
    if b2 & 0x02:
        pressed.add(Button.TOUCHPAD)  # Touchpad click
    if b2 & 0x04:
        pressed.add(Button.SHARE)     # Mute

    return (
        Reading(
            connected=True,
            name=name,
            kind=Kind.PLAYSTATION,
            pressed=frozenset(pressed),
            left_x=lx,
            left_y=ly,
            right_x=rx,
            right_y=ry,
            left_trigger=l2,
            right_trigger=r2,
            touch_active=touch_active,
            touch_x=touch_x,
            touch_y=touch_y,
            touch_id=touch_id,
            touch2_active=touch2_active,
            report_mode=report_mode,
        ),
        battery,
    )


def parse_dualshock4_report(data: bytes, *, name: str = "DualShock 4 无线控制器") -> tuple[Reading, int | None] | None:
    """解析 Sony DualShock 4 USB (0x01) 或蓝牙 (0x11) 输入报文。"""
    if len(data) < 10:
        return None
    report_id = data[0]
    offset = 0
    if report_id == 0x01:
        offset = 1
    elif report_id == 0x11 and len(data) >= 12:
        offset = 3
    else:
        return None

    lx = _norm_u8_axis(data[offset])
    ly = _norm_u8_axis(data[offset + 1], invert_y=True)
    rx = _norm_u8_axis(data[offset + 2])
    ry = _norm_u8_axis(data[offset + 3], invert_y=True)
    b0 = data[offset + 4]
    b1 = data[offset + 5]
    b2 = data[offset + 6]
    l2 = data[offset + 7] / 255.0
    r2 = data[offset + 8] / 255.0

    battery: int | None = None
    bat_idx = offset + 29
    if len(data) > bat_idx:
        battery = min(100, (data[bat_idx] & 0x0F) * 10 + 5)

    pressed: set[Button] = set(_HAT_MAP.get(b0 & 0x0F, ()))
    if b0 & 0x10:
        pressed.add(Button.WEST)
    if b0 & 0x20:
        pressed.add(Button.SOUTH)
    if b0 & 0x40:
        pressed.add(Button.EAST)
    if b0 & 0x80:
        pressed.add(Button.NORTH)
    if b1 & 0x01:
        pressed.add(Button.L1)
    if b1 & 0x02:
        pressed.add(Button.R1)
    if b1 & 0x04:
        pressed.add(Button.L2)
    if b1 & 0x08:
        pressed.add(Button.R2)
    if b1 & 0x10:
        pressed.add(Button.BACK)
    if b1 & 0x20:
        pressed.add(Button.START)
    if b1 & 0x40:
        pressed.add(Button.L3)
    if b1 & 0x80:
        pressed.add(Button.R3)
    if b2 & 0x01:
        pressed.add(Button.GUIDE)
    if b2 & 0x02:
        pressed.add(Button.TOUCHPAD)

    touch_active = False
    touch_x = 0.0
    touch_y = 0.0
    touch_id = 0
    touch2_active = False
    t_off = offset + 34
    if len(data) >= t_off + 8:
        touch_active = (data[t_off] & 0x80) == 0
        touch_id = data[t_off] & 0x7F
        tx_raw = data[t_off + 1] | ((data[t_off + 2] & 0x0F) << 8)
        ty_raw = (data[t_off + 2] >> 4) | (data[t_off + 3] << 4)
        touch_x = max(0.0, min(1.0, tx_raw / 1919.0))
        touch_y = max(0.0, min(1.0, ty_raw / 941.0))
        touch2_active = (data[t_off + 4] & 0x80) == 0

    return (
        Reading(
            connected=True,
            name=name,
            kind=Kind.PLAYSTATION,
            pressed=frozenset(pressed),
            left_x=lx,
            left_y=ly,
            right_x=rx,
            right_y=ry,
            left_trigger=l2,
            right_trigger=r2,
            touch_active=touch_active,
            touch_x=touch_x,
            touch_y=touch_y,
            touch_id=touch_id,
            touch2_active=touch2_active,
        ),
        battery,
    )


def parse_switch_pro_report(data: bytes, *, name: str = "Switch Pro 控制器") -> tuple[Reading, int | None] | None:
    """解析 Nintendo Switch Pro 完整模式 (0x30) 或简洁 HID 模式 (0x3F) 报文。"""
    if len(data) < 12:
        return None
    report_id = data[0]

    if report_id == 0x30 and len(data) >= 12:
        # Standard full report: byte 2 = battery/conn, bytes 3..5 = buttons, bytes 6..11 = 12-bit sticks
        bat_level = (data[2] >> 5) & 0x07
        battery = min(100, int(round(bat_level * 25)))
        right_b, shared_b, left_b = data[3], data[4], data[5]
        pressed: set[Button] = set()
        if right_b & 0x01:
            pressed.add(Button.WEST)   # Y
        if right_b & 0x02:
            pressed.add(Button.NORTH)  # X
        if right_b & 0x04:
            pressed.add(Button.SOUTH)  # B
        if right_b & 0x08:
            pressed.add(Button.EAST)   # A
        if right_b & 0x40:
            pressed.add(Button.R1)     # R
        if right_b & 0x80:
            pressed.add(Button.R2)     # ZR

        if shared_b & 0x01:
            pressed.add(Button.BACK)   # -
        if shared_b & 0x02:
            pressed.add(Button.START)  # +
        if shared_b & 0x04:
            pressed.add(Button.R3)
        if shared_b & 0x08:
            pressed.add(Button.L3)
        if shared_b & 0x10:
            pressed.add(Button.GUIDE)  # Home
        if shared_b & 0x20:
            pressed.add(Button.SHARE)  # Capture

        if left_b & 0x01:
            pressed.add(Button.DPAD_DOWN)
        if left_b & 0x02:
            pressed.add(Button.DPAD_UP)
        if left_b & 0x04:
            pressed.add(Button.DPAD_RIGHT)
        if left_b & 0x08:
            pressed.add(Button.DPAD_LEFT)
        if left_b & 0x40:
            pressed.add(Button.L1)     # L
        if left_b & 0x80:
            pressed.add(Button.L2)     # ZL

        lx_raw = data[6] | ((data[7] & 0x0F) << 8)
        ly_raw = (data[7] >> 4) | (data[8] << 4)
        rx_raw = data[9] | ((data[10] & 0x0F) << 8)
        ry_raw = (data[10] >> 4) | (data[11] << 4)
        return (
            Reading(
                connected=True,
                name=name,
                kind=Kind.SWITCH,
                pressed=frozenset(pressed),
                left_x=_norm_12bit_axis(lx_raw),
                left_y=_norm_12bit_axis(ly_raw),
                right_x=_norm_12bit_axis(rx_raw),
                right_y=_norm_12bit_axis(ry_raw),
                left_trigger=1.0 if Button.L2 in pressed else 0.0,
                right_trigger=1.0 if Button.R2 in pressed else 0.0,
            ),
            battery,
        )

    if report_id == 0x3F and len(data) >= 12:
        # Simple HID report (default over BT before subcommand 0x03)
        b1, b2, hat = data[1], data[2], data[3] & 0x0F
        pressed = set(_HAT_MAP.get(hat, ()))
        if b1 & 0x01:
            pressed.add(Button.SOUTH)  # B
        if b1 & 0x02:
            pressed.add(Button.EAST)   # A
        if b1 & 0x04:
            pressed.add(Button.WEST)   # Y
        if b1 & 0x08:
            pressed.add(Button.NORTH)  # X
        if b1 & 0x10:
            pressed.add(Button.L1)
        if b1 & 0x20:
            pressed.add(Button.R1)
        if b1 & 0x40:
            pressed.add(Button.L2)
        if b1 & 0x80:
            pressed.add(Button.R2)
        if b2 & 0x01:
            pressed.add(Button.BACK)
        if b2 & 0x02:
            pressed.add(Button.START)
        if b2 & 0x04:
            pressed.add(Button.L3)
        if b2 & 0x08:
            pressed.add(Button.R3)
        if b2 & 0x10:
            pressed.add(Button.GUIDE)
        if b2 & 0x20:
            pressed.add(Button.SHARE)

        lx_u16 = int.from_bytes(data[4:6], "little")
        ly_u16 = int.from_bytes(data[6:8], "little")
        rx_u16 = int.from_bytes(data[8:10], "little")
        ry_u16 = int.from_bytes(data[10:12], "little")
        return (
            Reading(
                connected=True,
                name=name,
                kind=Kind.SWITCH,
                pressed=frozenset(pressed),
                left_x=max(-1.0, min(1.0, (lx_u16 - 32768.0) / 32767.0)),
                left_y=max(-1.0, min(1.0, -(ly_u16 - 32768.0) / 32767.0)),
                right_x=max(-1.0, min(1.0, (rx_u16 - 32768.0) / 32767.0)),
                right_y=max(-1.0, min(1.0, -(ry_u16 - 32768.0) / 32767.0)),
                left_trigger=1.0 if Button.L2 in pressed else 0.0,
                right_trigger=1.0 if Button.R2 in pressed else 0.0,
            ),
            None,
        )

    return None


def parse_switch2_pro_report(data: bytes, name: str) -> tuple[Reading, None] | None:
    """USB 0x09 Pro and 0x05 unified reports use different button and stick offsets."""
    if len(data) != 64 or data[0] not in (0x09, 0x05):
        return None
    if data[0] == 0x05:
        # Unified format follows the original Pro layout except for the extra buttons.
        result = parse_switch_pro_report(bytes((0x30, 0, 0)) + data[5:8] + data[11:17], name=name)
        return (result[0], None) if result else None
    right, left, system = data[3:6]
    keys = (
        (Button.SOUTH, Button.EAST, Button.WEST, Button.NORTH, Button.R1, Button.R2, Button.START, Button.R3),
        (Button.DPAD_DOWN, Button.DPAD_RIGHT, Button.DPAD_LEFT, Button.DPAD_UP, Button.L1, Button.L2, Button.BACK, Button.L3),
        (Button.GUIDE, Button.SHARE),
    )
    pressed = frozenset(button for bits, row in zip((right, left, system), keys)
                        for bit, button in enumerate(row) if bits & (1 << bit))
    axes = int.from_bytes(data[6:12], "little")
    lx, ly, rx, ry = (_norm_12bit_axis((axes >> shift) & 4095) for shift in (0, 12, 24, 36))
    return Reading(connected=True, name=name, kind=Kind.SWITCH, pressed=pressed,
                   left_x=lx, left_y=ly, right_x=rx, right_y=ry,
                   left_trigger=float(Button.L2 in pressed), right_trigger=float(Button.R2 in pressed)), None


def parse_hid_report(
    vid: int, pid: int, data: bytes, *, name: str = "", bt_simple: bool | None = None
) -> tuple[Reading, int | None] | None:
    """按 VID/PID 分发到对应厂商原生 HID 解析器。

    bt_simple 只对 DualSense 有意义：由读取器依据设备路径 / 最近报告 id
    判定当前 0x01 帧是蓝牙简化报告还是 USB 完整报告（两者布局不同）。
    """
    if vid == SONY_VID and pid in DUALSENSE_PIDS:
        return parse_dualsense_report(
            data, name=name or "DualSense 无线控制器", bt_simple=bt_simple
        )
    if vid == SONY_VID and pid in DUALSHOCK4_PIDS:
        return parse_dualshock4_report(data, name=name or "DualShock 4 无线控制器")
    if vid == NINTENDO_VID and pid in SWITCH_PRO_PIDS:
        return parse_switch_pro_report(data, name=name or "Switch Pro 控制器")
    if vid == NINTENDO_VID and pid == switch2.PRODUCT_ID:
        return parse_switch2_pro_report(data, name or "Nintendo Switch 2 Pro 控制器")
    return None


class NativeHidReader:
    """Windows 原生 HID 异步读取器，后台持续缓存最新帧，断连自动安全关闭。"""

    def __init__(
        self,
        path: str,
        vid: int,
        pid: int,
        name: str,
        *,
        input_len: int = 0,
        output_len: int = 0,
        kernel32=None,
        hid=None,
        get_last_error=None,
    ) -> None:
        self.path = path
        self.vid = vid
        self.pid = pid
        self.name = name
        self.transport = "hid"
        self.battery: int | None = None
        self.connected = False
        self._lock = threading.Lock()
        self._handle_lock = threading.Lock()
        self._io_idle = threading.Condition(self._handle_lock)
        self._active_ops = 0
        self._closing = False
        self._reading = Reading(connected=False, name=name)
        self._stop = threading.Event()
        self._handle = None
        self._thread: threading.Thread | None = None
        self._keepalive_thread: threading.Thread | None = None
        self._pkt_counter = 0
        # 数据帧诊断：句柄打开成功只说明设备在线，能否读到可解析的报文是另一回事。
        self.frames_received = 0
        self.last_report_id = 0
        self.unsupported_reports: dict[int, int] = {}
        # 连续未解析帧的起点与计数：收到任意合法帧即清零。持续超过
        # HID_INPUT_STALE_SECONDS 时同时触发协议恢复与 reader 重建。
        self._unsupported_since = 0.0
        self._corrupt_change_at = None
        self._unsupported_count = 0
        # NS Pro 迟到 NACK 的有界重试状态：单次 NACK 不再永久关闭震动。
        self._switch_nacks: dict[str, dict[str, float | int]] = {}
        self._switch_nack_exhausted: set[str] = set()
        self._switch_nack_recovered: set[str] = set()
        # NACK 后的短冷却：同一批次不再补发非零包，冷却结束才允许重试。
        self._last_switch_nack_at = 0.0
        self._last_switch_nack_generation = None
        # 只读诊断：区分「设备完全不发数据」与「发了但格式不认识」。
        # read_attempts=ReadFile 调用数；read_timeouts=120ms 超时或 0 字节；
        # handshake_results=Switch 握手三条命令的写入结果（None=未发送）。
        self.read_attempts = 0
        self.read_timeouts = 0
        self.handshake_results: dict[str, bool] = {}
        # 最后一帧有效输入的时间戳（单调时钟）。read() 据此判断状态是否过期。
        self._last_change_at = 0.0
        self._last_valid_at = 0.0
        self._opened_at = 0.0
        self._read_heartbeat = 0.0
        self._last_packet_at = 0.0
        # DualSense 报告模式跟踪。蓝牙 input_len=78B、USB=64B；一旦见过 0x31
        # 完整报告，后续 0x01 就一定是「回落」到简化报告，不会再是 USB 布局。
        self.input_len = int(input_len or 0)
        self.output_len = output_len
        self._output_lock = threading.RLock()
        self._writable = True
        self._last_switch_rumble: bytes | None = None
        self._last_switch_rumble_at = 0.0
        self._switch_attempt_at = -1.
        self.output_attempts = 0
        self.output_min_gap_ms = None
        self._output_times = ()
        self._switch_report_len = 0
        self._switch_nonzero_generation = None
        self._last_nonzero_attempt_generation = None
        self._last_nonzero_success_generation = None
        self.nonzero_write_uncertain = False
        self.last_stop_success_generation = None
        self.hardware_may_be_active = False
        self._switch_nonzero_at = 0.0
        self.switch_stop_attempts = 0
        self.switch_stop_successes = 0
        self.switch_last_stop_error = ""
        self.connection_generation = 0
        self._bt_seq = 0
        self._last_ds4_rumble: tuple[int, int] | None = None
        self.motor_error = ""
        self.report_mode = ""
        self.recovery_attempts = 0
        self.keepalives_sent = 0
        self._seen_bt_full = False
        self._last_recovery_at = 0.0
        self._last_keepalive_at = 0.0
        self._last_feedback_write_at = 0.0
        # Windows 11 经典蓝牙 HID (hidbth.sys) 路径格式为 {00001124-0000-1000-8000-00805f9b34fb}，
        # BLE HOGP (bthleenum.sys) 路径格式为 {00001812-0000-1000-8000-00805f9b34fb}，均不含 "bth" 字样！
        self._bluetooth_path = any(
            token in path.lower()
            for token in ("bth", "bluetooth", "bthport", "00001124-", "00001812-")
        )
        self._kernel32 = kernel32
        self._hid = hid
        self._get_last_error = get_last_error or ctypes.get_last_error

    @property
    def _is_switch2(self) -> bool:
        return self.vid == NINTENDO_VID and self.pid == switch2.PRODUCT_ID

    @property
    def rumble_refresh(self) -> float:
        if self._is_switch2:
            return .012
        return .05 if self.vid == NINTENDO_VID and self.pid in SWITCH_PRO_PIDS else 0.

    @property
    def _is_dualsense(self) -> bool:
        return self.vid == SONY_VID and self.pid in DUALSENSE_PIDS

    def _k32(self):
        return self._kernel32 if self._kernel32 is not None else _get_kernel32()

    def _hid_dll(self):
        return self._hid if self._hid is not None else _get_hid()

    def _acquire_handle(self):
        with self._handle_lock:
            if self._closing or self._handle is None:
                return None
            self._active_ops += 1
            return self._handle

    def _release_handle(self) -> None:
        with self._handle_lock:
            if self._active_ops > 0:
                self._active_ops -= 1
            if self._active_ops == 0:
                self._io_idle.notify_all()

    def start(self) -> bool:
        if (sys.platform != "win32" and self._kernel32 is None) or not self.path:
            return False
        kernel32 = self._k32()
        if kernel32 is None:
            return False
        writable = True
        handle = kernel32.CreateFileW(
            self.path,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            FILE_FLAG_OVERLAPPED,
            None,
        )
        if handle in (None, 0, INVALID_HANDLE_VALUE):
            # 某些蓝牙设备只允许只读打开
            writable = False
            handle = kernel32.CreateFileW(
                self.path,
                GENERIC_READ,
                FILE_SHARE_READ | FILE_SHARE_WRITE,
                None,
                OPEN_EXISTING,
                FILE_FLAG_OVERLAPPED,
                None,
            )
        if handle in (None, 0, INVALID_HANDLE_VALUE):
            return False
        self._writable = writable
        with self._handle_lock:
            self._handle = handle
            self._closing = False
        self._stop.clear()
        self._opened_at = time.monotonic()
        self._last_switch_rumble = None
        self._switch_attempt_at = -1.
        self._last_switch_rumble_at = 0.
        self._output_times = ()
        self.output_attempts = 0
        self.output_min_gap_ms = None
        self._last_ds4_rumble = None
        self._switch_report_len = 0
        self._switch_nonzero_generation = None
        self._last_nonzero_attempt_generation = None
        self._last_nonzero_success_generation = None
        self.nonzero_write_uncertain = False
        self.last_stop_success_generation = None
        self.hardware_may_be_active = False
        self._switch_nonzero_at = 0.0
        self.switch_stop_attempts = 0
        self.switch_stop_successes = 0
        self.switch_last_stop_error = ""
        self.connection_generation += 1
        self.motor_error = ""
        # 重连后重新计数，避免沿用上一次连接的帧数掩盖「这次一帧都没读到」。
        with self._lock:
            self.frames_received = 0
            self.last_report_id = 0
            self.unsupported_reports.clear()
            self._unsupported_since = 0.0
            self._corrupt_change_at = None
            self._unsupported_count = 0
            self._switch_nacks.clear()
            self._switch_nack_exhausted.clear()
            self._switch_nack_recovered.clear()
            self._last_switch_nack_at = 0.0
            self._last_switch_nack_generation = None
            self.read_attempts = 0
            self.read_timeouts = 0
            self.handshake_results.clear()
            self._last_change_at = self._last_valid_at = 0.0
            self._last_packet_at = self._read_heartbeat = 0.0
            self._reading = Reading(connected=False, name=self.name)
            self.report_mode = ""
            self.recovery_attempts = 0
            self.keepalives_sent = 0
            self._seen_bt_full = False
            self._last_recovery_at = 0.0
            self._last_keepalive_at = 0.0
            self._last_feedback_write_at = 0.0
        self.connected = True
        try:
            self._init_device(handle)
            self._thread = threading.Thread(
                target=self._loop, name=f"hid-{self.vid:04x}-{self.pid:04x}", daemon=True
            )
            self._thread.start()
            if self._is_dualsense and self._writable:
                self._keepalive_thread = threading.Thread(
                    target=self._keepalive_loop, args=(self.connection_generation,),
                    name="petitpad-ds-keepalive", daemon=True,
                )
                self._keepalive_thread.start()
        except Exception:
            self.close()
            raise
        return True

    def _request_full_report(self, handle) -> bool:
        """读一次 Feature Report 0x05，触发蓝牙 DualSense 切回完整 0x31 报文。

        这是纯 HID 标准读取，不写入任何马达/扳机状态；回落时重复请求即可，
        不需要重新打开句柄。返回值只表示 Win32 调用是否成功（部分蓝牙栈会
        返回失败但设备仍已切换，故调用方不据此判定结果）。
        """
        hid = self._hid_dll()
        if hid is None or handle in (None, 0, INVALID_HANDLE_VALUE):
            return False
        try:
            buf = ctypes.create_string_buffer(41)
            buf[0] = b"\x05"
            return bool(hid.HidD_GetFeature(handle, buf, len(buf)))
        except OSError:
            return False

    def _init_device(self, handle) -> None:
        """按设备协议做轻量级标准初始化（无副作用）。"""
        try:
            if self._is_dualsense:
                self._request_full_report(handle)
            elif self.vid == NINTENDO_VID and self.pid in SWITCH_PRO_PIDS and self._writable:
                # USB Switch Pro 握手并切到标准 0x30 报文，蓝牙忽略写失败即可。
                # 部分 Windows HID 驱动要求写入缓冲不小于 OutputReportByteLength，
                # 短包会被静默丢弃导致设备一直停在 0x3F / 非标准报告上，
                # 因此短包失败后再补一次 64 字节对齐包。
                results = {}
                if not self._bluetooth_path and self.output_len != 49:
                    results["80-02"] = self._write_switch_cmd(handle, bytes([0x80, 0x02]))
                    time.sleep(0.02)
                    results["80-04"] = self._write_switch_cmd(handle, bytes([0x80, 0x04]))
                    time.sleep(0.02)
                results["03-30"] = self._write_switch_subcmd(handle, 0x03, 0x30)
                time.sleep(0.015)
                # Enable Switch Pro HD Rumble (subcommand 0x48 = 0x01).
                results["48-01"] = self._write_switch_subcmd(handle, 0x48, 0x01)
                # 诊断字段与 diag_snapshot() 并发读写：写入必须在锁内完成，
                # 否则快照里的 dict(self.handshake_results) 可能撞上
                # 「dictionary changed size during iteration」。
                with self._lock:
                    self.handshake_results.update(results)
        except OSError:
            pass

    def _next_pkt(self) -> int:
        val = self._pkt_counter & 0x0F
        self._pkt_counter += 1
        return val

    def _write_raw(self, handle, payload: bytes) -> bool:
        try:
            kernel32 = self._k32()
            if kernel32 is None or handle in (None, 0, INVALID_HANDLE_VALUE):
                return False
            event = kernel32.CreateEventW(None, True, False, None)
            if not event:
                return False
            try:
                buf = ctypes.create_string_buffer(payload, len(payload))
                ov = OVERLAPPED(hEvent=event)
                written = wintypes.DWORD(0)
                ok = kernel32.WriteFile(
                    handle,
                    buf,
                    len(payload),
                    ctypes.byref(written),
                    ctypes.byref(ov),
                )
                if not ok:
                    if self._get_last_error() != ERROR_IO_PENDING:
                        return False
                    wait = kernel32.WaitForSingleObject(event, 80)
                    if wait == WAIT_OBJECT_0:
                        return bool(
                            kernel32.GetOverlappedResult(
                                handle, ctypes.byref(ov), ctypes.byref(written), False
                            )
                        ) and written.value == len(payload)
                    # 超时后取消并等待异步 I/O 终态，确保内核不再访问 OVERLAPPED / 缓冲区 / 事件
                    kernel32.CancelIoEx(handle, ctypes.byref(ov))
                    completed = bool(
                        kernel32.GetOverlappedResult(
                            handle, ctypes.byref(ov), ctypes.byref(written), True
                        )
                    )
                    return completed and written.value == len(payload)
                # 同步写入也必须核对实际写入字节数，短写不是完整报告成功。
                return written.value == len(payload)
            finally:
                kernel32.CloseHandle(event)
        except OSError:
            return False

    def _write_switch_cmd(self, handle, payload: bytes) -> bool:
        """Switch Pro 握手：先按协议短包，失败再补 64 字节对齐包。"""
        if self._write_raw(handle, payload):
            return True
        padded = bytearray(64)
        padded[: len(payload)] = payload
        return self._write_raw(handle, bytes(padded))

    def _write_switch_subcmd(self, handle, subcmd: int, arg: int) -> bool:
        """发送 Switch Pro 0x01 子命令：自适应 USB(64B) 与蓝牙(49B) 输出报告长度。"""
        candidates = self._switch_sizes()
        pkt_no = self._next_pkt()
        for size in candidates:
            pkt = bytearray(size)
            pkt[0] = 0x01
            pkt[1] = pkt_no
            pkt[2:6] = SWITCH_PRO_NEUTRAL_RUMBLE
            pkt[6:10] = SWITCH_PRO_NEUTRAL_RUMBLE
            pkt[10] = subcmd & 0xFF
            pkt[11] = arg & 0xFF
            if self._write_raw(handle, bytes(pkt)):
                self._switch_report_len = size
                return True
        return False

    def _switch_sizes(self):
        preferred = self._switch_report_len or (self.output_len if self.output_len >= 12 else 0)
        preferred = preferred or (49 if self._bluetooth_path or self.transport == "hid-bt" else 64)
        return tuple(dict.fromkeys((preferred, 49, 64)))

    @property
    def usb_feedback_ready(self):
        # 只读打开的 DualSense USB 不得报告为可写入震动：输入可用 ≠ 震动输出可用。
        return (self.connected and self._writable
                and self.vid == SONY_VID and self.pid in DUALSENSE_PIDS
                and self.transport == "hid-usb" and self.report_mode == REPORT_MODE_USB_FULL
                and self.input_len == 64 and self.output_len == 48 and not self._bluetooth_path)

    @property
    def dualsense_bt_feedback_ready(self) -> bool:
        return bool(
            self.connected and self._writable and self._is_dualsense
            and self.transport == "hid-bt" and self.frames_received > 0
        )

    @property
    def ds4_feedback_ready(self) -> bool:
        return bool(
            self.connected and self._writable
            and self.vid == SONY_VID and self.pid in DUALSHOCK4_PIDS
            and self.frames_received > 0
        )

    @property
    def switch_init_mode(self) -> str:
        """Classify NS Pro rumble init state from *consistent* evidence only.

        One of: 标准模式已确认 / 兼容模式已确认 / 兼容模式待验证 /
        输入正常但震动能力未知 / 震动初始化失败 / 震动明确被拒绝 / 非NS设备。
        A lone ``ack48=True`` is never sufficient: contradictory ACKs and the
        current report mode are always considered.
        """
        if self._is_switch2:
            return ("兼容模式已确认" if self.connected and self._writable
                    and self.transport == "hid-usb" and self.frames_received
                    and self.handshake_results.get("winusb") else "震动初始化失败")
        if not (self.connected and self.vid == NINTENDO_VID and self.pid in SWITCH_PRO_PIDS):
            return "非NS设备"
        if not self._writable:
            return "震动初始化失败"
        ack03 = self.handshake_results.get("ack03")
        ack48 = self.handshake_results.get("ack48")
        # 单次迟到 NACK 不再永久拒绝：先进入有界重试，只有重试耗尽（或设备
        # 真正不支持）才维持“震动明确被拒绝”，保留最终拒绝语义。
        if self._switch_nack_rejected("ack48") or self._switch_nack_rejected("ack03"):
            return "震动明确被拒绝"
        wrote = bool(self.handshake_results.get("03-30")
                     and self.handshake_results.get("48-01"))
        if not wrote:
            return "震动初始化失败"
        if self.frames_received <= 0:
            return "输入正常但震动能力未知"
        # 写入完成且无 NACK：区分标准模式（ack48 明确成功）与兼容模式
        # （0x48 无逐包 ACK，需可靠设备身份 + 当前有效输入报告）。
        if ack48 is True:
            return "标准模式已确认"
        reliable = bool(self.name and any(
            token in self.name.lower() for token in ("pro controller", "switch", "pro")))
        if reliable and self.last_report_id in (0x30, 0x3F):
            return "兼容模式已确认"
        return "兼容模式待验证"

    @property
    def switch_feedback_ready(self) -> bool:
        if self._is_switch2:
            return bool(self.connected and self._writable and self.transport == "hid-usb"
                        and self.frames_received and self.handshake_results.get("winusb"))
        if not (self.connected and self.vid == NINTENDO_VID and self.pid in SWITCH_PRO_PIDS):
            return False
        if not self._writable:
            return False
        # 统一走“一致性证据”判定：明确 NACK、矛盾 ACK、当前报告模式都会
        # 参与判断，杜绝仅凭 ack48=True 认定所有初始化步骤成功。
        return self.switch_init_mode in ("标准模式已确认", "兼容模式已确认")

    @property
    def switch_paced(self):
        return self.vid == NINTENDO_VID and self.pid in SWITCH_PRO_PIDS

    def switch_delay(self):
        return max(0., self._switch_attempt_at + .030 - time.monotonic())

    @property
    def switch_status(self):
        if not self.switch_paced:
            return ""
        if self._switch_nack_rejected("ack48"):
            return "设备拒绝 0x48"
        if not self.switch_feedback_ready:
            return "震动初始化未完成"
        if self.handshake_results.get("ack48"):
            return "已收到 0x48 应答"
        return "已写入，未确认应答（兼容模式）"

    @property
    def feedback_ready(self) -> bool:
        return bool(
            self.usb_feedback_ready
            or self.dualsense_bt_feedback_ready
            or self.ds4_feedback_ready
            or self.switch_feedback_ready
        )

    @property
    def feedback_kind(self) -> str:
        if self.usb_feedback_ready:
            return "dualsense"
        if self.dualsense_bt_feedback_ready:
            return "dualsense_bt"
        if self.ds4_feedback_ready:
            return "ds4"
        if self.switch_feedback_ready:
            return "switch2_pro" if self._is_switch2 else "switch_pro"
        return ""

    @property
    def feedback_name(self) -> str:
        if self.usb_feedback_ready:
            return self.name or "USB DualSense"
        if self.dualsense_bt_feedback_ready:
            return self.name or "蓝牙 DualSense"
        if self.ds4_feedback_ready:
            return self.name or "DualShock 4 无线控制器"
        if self.switch_feedback_ready:
            return self.name or "Switch Pro 控制器"
        return self.name or ""

    @property
    def supports_hd_audio(self) -> bool:
        return bool(self.usb_feedback_ready)

    @property
    def supports_triggers(self) -> bool:
        return bool(self.usb_feedback_ready or self.dualsense_bt_feedback_ready)

    def write_feedback(self, packet):
        with self._output_lock:
            if not self.usb_feedback_ready or len(packet) != 48 or packet[0] != 2:
                return False
            handle = self._acquire_handle()
            if handle is None:
                return False
            try:
                self.output_attempts += 1
                ok = self._write_raw(handle, packet)
                if ok:
                    self.written_left, self.written_right = packet[4]/255, packet[3]/255
                    self.motor_error = ""
                    self._last_feedback_write_at = time.monotonic()
                else:
                    self.motor_error = "DualSense USB 反馈写入失败，请检查数据线连接"
                return ok
            finally:
                self._release_handle()

    def write_dualsense_bt(self, state) -> bool:
        """Send DualSense Bluetooth output report 0x31 + CRC32 (rumble + adaptive triggers)."""
        from .feedback_device import Output
        from .haptics import build_bt_report

        with self._output_lock:
            if not self.dualsense_bt_feedback_ready:
                return False
            # Bluetooth never uses 4-channel WASAPI HD audio; force motor emulation.
            bt_state = Output(left=state.left, right=state.right, l2=state.l2, r2=state.r2, audio=False)
            usb_pkt = bt_state.encode()
            seq = self._bt_seq & 0x0F
            self._bt_seq += 1
            payload = build_bt_report(usb_pkt[1:48], sequence=seq)
            handle = self._acquire_handle()
            if handle is None:
                return False
            try:
                self.output_attempts += 1
                ok = self._write_raw(handle, payload)
                if ok:
                    self.written_left, self.written_right = usb_pkt[4]/255, usb_pkt[3]/255
                    self.motor_error = ""
                    self._last_feedback_write_at = time.monotonic()
                else:
                    self.motor_error = "DualSense 蓝牙反馈写入失败，请检查蓝牙连接稳定性"
                return ok
            finally:
                self._release_handle()

    def write_ds4_rumble(self, left: float, right: float) -> bool:
        """Send DualShock 4 USB (0x05) or Bluetooth (0x11 + CRC32) dual-motor rumble report."""
        from .haptics import build_ds4_bt_report, build_ds4_usb_report

        with self._output_lock:
            if not self.ds4_feedback_ready:
                self._last_ds4_rumble = None
                return False
            l_norm = min(1.0, max(0.0, float(left)) / 0.45)
            r_norm = min(1.0, max(0.0, float(right)) / 0.45)
            target = (int(round(l_norm * 255)), int(round(r_norm * 255)))
            if target == self._last_ds4_rumble and target == (0, 0):
                return True
            payload = (
                build_ds4_bt_report(l_norm, r_norm)
                if self.transport == "hid-bt"
                else build_ds4_usb_report(l_norm, r_norm)
            )
            handle = self._acquire_handle()
            if handle is None:
                self._last_ds4_rumble = None
                return False
            try:
                self.output_attempts += 1
                ok = self._write_raw(handle, payload)
                if ok:
                    self.written_left, self.written_right = target[0]/255, target[1]/255
                    self._last_ds4_rumble = target
                    # 归零成功同样是通信恢复的证据，必须清除历史写入错误。
                    self.motor_error = ""
                else:
                    self._last_ds4_rumble = None
                    self.motor_error = "DualShock 4 震动写入失败，请检查连接"
                return ok
            finally:
                self._release_handle()

    def write_switch_rumble(self, left: float, right: float, hz=()) -> bool:
        """Send HD Rumble (0x10) or HD Rumble 2 (0x02) from mixer levels."""
        with self._output_lock:
            if not self.switch_feedback_ready:
                self._last_switch_rumble = None
                return False
            # 紧急停止/静音配置变化可能在写入进行中发生；每个后续报文字节前
            # 复查代次，停止后绝不再提交新的非零备用包。
            cancel_gen = getattr(self, "_output_cancel_generation", 0)
            if self._is_switch2:
                rumble_bytes = switch2.rumble_packet(left, right, 0)
                neutral = switch2.NEUTRAL
                # Switch 2 不走 switch_paced 的 30ms 时序，但设备级持续保护
                # 必须看到实际编码后的左右振幅，不能永远记录为零。
                s2_left, s2_right = switch2.rumble_levels(rumble_bytes)
            else:
                l_amp = min(.85, max(0., left) / .45 * .85)
                r_amp = min(.85, max(0., right) / .45 * .85)
                hf, lf, hr, lr = hz or (280., 140., 340., 170.)
                rumble_bytes = (
                    encode_switch_hd_rumble(l_amp, high_freq=hf, low_freq=lf)
                    + encode_switch_hd_rumble(r_amp, high_freq=hr, low_freq=lr)
                )
                neutral = SWITCH_PRO_NEUTRAL_RUMBLE * 2
            now = time.monotonic()
            if rumble_bytes == self._last_switch_rumble:
                if rumble_bytes == neutral or (now - self._last_switch_rumble_at) < self.rumble_refresh:
                    return True
            generation = self.connection_generation
            if self.switch_paced:
                delay = self.switch_delay()
                if delay:
                    time.sleep(delay)  # dedicated writer, never the input loop
                if generation != self.connection_generation or not self.switch_feedback_ready:
                    return False
                # 刚收到 NACK 的冷却期内不再提交新的非零包；冷却结束后再由
                # _maybe_retry_switch_nack() 重发握手并恢复输出。
                if (rumble_bytes != neutral
                        and self._last_switch_nack_generation == generation
                        and now - self._last_switch_nack_at < SWITCH_NACK_COOLDOWN):
                    return False
            handle = self._acquire_handle()
            if handle is None:
                self._last_switch_rumble = None
                return False
            try:
                sequence = self._next_pkt()
                # 任何非零报告一旦提交给底层 I/O 尝试，硬件就可能已经起振；
                # 在此之前记录 attempt 代次，保证 NACK/超时/不确定结果后仍可
                # 通过独立的紧急中性停止清理（问题3.1）。
                if rumble_bytes != neutral:
                    self._last_nonzero_attempt_generation = generation
                    self.nonzero_write_uncertain = True
                    self.hardware_may_be_active = True
                if cancel_gen != getattr(self, "_output_cancel_generation", 0):
                    self._last_switch_rumble = None
                    return False
                if self._is_switch2:
                    stamp = time.monotonic()
                    self._switch_attempt_at = stamp
                    self.output_attempts += 1
                    self._output_times = tuple(t for t in self._output_times if t > stamp-1) + (stamp,)
                    ok = self._write_raw(handle, switch2.rumble_packet(left, right, sequence))
                else:
                    base = bytes((0x10, sequence)) + rumble_bytes
                    for index, size in enumerate(self._switch_sizes()):
                        if index:
                            time.sleep(self.switch_delay())
                            if cancel_gen != getattr(self, "_output_cancel_generation", 0):
                                self._last_switch_rumble = None
                                return False
                        if generation != self.connection_generation or not self.switch_feedback_ready:
                            self._last_switch_rumble = None
                            return False
                        if (rumble_bytes != neutral
                                and self._last_switch_nack_generation == generation
                                and time.monotonic() - self._last_switch_nack_at < SWITCH_NACK_COOLDOWN):
                            self._last_switch_rumble = None
                            return False
                        stamp = time.monotonic()
                        if self._switch_attempt_at > 0:
                            gap = (stamp - self._switch_attempt_at) * 1000
                            self.output_min_gap_ms = round(min(gap, self.output_min_gap_ms or gap), 2)
                        self._switch_attempt_at = stamp
                        self.output_attempts += 1
                        self._output_times = tuple(t for t in self._output_times if t > stamp-1) + (stamp,)
                        ok = self._write_raw(handle, base.ljust(size, b"\0"))
                        if ok:
                            self._switch_report_len = size
                            break
                if ok:
                    self._last_switch_rumble = rumble_bytes
                    self._last_switch_rumble_at = time.monotonic()
                    if rumble_bytes != neutral:
                        # 成功写入：既记 attempt 也记 success，清除“结果不确定”。
                        self._switch_nonzero_generation = generation
                        self._last_nonzero_success_generation = generation
                        self.nonzero_write_uncertain = False
                        self._switch_nonzero_at = time.monotonic()
                    if self.switch_paced:
                        self.written_left = l_amp if rumble_bytes[:4] != SWITCH_PRO_NEUTRAL_RUMBLE else 0.
                        self.written_right = r_amp if rumble_bytes[4:] != SWITCH_PRO_NEUTRAL_RUMBLE else 0.
                    elif self._is_switch2:
                        self.written_left = s2_left if rumble_bytes != neutral else 0.
                        self.written_right = s2_right if rumble_bytes != neutral else 0.
                    if rumble_bytes == neutral:
                        self._record_switch_stop(generation)
                    self.motor_error = ""  # 成功写入（含归零）必须清除历史错误
                else:
                    self._last_switch_rumble = None
                    # 写入明确失败但非零尝试已提交：硬件状态仍未知，保留 uncertain
                    # 供紧急停止；不虚报 success generation。
                    self.motor_error = "震动写入失败，请检查 USB 或蓝牙连接"
                return ok
            finally:
                self._release_handle()

    def _record_switch_stop(self, generation):
        self.written_left = self.written_right = 0.
        self._last_nonzero_success_generation = None
        self.nonzero_write_uncertain = False
        self.hardware_may_be_active = False
        self.last_stop_success_generation = generation
        self.switch_last_stop_error = ""

    def can_attempt_emergency_stop(self) -> bool:
        """独立的安全清理资格：不依赖普通启震状态或 ACK。

        只允许对已确认身份、当前代次曾尝试过非零输出且仍物理连接的设备
        发送中性报告；不向未知设备或只读接口发送任何厂商报文。
        """
        # 只要本代次“尝试过”非零写入（无论成功/失败/结果不确定），硬件就可能
        # 处于驱动状态，必须允许安全中性停止。仅用 success generation 会漏掉
        # 已提交但返回失败的写入（迟到 NACK / 超时）。
        attempted = (self._last_nonzero_attempt_generation == self.connection_generation
                     or self._switch_nonzero_generation == self.connection_generation)
        return bool(self.switch_paced and not self._is_switch2
                    and self.connected and self._writable and attempted)

    def emergency_stop_switch(self) -> bool:
        """迟到 NACK / 初始化失败后的初代 Pro 归零路径（仅中性报告）。"""
        with self._output_lock:
            if not self.can_attempt_emergency_stop():
                return False
            generation = self.connection_generation
            delay = self.switch_delay()
            if delay:
                time.sleep(delay)  # 仅输出线程；绝不阻塞输入线程
            if generation != self.connection_generation or not self.connected:
                return False
            handle = self._acquire_handle()
            if handle is None:
                return False
            try:
                self.switch_stop_attempts += 1
                packet = bytes((0x10, self._next_pkt())) + SWITCH_PRO_NEUTRAL_RUMBLE * 2
                ok = False
                # 与正常震动路径统一发送时序：每一次实际写入尝试（含失败尝试）
                # 都记录时间戳并遵守最小间隔，64B 失败后 49B 备用不再瞬间连发。
                for index, size in enumerate(self._switch_sizes()):
                    if index:
                        wait = self.switch_delay()
                        if wait:
                            time.sleep(wait)
                        if generation != self.connection_generation or not self.connected:
                            return False
                    stamp = time.monotonic()
                    if self._switch_attempt_at > 0:
                        gap = (stamp - self._switch_attempt_at) * 1000
                        self.output_min_gap_ms = round(min(gap, self.output_min_gap_ms or gap), 2)
                    self._switch_attempt_at = stamp
                    self.output_attempts += 1
                    self._output_times = tuple(t for t in self._output_times if t > stamp - 1) + (stamp,)
                    ok = self._write_raw(handle, packet.ljust(size, b"\0"))
                    if ok:
                        self._switch_report_len = size
                        break
                if ok:
                    self.switch_stop_successes += 1
                    self._last_switch_rumble = None
                    self._last_switch_rumble_at = time.monotonic()
                    self._switch_attempt_at = time.monotonic()
                    self._record_switch_stop(generation)
                    self.motor_error = ""
                else:
                    self.switch_last_stop_error = "中性停止报告写入失败"
                return ok
            finally:
                self._release_handle()

    def force_zero(self, state):
        with self._output_lock:
            self._last_switch_rumble = self._last_ds4_rumble = None
            ok = self.write_output(state)
            if not ok and self.can_attempt_emergency_stop():
                # 普通输出资格被 NACK / 初始化失败撤销后，仍允许清理本代次
                # 之前输出过的非零震动；不发送任何非零数据。
                ok = self.emergency_stop_switch()
            return ok

    def write_output(self, state) -> bool:
        if self.usb_feedback_ready:
            return self.write_feedback(state.encode())
        if self.dualsense_bt_feedback_ready:
            return self.write_dualsense_bt(state)
        if self.ds4_feedback_ready:
            return self.write_ds4_rumble(state.left, state.right)
        if self.switch_feedback_ready:
            return self.write_switch_rumble(state.left, state.right, getattr(state, "switch_hz", ()))
        return False

    def rumble(self, strength: float = 0.45, duration: float = 0.22) -> bool:
        """向 DualSense USB 或 Switch Pro 发送一次轻柔震动脉冲。"""
        if not self.connected or self.usb_feedback_ready:
            return False
        if self.switch_feedback_ready:
            level = max(0.0, min(0.45, float(strength) * 0.45))
            ok = self.write_switch_rumble(level, level)
            if ok and level > 0.0:
                def _stop_switch() -> None:
                    time.sleep(max(0.05, min(0.8, duration)))
                    self.write_switch_rumble(0.0, 0.0)
                threading.Thread(target=_stop_switch, daemon=True).start()
            return ok
        if self.vid == SONY_VID and self.pid in DUALSENSE_PIDS:
            level = max(0, min(255, int(strength * 180)))
            pkt = bytearray(48)
            pkt[0] = 0x02
            pkt[1] = 0x03  # enable compatible rumble motors
            pkt[3] = level
            pkt[4] = level
            handle = self._acquire_handle()
            if handle is None:
                return False
            try:
                ok = self._write_raw(handle, bytes(pkt))
            finally:
                self._release_handle()
            if ok:
                def _stop_motor() -> None:
                    time.sleep(max(0.05, min(0.8, duration)))
                    with self._output_lock:
                        stop_handle = self._acquire_handle()
                        if stop_handle is None:
                            return
                        try:
                            self._write_raw(stop_handle, self._dualsense_stop_payload_locked())
                        finally:
                            self._release_handle()

                threading.Thread(target=_stop_motor, daemon=True).start()
            return ok
        return False

    def feedback(
        self,
        rumble: float = 0.0,
        *,
        trigger_strength: float = 0.0,
        trigger_frequency: int = 40,
        trigger: str = "both",
        duration: float = 0.22,
        trigger_ramp: bool = False,
        high: float | None = None,
        low: float | None = None,
        auto_off: bool = True,
    ) -> bool:
        """发送一次 DualSense 触觉反馈（手柄震动 + 自适应扳机震动）。

        USB 走 output report 0x02；蓝牙走 0x31 + CRC32。duration 后自动发关闭包，
        避免扳机震动/马达持续运行。仅 DualSense 有效，其它手柄返回 False。
        high/low 可分别控制高频/低频马达，用来做下沉感与步伐感；
        trigger_ramp 让扳机强度随行程线性递增（捕捉昆虫）。
        """
        from .haptics import build_bt_report, build_usb_report

        if not self.connected or self.usb_feedback_ready:
            return False
        if self.vid != SONY_VID or self.pid not in DUALSENSE_PIDS:
            return False
        high = rumble if high is None else high
        low = rumble if low is None else low
        if high <= 0.0 and low <= 0.0 and trigger_strength <= 0.0:
            return False

        handle = self._acquire_handle()
        if handle is None:
            return False
        try:
            usb = build_usb_report(
                rumble,
                trigger_strength=trigger_strength,
                trigger_frequency=trigger_frequency,
                trigger=trigger,
                trigger_ramp=trigger_ramp,
                high=high,
                low=low,
            )
            payload = self._to_output_bytes(usb)
            ok = self._write_raw(handle, payload)
        finally:
            self._release_handle()

        if ok and auto_off and (high > 0.0 or low > 0.0 or trigger_strength > 0.0):
            def _stop() -> None:
                time.sleep(max(0.02, min(1.0, duration)))
                with self._output_lock:
                    stop_handle = self._acquire_handle()
                    if stop_handle is None:
                        return
                    try:
                        self._write_raw(stop_handle, self._dualsense_stop_payload_locked())
                    finally:
                        self._release_handle()

            threading.Thread(target=_stop, daemon=True).start()
        return ok

    def _dualsense_stop_payload_locked(self) -> bytes:
        """Build explicit classic-motor stop bytes for the active transport (caller holds _output_lock)."""
        from .feedback_device import RESET
        from .haptics import build_bt_report

        usb = RESET.encode()
        if self.transport == "hid-bt" or self.dualsense_bt_feedback_ready:
            seq = self._bt_seq & 0x0F
            self._bt_seq += 1
            return build_bt_report(usb[1:48], sequence=seq)
        return usb

    def clear_feedback(self) -> bool:
        """立即关闭握把与扳机效果（含 USB DualSense 传统马达显式归零）。"""
        with self._output_lock:
            self._last_switch_rumble = self._last_ds4_rumble = None
            if self.switch_feedback_ready:
                return self.write_switch_rumble(0., 0.)
            if self.ds4_feedback_ready:
                return self.write_ds4_rumble(0., 0.)
            if not self.connected or self.vid != SONY_VID or self.pid not in DUALSENSE_PIDS:
                return False
            handle = self._acquire_handle()
            if handle is None:
                return False
            try:
                payload = self._dualsense_stop_payload_locked()
                ok = self._write_raw(handle, payload)
                if ok:
                    self.motor_error = ""
                    self._last_feedback_write_at = time.monotonic()
                else:
                    self.motor_error = "DualSense 停止震动写入失败，请检查连接"
                return ok
            finally:
                self._release_handle()

    def _to_output_bytes(self, usb_report: bytes) -> bytes:
        """按传输方式把 48 字节 USB 报告转成实际写入的字节。"""
        from .haptics import build_bt_report

        if self.transport == "hid-bt":
            return build_bt_report(usb_report[1:48])
        return usb_report

    def _bt_simple_expected(self, rid: int) -> bool | None:
        """告诉解析器当前 0x01 帧是否应按蓝牙简化报告解析。

        True  = 明确是蓝牙回落（见过 0x31 / 78B 输入报告长度 / 蓝牙设备路径）
        None  = 交给解析器的内容启发式（USB 完整报告会判为 False）
        """
        if rid != 0x01 or not self._is_dualsense:
            return None
        if self._seen_bt_full or self.input_len > 64 or self._bluetooth_path:
            return True
        return None

    def _recover_full_report(self) -> None:
        """检测到蓝牙简化报告时节流地重新请求完整 0x31 模式。"""
        now = time.monotonic()
        if self._last_recovery_at and now - self._last_recovery_at < RECOVERY_COOLDOWN:
            return
        self._last_recovery_at = now
        self.recovery_attempts += 1
        handle = self._acquire_handle()
        if handle is None:
            return
        try:
            self._request_full_report(handle)
        finally:
            self._release_handle()

    def _recover_switch_full_mode(self, *, force: bool = False) -> None:
        """重发 0x03/0x48，恢复 0x30 完整报告与震动；NACK 重试走 force 路径。"""
        now = time.monotonic()
        if not force and self._last_recovery_at and now - self._last_recovery_at < RECOVERY_COOLDOWN:
            return
        self._last_recovery_at = now
        self.recovery_attempts += 1
        handle = self._acquire_handle()
        if handle is None:
            return
        try:
            with self._output_lock:
                ok_30 = self._write_switch_subcmd(handle, 0x03, 0x30)
                ok_48 = self._write_switch_subcmd(handle, 0x48, 0x01)
                self._last_switch_rumble = None
            with self._lock:
                if ok_30:
                    self.handshake_results["03-30"] = True
                    self._switch_nacks.pop("ack03", None)
                    self._switch_nack_exhausted.discard("ack03")
                    self._switch_nack_recovered.add("ack03")
                if ok_48:
                    self.handshake_results["48-01"] = True
                    self._switch_nacks.pop("ack48", None)
                    self._switch_nack_exhausted.discard("ack48")
                    self._switch_nack_recovered.add("ack48")
        finally:
            self._release_handle()

    def _switch_nack_rejected(self, key: str) -> bool:
        """NACK 是否已用尽重试预算；未用尽时不再视为永久拒绝。

        直接写入 handshake_results[key]=False（测试与显式拒绝路径）仍按最终
        拒绝处理；只有经由 _handle_frame 记录、仍在重试预算内的 NACK 才放宽。
        """
        with self._lock:
            if key in self._switch_nack_recovered:
                return False
            state = self._switch_nacks.get(key)
            if state is not None:
                return int(state["retries"]) >= SWITCH_NACK_MAX_RETRIES
            return key in self._switch_nack_exhausted or self.handshake_results.get(key) is False

    def _maybe_retry_switch_nack(self) -> None:
        """按冷却与次数上限重发握手子命令，杜绝一次迟到 NACK 永久停震。"""
        if not (self.switch_paced and not self._is_switch2 and self.connected and self._writable):
            return
        now = time.monotonic()
        with self._lock:
            pending = [key for key, state in self._switch_nacks.items()
                       if int(state["retries"]) < SWITCH_NACK_MAX_RETRIES
                       and now - float(state["at"]) >= SWITCH_NACK_COOLDOWN]
            for key in pending:
                state = self._switch_nacks[key]
                state["retries"] = int(state["retries"]) + 1
                if int(state["retries"]) >= SWITCH_NACK_MAX_RETRIES:
                    # 仍保留握手诊断，但维持“真实不支持”的最终拒绝语义。
                    self._switch_nack_exhausted.add(key)
        if pending:
            self._recover_switch_full_mode(force=True)

    def _keepalive_loop(self, generation: int) -> None:
        # 即使保活本身卡在 WriteFile，也不占用接收输入报告的线程。
        while self.connected and self.connection_generation == generation:
            if self._stop.wait(.5) or self.connection_generation != generation:
                break
            self._maybe_keepalive()

    def _maybe_keepalive(self) -> None:
        """蓝牙 DualSense 周期性零强度保活，减少链路回落到 0x01 简化报告。

        发送的是 build_usb_report(0.0, trigger_strength=0.0)：flags=0、马达=0、
        自适应扳机块为 disengage(0x05)，**不含任何震动或阻力**，并会退出传统
        马达仿真、恢复音频触觉模式。仅用于让 HID 输出通道保持活跃，USB 设备不发送。

        与震动输出线程共用 _output_lock 和序号计数；若近期有真实震动写入则跳过，
        避免保活包覆盖正在输出的震动或打乱蓝牙序号。
        """
        if not self._is_dualsense or self.transport != "hid-bt":
            return
        now = time.monotonic()
        if self._last_keepalive_at and now - self._last_keepalive_at < KEEPALIVE_INTERVAL:
            return
        if self._last_feedback_write_at and now - self._last_feedback_write_at < KEEPALIVE_INTERVAL:
            return
        if not self._output_lock.acquire(blocking=False):
            return
        try:
            now = time.monotonic()
            if self._stop.is_set() or not self.connected or not self._writable or self.transport != "hid-bt":
                return
            if self._last_feedback_write_at and now - self._last_feedback_write_at < KEEPALIVE_INTERVAL:
                return
            if self._last_keepalive_at and now - self._last_keepalive_at < KEEPALIVE_INTERVAL:
                return
            self._last_keepalive_at = now
            handle = self._acquire_handle()
            if handle is None:
                return
            try:
                from .haptics import build_bt_report, build_usb_report

                off = build_usb_report(0.0, trigger_strength=0.0)
                seq = self._bt_seq & 0x0F
                self._bt_seq += 1
                payload = build_bt_report(off[1:48], sequence=seq)
                if self._write_raw(handle, payload):
                    self.keepalives_sent += 1
            finally:
                self._release_handle()
        finally:
            self._output_lock.release()

    def _handle_frame(self, raw: bytes) -> None:
        """处理一帧原生 HID 输入（同步；供 _loop 与回归测试共用）。"""
        if not raw:
            return
        rid = int(raw[0])
        if self.switch_paced and rid == 0x21 and len(raw) >= 15 and raw[14] in (3, 0x48):
            nack_key = f"ack{raw[14]:02x}"
            acknowledged = bool(raw[13] & 0x80)
            with self._lock:
                self.handshake_results[nack_key] = acknowledged
                if acknowledged:
                    # 迟到的 ACK 必须撤销此前的拒绝标记，否则一次干扰就永久停震。
                    self._switch_nacks.pop(nack_key, None)
                    self._switch_nack_exhausted.discard(nack_key)
                else:
                    self._switch_nack_recovered.discard(nack_key)
                    self._last_switch_nack_at = time.monotonic()
                    self._last_switch_nack_generation = self.connection_generation
                    state = self._switch_nacks.setdefault(
                        nack_key, {"at": 0.0, "count": 0, "retries": 0})
                    state["at"] = time.monotonic()
                    state["count"] = int(state["count"]) + 1
            return
        parsed = parse_hid_report(
            self.vid,
            self.pid,
            raw,
            name=self.name,
            bt_simple=self._bt_simple_expected(rid),
        )
        recover = False
        recover_switch = False
        with self._lock:
            self._last_packet_at = time.monotonic()
            if parsed is not None:
                reading, battery = parsed
                mode = reading.report_mode or ""
                if rid in (0x31, 0x11):
                    self.transport = "hid-bt"
                    self._seen_bt_full = True
                elif rid == 0x01:
                    # 蓝牙简化模式同样要按 hid-bt 发 output report，否则
                    # 少了 0x31 头与 CRC32，保活 / 恢复包设备根本不认。
                    # 已经确认的蓝牙证据（路径 / 0x11 或 0x31 完整帧 / 49B
                    # 端点）永远优先；一帧可解析的 0x01 不能把 DS4 切回 USB。
                    bt_evidence = bool(
                        self._bluetooth_path or self._seen_bt_full
                        or mode == REPORT_MODE_BT_SIMPLE
                        or self.input_len == 49 or self.output_len == 49
                    )
                    self.transport = "hid-bt" if bt_evidence else "hid-usb"
                elif self._is_switch2:
                    self.transport = "hid-bt" if self._bluetooth_path else "hid-usb"
                elif rid in (0x30, 0x3F):
                    if rid == 0x3F:
                        self._seen_bt_full = True
                    self.transport = (
                        "hid-bt"
                        if (
                            self._bluetooth_path
                            or self._seen_bt_full
                            or rid == 0x3F
                            or self.input_len == 49
                            or self.output_len == 49
                        )
                        else "hid-usb"
                    )
                self.frames_received += 1
                self.last_report_id = rid
                reading.data_ok = True
                reading.frames = self.frames_received
                reading.last_report_id = f"0x{rid:02X}"
                if mode:
                    self.report_mode = mode
                reading.report_mode = self.report_mode
                prev = self._reading
                if (self.frames_received == 1 or prev.pressed != reading.pressed
                        or (prev.left_x, prev.left_y, prev.right_x, prev.right_y, prev.left_trigger, prev.right_trigger)
                        != (reading.left_x, reading.left_y, reading.right_x, reading.right_y,
                            reading.left_trigger, reading.right_trigger)):
                    self._last_change_at = self._last_packet_at
                self._reading = reading
                # 记录有效帧时刻：read() 用它在输入停滞时释放旧按键（H2）。
                self._last_valid_at = self._last_packet_at
                # 任何合法帧都证明解析路径仍活着，清零未解析帧累积。
                self._unsupported_since = 0.0
                self._unsupported_count = 0
                self._corrupt_change_at = None
                if battery is not None:
                    self.battery = battery
                recover = mode == REPORT_MODE_BT_SIMPLE and self._is_dualsense
                recover_switch = (
                    rid == 0x3F
                    and self._writable
                    and self.vid == NINTENDO_VID
                    and self.pid in SWITCH_PRO_PIDS
                )
            else:
                # 设备在线但报告格式不被解析（蓝牙 Pro / 新型号协议），
                # 记下报文 ID，界面可直接告诉用户「卡在哪一帧」。
                self.last_report_id = rid
                self.unsupported_reports[rid] = self.unsupported_reports.get(rid, 0) + 1
                if not self._unsupported_since:
                    self._unsupported_since = self._last_packet_at
                self._unsupported_count += 1
                # A truncated change report may be the only release packet.
                # Do not expire silence, unrelated replies or valid long holds.
                if (rid in (0x3F, 0x30) and self._change_only_input()
                        and self._corrupt_change_at is None):
                    self._corrupt_change_at = self._last_packet_at
                # 持续到达的未知帧不能无限等待：先尝试协议恢复，若仍不恢复
                # 则由 input_stalled() 触发 reader 重建（重建前会安全归零）。
                if (self._unsupported_count >= UNSUPPORTED_STREAK_MIN
                        and self._last_packet_at - self._unsupported_since >= HID_INPUT_STALE_SECONDS):
                    recover = self._is_dualsense
                    recover_switch = self.switch_paced and self._writable
        if recover:
            self._recover_full_report()
        elif recover_switch:
            self._recover_switch_full_mode()

    def _loop(self) -> None:
        # A dead worker must never leave a permanently "connected" handle.
        try:
            self._read_loop()
        finally:
            # On an intentional stop close() owns the connection transition.
            if not self._stop.is_set():
                self.connected = False

    def _read_loop(self) -> None:
        kernel32 = self._k32()
        if kernel32 is None:
            self.connected = False
            return
        event = kernel32.CreateEventW(None, True, False, None)
        if not event:
            self.connected = False
            return
        buf = ctypes.create_string_buffer(128)
        try:
            if self._is_switch2 and not self._bluetooth_path:
                # Keep WinUSB timeouts off the mapping thread and out of the device lock.
                ready = switch2.start_usb(self.path, kernel32, self._stop)
                with self._lock:
                    self.handshake_results["winusb"] = ready
            while not self._stop.is_set():
                self._maybe_retry_switch_nack()
                handle = self._acquire_handle()
                if handle is None:
                    break
                try:
                    kernel32.ResetEvent(event)
                    ov = OVERLAPPED(hEvent=event)
                    read_bytes = wintypes.DWORD(0)
                    # 诊断计数与 diag_snapshot() 并发读写，统一持锁递增。
                    with self._lock:
                        self.read_attempts += 1
                        self._read_heartbeat = time.monotonic()
                    ok = kernel32.ReadFile(
                        handle,
                        buf,
                        len(buf),
                        ctypes.byref(read_bytes),
                        ctypes.byref(ov),
                    )
                    if not ok:
                        err = self._get_last_error()
                        if err == ERROR_IO_PENDING:
                            wait = kernel32.WaitForSingleObject(event, READ_WAIT_MS)
                            if wait == WAIT_OBJECT_0:
                                if not kernel32.GetOverlappedResult(
                                    handle, ctypes.byref(ov), ctypes.byref(read_bytes), False
                                ):
                                    self.connected = False
                                    break
                            else:
                                # 超时或取消：先 CancelIoEx，再阻塞等待 I/O 终态，避免提前复用/释放资源
                                with self._lock:
                                    self.read_timeouts += 1
                                kernel32.CancelIoEx(handle, ctypes.byref(ov))
                                completed = bool(
                                    kernel32.GetOverlappedResult(
                                        handle, ctypes.byref(ov), ctypes.byref(read_bytes), True
                                    )
                                )
                                if not completed:
                                    cancel_err = self._get_last_error()
                                    if self._stop.is_set():
                                        break
                                    if cancel_err == ERROR_OPERATION_ABORTED:
                                        continue
                                    self.connected = False
                                    break
                        else:
                            self.connected = False
                            break
                    if read_bytes.value <= 0:
                        with self._lock:
                            self.read_timeouts += 1
                        continue
                    raw = buf.raw[: read_bytes.value]
                finally:
                    self._release_handle()

                self._handle_frame(raw)
        finally:
            kernel32.CloseHandle(event)

    def _kind(self):
        if self.vid == SONY_VID:
            return Kind.PLAYSTATION
        if self.vid == NINTENDO_VID:
            return Kind.SWITCH
        return Kind.GENERIC

    def _neutral_reading(self, *, frames: int) -> Reading:
        """构造安全中立帧：保持设备在线，但无任何按键 / 轴输入。

        用于在「句柄在线但输入已过期或未解析出任何帧」时替代最后一份有效状态，
        避免旧按键被无限期保留造成持续移动 / 卡键（H2）。connected 保持 True
        是为了不让 daemon 误判断连而整帧丢弃；data_ok=False 让诊断如实反映。
        """
        return Reading(
            connected=True,
            data_ok=False,
            frames=frames,
            last_report_id=f"0x{self.last_report_id:02X}" if self.last_report_id else "",
            name=self.name,
            kind=self._kind(),
            report_mode=self.report_mode,
        )

    def _change_only_input(self) -> bool:
        # Last raw report may be a handshake reply, not the last input mode.
        # A truncated report with this prefix does not establish the mode.
        return self._reading.last_report_id == "0x3F"

    def _change_reader_failed(self, now):
        # ReadFile normally finishes or is cancelled every READ_WAIT_MS, even
        # without any state changes. Measure worker progress, not report age.
        return (self._stop.is_set() or self._handle in (None, 0, INVALID_HANDLE_VALUE)
                or self._thread is None or not self._thread.is_alive()
                or now - (self._read_heartbeat or self._opened_at) > 2.)

    def unsupported_input_stalled(self, now: float) -> bool:
        """持续收到无法解析的报告时判定为失效，交给设备管理器重建 reader。

        只看「连续」未解析帧：中间任何一帧合法输入都会清零计数。这样瞬断、
        握手应答等零星未知帧不会误触发重开，而格式永久切换能在 0.75 秒内恢复。
        """
        with self._lock:
            if (self._corrupt_change_at is not None
                    and now - self._corrupt_change_at >= HID_INPUT_STALE_SECONDS):
                return True
            return bool(
                self._unsupported_since
                and self._unsupported_count >= UNSUPPORTED_STREAK_MIN
                and now - self._unsupported_since >= HID_INPUT_STALE_SECONDS
            )

    def input_stalled(self, now: float) -> bool:
        """重开静默流，以及持续输出未知报告格式的「在线假死」流。"""
        if self.unsupported_input_stalled(now):
            return True
        with self._lock:
            if self.frames_received and self._change_only_input() and self.connected and self._opened_at:
                return self._change_reader_failed(now)
            if not self.connected or not self._opened_at or self._change_only_input():
                return False
            # Streaming readers must make progress even if a driver blocks
            # inside GetOverlappedResult and the timeout counter stops growing.
            # Allow the initial handshake and keep change-only endpoints above exempt.
            if now - self._opened_at < 6.0:
                return False
            if self._read_heartbeat and now - self._read_heartbeat >= 3.0:
                return True
            if self._thread is not None and not self._thread.is_alive():
                return True
            return (now - (self._last_valid_at or self._opened_at) >= 6.0
                    and (self.read_timeouts >= 8 or self.read_attempts >= 8))

    def diag_snapshot(self) -> dict[str, object]:
        """只读诊断快照：线程安全地取出「为什么读不到帧」的计数与结果。"""
        with self._lock:
            attempts = self.read_attempts
            valid, changed, packet = self._last_valid_at, self._last_change_at, self._last_packet_at
            timeouts = self.read_timeouts
            unsupported = dict(self.unsupported_reports)
            handshake = dict(self.handshake_results)
            streak = self._unsupported_count
        return {
            "hid_read_attempts": attempts,
            "last_valid": valid, "last_change": changed, "last_packet": packet,
            "hid_read_timeouts": timeouts,
            "hid_unsupported": ", ".join(
                f"0x{rid:02X}×{count}" for rid, count in sorted(unsupported.items())
            ),
            "hid_unsupported_streak": streak,
            "hid_handshake": ", ".join(
                f"{name}:{'ok' if ok else 'fail'}" for name, ok in sorted(handshake.items())
            ),
        }

    def read(self) -> Reading:
        now = time.monotonic()
        # 先取失效判据，再进入 _lock：unsupported_input_stalled() 自身持锁，
        # 而 _lock 是不可重入的普通 Lock，绝不能嵌套获取。
        unsupported = self.unsupported_input_stalled(now)
        with self._lock:
            if not self.connected:
                return Reading(connected=False)
            if self.frames_received == 0:
                # 句柄在线但一帧都没解析出来，不能再报「断连」：daemon 会因
                # connected=False 整帧丢弃输入并清空状态，形成永久静默。
                return self._neutral_reading(frames=0)
            # 读线程/句柄已经死亡时优先如实报断连，不能被未解析帧掩盖。
            if self._change_only_input() and self._opened_at and self._change_reader_failed(now):
                return Reading(connected=False, data_ok=False)
            # 持续未解析帧：变化式报告设备原本会一直回放旧 Reading，按键卡住；
            # 流式设备则已 data_ok=False。统一返回安全中立帧，让 daemon 释放
            # 全部按键与扳机，再由 input_stalled() 触发 reader 重建。
            if unsupported:
                return self._neutral_reading(frames=self.frames_received)
            # 变化式上报设备（Switch Pro 蓝牙 0x3F 简化报告）：只在按键/摇杆
            # 状态发生变化时才发包。持续按住扳机钓鱼时数分钟没有任何新报告是
            # 正常协议行为，绝不是数据流中断。此前用 5 秒墙钟有效期把「无变化」
            # 误判成「数据过期」返回中立帧，导致左扳机钓鱼约 5 秒被强制松手（问题 C）。
            # 变化式报告检查读线程进度和句柄健康，仅凭没有新输入不能判定掉线。
            # 连续流式设备（0x30 完整报告 / Xbox / DualSense）仍保留 0.75 秒超时，
            # 避免真实的流中断造成卡键。不是取消所有超时机制。
            if self._change_only_input():
                # A change-only endpoint cannot prove a release by silence.
                # Keep digital holds but don't repeat effects on an old vector.
                if time.monotonic() - self._last_valid_at >= HID_INPUT_STALE_SECONDS:
                    return replace(self._reading, stale_motion=True)
                return self._reading
            stale = (
                self._last_valid_at > 0.0
                and time.monotonic() - self._last_valid_at >= HID_INPUT_STALE_SECONDS
            )
            if stale:
                return self._neutral_reading(frames=self.frames_received)
            return self._reading

    def close(self) -> None:
        self._stop.set()
        # 扫描遗漏/重新打开前，只要句柄仍在线且可写，就先尝试一次安全归零。
        # 不能只依赖缓存的“上次非零值”：DualSense USB 走另一条输出路径，
        # NS Pro 收到迟到 NACK 后也会撤销 switch_feedback_ready。
        if self.connected and self._writable:
            try:
                if self.switch_feedback_ready:
                    self.clear_feedback()
                elif self.can_attempt_emergency_stop():
                    self.emergency_stop_switch()
                elif self.ds4_feedback_ready:
                    self.write_ds4_rumble(0., 0.)
                elif self.usb_feedback_ready or self.dualsense_bt_feedback_ready:
                    self.clear_feedback()
            except (OSError, RuntimeError, ValueError):
                # 关闭路径绝不能因清理失败而卡住； writer 的有限重试继续负责恢复。
                pass
        with self._handle_lock:
            self._closing = True
            self.connected = False
            handle = self._handle
            thread = self._thread
        kernel32 = self._k32()
        if handle is not None and kernel32 is not None:
            try:
                kernel32.CancelIoEx(handle, None)
            except OSError:
                pass
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=2.0)
        maintenance = self._keepalive_thread
        if maintenance is not None and maintenance is not threading.current_thread() and maintenance.is_alive():
            maintenance.join(timeout=.5)
        handle_to_close = None
        with self._handle_lock:
            deadline = time.monotonic() + 2.0
            while self._active_ops > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._io_idle.wait(timeout=remaining)
            if self._active_ops == 0 and self._handle is not None:
                handle_to_close = self._handle
                self._handle = None
        if handle_to_close is not None and kernel32 is not None:
            try:
                kernel32.CloseHandle(handle_to_close)
            except OSError:
                pass
