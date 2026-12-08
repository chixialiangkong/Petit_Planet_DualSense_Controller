"""原生 HID 协议解析与非阻塞读取：免 Steam / 免 DS4Windows 直连 DualSense、DualShock 4 与 Switch Pro。

全部使用 Windows 标准系统库（hid.dll / setupapi.dll / kernel32.dll），
不依赖第三方驱动，也不读写任何游戏进程。
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes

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
ERROR_IO_PENDING = 997
WAIT_OBJECT_0 = 0x00000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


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


def supports_native_hid(vid: int, pid: int) -> bool:
    """判断该 VID/PID 是否具备原生 HID 报文解析器。"""
    if vid == SONY_VID and (pid in DUALSENSE_PIDS or pid in DUALSHOCK4_PIDS):
        return True
    if vid == NINTENDO_VID and pid in SWITCH_PRO_PIDS:
        return True
    return False


def parse_dualsense_report(data: bytes, *, name: str = "DualSense 无线控制器") -> tuple[Reading, int | None] | None:
    """解析 Sony DualSense USB (0x01) 或蓝牙 (0x31 / 短 0x01) 输入报文。

    返回 (Reading, battery_percent_or_None)。
    """
    if len(data) < 10:
        return None
    report_id = data[0]
    battery: int | None = None

    touch_active = False
    touch_x = 0.0
    touch_y = 0.0
    touch_id = 0
    touch2_active = False

    if report_id == 0x01 and len(data) >= 12:
        # USB 64-byte full report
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
    elif report_id == 0x01:
        # Bluetooth 10-byte basic fallback report (before 0x05 feature read)
        lx = _norm_u8_axis(data[1])
        ly = _norm_u8_axis(data[2], invert_y=True)
        rx = _norm_u8_axis(data[3])
        ry = _norm_u8_axis(data[4], invert_y=True)
        b0, b1, b2 = data[5], data[6], data[7]
        l2 = data[8] / 255.0
        r2 = data[9] / 255.0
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


def parse_hid_report(vid: int, pid: int, data: bytes, *, name: str = "") -> tuple[Reading, int | None] | None:
    """按 VID/PID 分发到对应厂商原生 HID 解析器。"""
    if vid == SONY_VID and pid in DUALSENSE_PIDS:
        return parse_dualsense_report(data, name=name or "DualSense 无线控制器")
    if vid == SONY_VID and pid in DUALSHOCK4_PIDS:
        return parse_dualshock4_report(data, name=name or "DualShock 4 无线控制器")
    if vid == NINTENDO_VID and pid in SWITCH_PRO_PIDS:
        return parse_switch_pro_report(data, name=name or "Switch Pro 控制器")
    return None


class NativeHidReader:
    """Windows 原生 HID 异步读取器，后台持续缓存最新帧，断连自动安全关闭。"""

    def __init__(self, path: str, vid: int, pid: int, name: str) -> None:
        self.path = path
        self.vid = vid
        self.pid = pid
        self.name = name
        self.transport = "hid"
        self.battery: int | None = None
        self.connected = False
        self._lock = threading.Lock()
        self._reading = Reading(connected=False, name=name)
        self._stop = threading.Event()
        self._handle = None
        self._thread: threading.Thread | None = None
        self._pkt_counter = 0

    def start(self) -> bool:
        if sys.platform != "win32" or not self.path:
            return False
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = wintypes.HANDLE
        handle = kernel32.CreateFileW(
            self.path,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            FILE_FLAG_OVERLAPPED,
            None,
        )
        if handle in (None, INVALID_HANDLE_VALUE):
            # 某些蓝牙设备只允许只读打开
            handle = kernel32.CreateFileW(
                self.path,
                GENERIC_READ,
                FILE_SHARE_READ | FILE_SHARE_WRITE,
                None,
                OPEN_EXISTING,
                FILE_FLAG_OVERLAPPED,
                None,
            )
        if handle in (None, INVALID_HANDLE_VALUE):
            return False
        self._handle = handle
        self.connected = True
        self._init_device(handle)
        self._thread = threading.Thread(
            target=self._loop, name=f"hid-{self.vid:04x}-{self.pid:04x}", daemon=True
        )
        self._thread.start()
        return True

    def _init_device(self, handle) -> None:
        """按设备协议做轻量级标准初始化（无副作用）。"""
        try:
            hid = ctypes.WinDLL("hid", use_last_error=True)
            if self.vid == SONY_VID and self.pid in DUALSENSE_PIDS:
                # 读一次 Feature Report 0x05 可触发蓝牙 DualSense 切到完整 0x31 报文
                buf = ctypes.create_string_buffer(41)
                buf[0] = b"\x05"
                hid.HidD_GetFeature(wintypes.HANDLE(handle), buf, len(buf))
            elif self.vid == NINTENDO_VID and self.pid in SWITCH_PRO_PIDS:
                # USB Switch Pro 握手并切到标准 0x30 报文，蓝牙忽略写失败即可
                self._write_raw(handle, bytes([0x80, 0x02]))
                time.sleep(0.02)
                self._write_raw(handle, bytes([0x80, 0x04]))
                time.sleep(0.02)
                pkt = bytearray(64)
                pkt[0] = 0x01
                pkt[1] = self._next_pkt()
                pkt[10] = 0x03
                pkt[11] = 0x30
                self._write_raw(handle, bytes(pkt))
        except OSError:
            pass

    def _next_pkt(self) -> int:
        val = self._pkt_counter & 0x0F
        self._pkt_counter += 1
        return val

    def _write_raw(self, handle, payload: bytes) -> bool:
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            event = kernel32.CreateEventW(None, True, False, None)
            if not event:
                return False
            try:
                ov = OVERLAPPED(hEvent=event)
                written = wintypes.DWORD(0)
                ok = kernel32.WriteFile(
                    wintypes.HANDLE(handle), payload, len(payload),
                    ctypes.byref(written), ctypes.byref(ov),
                )
                if not ok and ctypes.get_last_error() == ERROR_IO_PENDING:
                    if kernel32.WaitForSingleObject(event, 80) == WAIT_OBJECT_0:
                        kernel32.GetOverlappedResult(
                            wintypes.HANDLE(handle), ctypes.byref(ov), ctypes.byref(written), False
                        )
                        return True
                    kernel32.CancelIoEx(wintypes.HANDLE(handle), ctypes.byref(ov))
                    return False
                return bool(ok)
            finally:
                kernel32.CloseHandle(event)
        except OSError:
            return False

    def rumble(self, strength: float = 0.45, duration: float = 0.22) -> bool:
        """向 DualSense USB 发送一次轻柔震动脉冲。"""
        if not self.connected or self._handle is None:
            return False
        if self.vid == SONY_VID and self.pid in DUALSENSE_PIDS:
            level = max(0, min(255, int(strength * 180)))
            pkt = bytearray(48)
            pkt[0] = 0x02
            pkt[1] = 0x03  # enable compatible rumble motors
            pkt[3] = level
            pkt[4] = level
            ok = self._write_raw(self._handle, bytes(pkt))
            if ok:
                def _stop_motor() -> None:
                    time.sleep(max(0.05, min(0.8, duration)))
                    if self._handle is not None:
                        off = bytearray(48)
                        off[0] = 0x02
                        off[1] = 0x03
                        self._write_raw(self._handle, bytes(off))

                threading.Thread(target=_stop_motor, daemon=True).start()
            return ok
        return False

    def _loop(self) -> None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        event = kernel32.CreateEventW(None, True, False, None)
        if not event:
            self.connected = False
            return
        buf = ctypes.create_string_buffer(128)
        try:
            while not self._stop.is_set() and self._handle is not None:
                kernel32.ResetEvent(event)
                ov = OVERLAPPED(hEvent=event)
                read_bytes = wintypes.DWORD(0)
                ok = kernel32.ReadFile(
                    wintypes.HANDLE(self._handle), buf, len(buf),
                    ctypes.byref(read_bytes), ctypes.byref(ov),
                )
                if not ok:
                    err = ctypes.get_last_error()
                    if err == ERROR_IO_PENDING:
                        wait = kernel32.WaitForSingleObject(event, 120)
                        if wait != WAIT_OBJECT_0:
                            kernel32.CancelIoEx(wintypes.HANDLE(self._handle), ctypes.byref(ov))
                            continue
                        if not kernel32.GetOverlappedResult(
                            wintypes.HANDLE(self._handle), ctypes.byref(ov), ctypes.byref(read_bytes), False
                        ):
                            self.connected = False
                            break
                    else:
                        self.connected = False
                        break
                if read_bytes.value <= 0:
                    continue
                raw = buf.raw[: read_bytes.value]
                parsed = parse_hid_report(self.vid, self.pid, raw, name=self.name)
                if parsed is not None:
                    reading, battery = parsed
                    if raw[0] in (0x31, 0x11):
                        self.transport = "hid-bt"
                    elif raw[0] in (0x01, 0x30):
                        self.transport = "hid-usb"
                    with self._lock:
                        self._reading = reading
                        if battery is not None:
                            self.battery = battery
        finally:
            kernel32.CloseHandle(event)

    def read(self) -> Reading:
        with self._lock:
            if not self.connected:
                return Reading(connected=False)
            return self._reading

    def close(self) -> None:
        self._stop.set()
        handle = self._handle
        self._handle = None
        self.connected = False
        if handle is not None and sys.platform == "win32":
            try:
                ctypes.WinDLL("kernel32").CloseHandle(wintypes.HANDLE(handle))
            except OSError:
                pass
