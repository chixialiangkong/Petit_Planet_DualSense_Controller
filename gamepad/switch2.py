"""Switch 2 Pro USB (057E:2069). WinUSB wakes MI_01, HID carries input and HD Rumble 2.

Protocol references: libsdl-org/SDL, SDL_hidapi_switch2.c and
ndeadly/switch2_controller_research (USB descriptors and command format).
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import sys
from uuid import UUID


PRODUCT_ID = 0x2069
_GUID = UUID("6f13725e-ef0e-4fd3-ae5f-b2de989ec825")
_USB_PREFIX = r"\\?\usb#vid_057e&pid_2069&mi_01#"
_MASK = bytes((0x27, 0, 0, 0))
_INIT = (
    (7, 1, b""),
    (12, 2, _MASK),
    (17, 1, b""),
    (10, 8, b"\x01" + b"\xff" * 8 + b"\x35\x00\x46" + bytes(8)),
    (12, 4, _MASK),
    (1, 12, b""),
    (1, 1, b""),  # enable rumble
    (3, 10, b"\x09\x00\x00\x00"),  # Pro report
    (3, 13, b"\x01\x00" + b"\xff" * 6),  # stream
)


def rumble_packet(left: float, right: float, sequence: int) -> bytes:
    """One 5-byte frequency/amplitude frame per grip, 4-bit sequence, 64-byte HID report."""
    packet = bytearray(64)
    packet[0] = 2
    for offset, level in ((1, left), (17, right)):
        # Use both bands for each independent grip. Keep below SDL's 29000 amplitude cap.
        amplitude = round(26000 * max(0., min(1., level / .45))) >> 6
        frame = 0x187 | (amplitude << 10) | (0x112 << 20) | (amplitude << 30)
        packet[offset] = 0x50 | (sequence & 15)
        packet[offset + 1:offset + 6] = frame.to_bytes(5, "little")
    return bytes(packet)


NEUTRAL = rumble_packet(0., 0., 0)


def rumble_levels(packet: bytes) -> tuple[float, float]:
    """Decode the amplitudes actually encoded in a report back to 0..1 levels.

    The device-layer runaway guard must track what was encoded, not the desired
    mixer value (which can be overwritten by a later target before the write).
    """
    scale = 26000 >> 6

    def level(offset: int) -> float:
        frame = int.from_bytes(packet[offset + 1:offset + 6], "little")
        amplitude = (frame >> 10) & 0x3FF
        return min(1., max(0., amplitude / scale))

    return level(1), level(17)


def _parent(cm, path, levels):
    # Interface symbolic links contain the instance ID before the interface GUID.
    instance = path[4:].split("#{", 1)[0].replace("#", "\\")
    node = w.DWORD()
    if cm.CM_Locate_DevNodeW(c.byref(node), instance, 0):
        return None
    for _ in range(levels):
        if cm.CM_Get_Parent(c.byref(node), node.value, 0):
            return None
    return node.value


def _command_path(hid_path):
    cm = c.WinDLL("cfgmgr32")
    guid = c.create_string_buffer(_GUID.bytes_le)
    size = w.ULONG()
    if cm.CM_Get_Device_Interface_List_SizeW(c.byref(size), guid, None, 0) or size.value <= 1:
        return None
    paths = c.create_unicode_buffer(size.value)
    if cm.CM_Get_Device_Interface_ListW(guid, None, paths, size.value, 0):
        return None
    # Match HID -> USB MI_00 -> composite parent to MI_01 -> composite parent.
    parent = _parent(cm, hid_path, 2)
    if parent is None:
        return None
    for path in paths[:].split("\0"):
        if path.lower().startswith(_USB_PREFIX) and _parent(cm, path, 1) == parent:
            return path
    return None


def _initialize(usb, interface, stop):
    timeout = w.ULONG(100)
    for pipe in (0x02, 0x82):
        # PIPE_TRANSFER_TIMEOUT. Never leave the input worker waiting indefinitely.
        if not usb.WinUsb_SetPipePolicy(interface, pipe, 3, c.sizeof(timeout), c.byref(timeout)):
            return False
    reply = c.create_string_buffer(64)
    count = w.ULONG()
    for group, command, data in _INIT:
        if stop.is_set():
            return False
        payload = bytes((group, 0x91, 0, command, 0, len(data), 0, 0)) + data
        if not usb.WinUsb_WritePipe(interface, 2, payload, len(payload), c.byref(count), None):
            return False
        if count.value != len(payload):
            return False
        # Some commands do not return a reply. The first valid HID input confirms streaming.
        usb.WinUsb_ReadPipe(interface, 0x82, reply, len(reply), c.byref(count), None)
    return True


def start_usb(hid_path, kernel32, stop) -> bool:
    if sys.platform != "win32" or stop.is_set():
        return False
    try:
        path = _command_path(hid_path)
        if not path:
            return False
        usb = c.WinDLL("winusb")
        usb.WinUsb_Initialize.argtypes = [w.HANDLE, c.POINTER(w.HANDLE)]
        usb.WinUsb_Free.argtypes = [w.HANDLE]
        usb.WinUsb_SetPipePolicy.argtypes = [w.HANDLE, c.c_ubyte, w.ULONG, w.ULONG, c.c_void_p]
        for transfer in (usb.WinUsb_ReadPipe, usb.WinUsb_WritePipe):
            transfer.argtypes = [w.HANDLE, c.c_ubyte, c.c_void_p, w.ULONG, c.POINTER(w.ULONG), c.c_void_p]
        file = kernel32.CreateFileW(path, 0xC0000000, 3, None, 3, 0x40000000, None)
        if file in (None, 0, c.c_void_p(-1).value):
            return False
        try:
            interface = w.HANDLE()
            if not usb.WinUsb_Initialize(w.HANDLE(file), c.byref(interface)):
                return False
            try:
                return _initialize(usb, interface, stop)
            finally:
                usb.WinUsb_Free(interface)
        finally:
            kernel32.CloseHandle(file)
    except (AttributeError, OSError):
        return False
