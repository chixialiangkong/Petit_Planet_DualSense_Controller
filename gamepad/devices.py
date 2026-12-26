"""多协议原生手柄发现与读取。

三条原生 Windows 通道协同，插上即自动识别（免 Steam / 免 DS4Windows）：
1. XInput（xinput1_4.dll）：Xbox 全系与 XInput 模式国产手柄，支持电量与震动；
2. 原生 HID（hid.dll + setupapi.dll + HidP_GetCaps）：按 UsagePage=0x01 / Usage=0x04|0x05
   精准定位手柄集合，直连 DualSense、DualShock 4、Switch Pro（USB 与蓝牙均支持）；
3. WinMM（winmm.dll joyGetPosEx）：兼容传统 DirectInput 手柄。
"""
from __future__ import annotations

from collections import deque
import ctypes
import re
import sys
import threading
import time
from ctypes import wintypes

from .betop_kunpeng20 import (
    BETOP_KUNPENG20_PIDS,
    BETOP_RECEIVER_VID,
    BETOP_VID,
    infer_kunpeng20_connection,
    is_betop_kunpeng20,
)
from .bounded_io import (
    BoundedIO,
    ResilientXInputReader,
    global_stuck_exhausted,
    global_stuck_thread_count,
    bounded_slot_stop,
    stop_in_progress,
)
from .feedback_device import DEFAULT_XINPUT_START
from .hid_native import NativeHidReader, supports_native_hid
from .model import Button, Device, Kind, Reading
from .winmm_axes import (
    JOYCAPS_HASZ, JOYCAPS_HASR, JOYCAPS_HASU, JOYCAPS_HASV, JOYCAPS_HASPOV, WinMMAxes,
)
from .profiles import MICROSOFT_VID, NINTENDO_VID, SONY_VID, classify_detail, rumble_model_vendor

MAX_CONTROLLERS = 4
HIDP_STATUS_SUCCESS = 0x00110000


class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", wintypes.WORD),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", XINPUT_GAMEPAD)]


class XINPUT_VIBRATION(ctypes.Structure):
    _fields_ = [
        ("wLeftMotorSpeed", wintypes.WORD),
        ("wRightMotorSpeed", wintypes.WORD),
    ]


class XINPUT_BATTERY_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BatteryType", ctypes.c_ubyte),
        ("BatteryLevel", ctypes.c_ubyte),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class JOYINFOEX(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("dwXpos", wintypes.DWORD),
        ("dwYpos", wintypes.DWORD),
        ("dwZpos", wintypes.DWORD),
        ("dwRpos", wintypes.DWORD),
        ("dwUpos", wintypes.DWORD),
        ("dwVpos", wintypes.DWORD),
        ("dwButtons", wintypes.DWORD),
        ("dwButtonNumber", wintypes.DWORD),
        ("dwPOV", wintypes.DWORD),
        ("dwReserved1", wintypes.DWORD),
        ("dwReserved2", wintypes.DWORD),
    ]


class JOYCAPSW(ctypes.Structure):
    """WinMM joyGetDevCapsW 的能力结构（只列到 WinMM 实际保证的字段）。"""

    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("szPname", wintypes.WCHAR * 32),
        ("wXmin", wintypes.UINT),
        ("wXmax", wintypes.UINT),
        ("wYmin", wintypes.UINT),
        ("wYmax", wintypes.UINT),
        ("wZmin", wintypes.UINT),
        ("wZmax", wintypes.UINT),
        ("wNumButtons", wintypes.UINT),
        ("wPeriodMin", wintypes.UINT),
        ("wPeriodMax", wintypes.UINT),
        ("wRmin", wintypes.UINT),
        ("wRmax", wintypes.UINT),
        ("wUmin", wintypes.UINT),
        ("wUmax", wintypes.UINT),
        ("wVmin", wintypes.UINT),
        ("wVmax", wintypes.UINT),
        ("wCaps", wintypes.UINT),
        ("wMaxAxes", wintypes.UINT),
        ("wNumAxes", wintypes.UINT),
        ("wMaxButtons", wintypes.UINT),
        ("szRegKey", wintypes.WCHAR * 32),
        ("szOEMVxD", wintypes.WCHAR * 260),
    ]


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [
        ("Usage", wintypes.USHORT),
        ("UsagePage", wintypes.USHORT),
        ("InputReportByteLength", wintypes.USHORT),
        ("OutputReportByteLength", wintypes.USHORT),
        ("FeatureReportByteLength", wintypes.USHORT),
        ("Reserved", wintypes.USHORT * 17),
        ("NumberLinkCollectionNodes", wintypes.USHORT),
        ("NumberInputButtonCaps", wintypes.USHORT),
        ("NumberInputValueCaps", wintypes.USHORT),
        ("NumberInputDataIndices", wintypes.USHORT),
        ("NumberOutputButtonCaps", wintypes.USHORT),
        ("NumberOutputValueCaps", wintypes.USHORT),
        ("NumberOutputDataIndices", wintypes.USHORT),
        ("NumberFeatureButtonCaps", wintypes.USHORT),
        ("NumberFeatureValueCaps", wintypes.USHORT),
        ("NumberFeatureDataIndices", wintypes.USHORT),
    ]


BUTTON_BITS = (
    (0x0001, Button.DPAD_UP),
    (0x0002, Button.DPAD_DOWN),
    (0x0004, Button.DPAD_LEFT),
    (0x0008, Button.DPAD_RIGHT),
    (0x0010, Button.START),
    (0x0020, Button.BACK),
    (0x0040, Button.L3),
    (0x0080, Button.R3),
    (0x0100, Button.L1),
    (0x0200, Button.R1),
    (0x1000, Button.SOUTH),
    (0x2000, Button.EAST),
    (0x4000, Button.WEST),
    (0x8000, Button.NORTH),
)


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("InterfaceClassGuid", GUID),
        ("Flags", wintypes.DWORD),
        ("Reserved", ctypes.c_void_p),
    ]


class HIDD_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Size", wintypes.ULONG),
        ("VendorID", wintypes.USHORT),
        ("ProductID", wintypes.USHORT),
        ("VersionNumber", wintypes.USHORT),
    ]


class SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("ClassGuid", GUID),
        ("DevInst", wintypes.DWORD),
        ("Reserved", ctypes.c_void_p),
    ]


DIGCF_PRESENT = 0x02
DIGCF_DEVICEINTERFACE = 0x10
SPDRP_DEVICEDESC = 0x00000000
SPDRP_FRIENDLYNAME = 0x0000000C
FILE_SHARE_READ = 0x01
FILE_SHARE_WRITE = 0x02
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
JOY_RETURNALL = 0x000000FF

PAD_KEYWORDS = (
    "xbox", "dualsense", "dualshock", "playstation", "switch", "joy-con",
    "pro controller", "gamepad", "controller", "手柄", "8bitdo", "betop",
    "beitong", "北通", "gamesir", "盖世小鸡", "flydigi", "飞智", "direwolf",
    "vader", "apex", "bigbigwon", "墨将", "gulikit", "谷粒", "machenike",
    "雷神", "mobapad", "魔派", "hori", "powera", "easysmx", "iine", "pxn",
    "wireless controller",
)

KNOWN_PAD_VIDS = frozenset({SONY_VID, NINTENDO_VID, MICROSOFT_VID})


def _load_xinput():
    if sys.platform != "win32":
        return None
    for name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            dll = ctypes.WinDLL(name)
        except OSError:
            continue
        dll.XInputGetState.argtypes = [wintypes.DWORD, ctypes.POINTER(XINPUT_STATE)]
        dll.XInputGetState.restype = wintypes.DWORD
        if hasattr(dll, "XInputSetState"):
            dll.XInputSetState.argtypes = [wintypes.DWORD, ctypes.POINTER(XINPUT_VIBRATION)]
            dll.XInputSetState.restype = wintypes.DWORD
        if hasattr(dll, "XInputGetBatteryInformation"):
            dll.XInputGetBatteryInformation.argtypes = [
                wintypes.DWORD, ctypes.c_ubyte, ctypes.POINTER(XINPUT_BATTERY_INFORMATION)
            ]
            dll.XInputGetBatteryInformation.restype = wintypes.DWORD
        return dll
    return None


def _load_winmm():
    if sys.platform != "win32":
        return None
    try:
        dll = ctypes.WinDLL("winmm")
        dll.joyGetNumDevs.argtypes = []
        dll.joyGetNumDevs.restype = wintypes.UINT
        dll.joyGetPosEx.argtypes = [wintypes.UINT, ctypes.POINTER(JOYINFOEX)]
        dll.joyGetPosEx.restype = wintypes.DWORD
        dll.joyGetDevCapsW.argtypes = [ctypes.c_size_t, ctypes.POINTER(JOYCAPSW), wintypes.UINT]
        dll.joyGetDevCapsW.restype = wintypes.DWORD
        return dll
    except OSError:
        return None


XINPUT = _load_xinput()
WINMM = _load_winmm()


def _hid_guid() -> GUID | None:
    if sys.platform != "win32":
        return None
    try:
        hid = ctypes.WinDLL("hid")
        guid = GUID()
        hid.HidD_GetHidGuid(ctypes.byref(guid))
        return guid
    except OSError:
        return None


def _read_hid_meta(path: str) -> dict | None:
    """以只读元数据模式 (dwDesiredAccess=0) 查询 HID VID/PID、产品名与 UsagePage/Usage。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    hid = ctypes.WinDLL("hid", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    hid.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
    hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]

    handle = kernel32.CreateFileW(
        path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE,
        None, OPEN_EXISTING, 0, None,
    )
    if handle in (None, INVALID_HANDLE_VALUE, ctypes.c_void_p(-1).value):
        return None
    try:
        attrs = HIDD_ATTRIBUTES(Size=ctypes.sizeof(HIDD_ATTRIBUTES))
        if not hid.HidD_GetAttributes(wintypes.HANDLE(handle), ctypes.byref(attrs)):
            return None

        pbuf = ctypes.create_unicode_buffer(256)
        product = ""
        if hid.HidD_GetProductString(wintypes.HANDLE(handle), pbuf, ctypes.sizeof(pbuf)):
            product = pbuf.value.strip("\x00 ").strip()

        mbuf = ctypes.create_unicode_buffer(256)
        manufacturer = ""
        if hid.HidD_GetManufacturerString(wintypes.HANDLE(handle), mbuf, ctypes.sizeof(mbuf)):
            manufacturer = mbuf.value.strip("\x00 ").strip()

        sbuf = ctypes.create_unicode_buffer(256)
        serial = ""
        if hasattr(hid, "HidD_GetSerialNumberString"):
            hid.HidD_GetSerialNumberString.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
            hid.HidD_GetSerialNumberString.restype = wintypes.BOOL
            if hid.HidD_GetSerialNumberString(wintypes.HANDLE(handle), sbuf, ctypes.sizeof(sbuf)):
                serial = sbuf.value.strip("\x00 ").strip()

        usage_page = 0
        usage = 0
        input_len = output_len = 0
        pp = ctypes.c_void_p()
        if hid.HidD_GetPreparsedData(wintypes.HANDLE(handle), ctypes.byref(pp)):
            try:
                caps = HIDP_CAPS()
                if hid.HidP_GetCaps(pp, ctypes.byref(caps)) == HIDP_STATUS_SUCCESS:
                    usage_page = int(caps.UsagePage)
                    usage = int(caps.Usage)
                    input_len = int(caps.InputReportByteLength)
                    output_len = int(caps.OutputReportByteLength)
            finally:
                hid.HidD_FreePreparsedData(pp)

        full_name = product
        if manufacturer and product and manufacturer.lower() not in product.lower():
            if any(k in manufacturer.lower() for k in ("flydigi", "gamesir", "betop", "beitong", "8bitdo", "gulikit", "bigbig", "machenike", "mobapad")):
                full_name = f"{manufacturer} {product}"

        return {
            "vid": int(attrs.VendorID),
            "pid": int(attrs.ProductID),
            "product": full_name or manufacturer,
            "manufacturer": manufacturer,
            "serial": serial,
            "usage_page": usage_page,
            "usage": usage,
            "input_len": input_len,
            "output_len": output_len,
            "path": path,
        }
    finally:
        kernel32.CloseHandle(wintypes.HANDLE(handle))


_HID_META_CACHE: dict[str, dict | None] = {}
_HID_META_LOCK = threading.Lock()

_GENERIC_HID_PRODUCT_PATTERNS = (
    "hid-compliant",
    "符合 hid",
    "hid 兼容",
    "xinput compatible",
    "compatible xinput",
)
_GENERIC_HID_PRODUCT_EXACT = frozenset({
    "xinput",
    "xinput controller",
    "xinput gamepad",
    "xinput device",
    "xinput hid device",
    "controller",
    "gamepad",
    "game controller",
    "usb gamepad",
    "hid game controller",
})


def _is_generic_hid_product(product: str) -> bool:
    """仅当 HID ProductString 缺失或仅为通用占位描述时返回 True；保留含具体品牌/型号的名称。"""
    text = (product or "").strip().lower()
    if not text:
        return True
    if any(pat in text for pat in _GENERIC_HID_PRODUCT_PATTERNS):
        return True
    return " ".join(text.split()) in _GENERIC_HID_PRODUCT_EXACT


def clear_hid_meta_cache() -> None:
    """清空已连接 HID 路径的元数据缓存（供界面手动「重新扫描」或单测强制刷新）。"""
    with _HID_META_LOCK:
        _HID_META_CACHE.clear()


def list_hid_pads() -> list[dict]:
    """枚举当前在线的 HID 游戏控制器设备（优先筛选 UsagePage=0x01, Usage=0x04/0x05）。

    对仍在线的同一设备路径复用缓存元数据，避免后台每 1.2s 重新打开蓝牙 HID 句柄并调用
    HidD_GetProductString / HidD_GetSerialNumberString 抢占无线信道造成蓝牙抖动或掉线。
    """
    guid = _hid_guid()
    if guid is None:
        return []
    try:
        setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    except OSError:
        return []
    setupapi.SetupDiGetClassDevsW.restype = wintypes.HANDLE
    handle = setupapi.SetupDiGetClassDevsW(
        ctypes.byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    )
    if handle in (None, INVALID_HANDLE_VALUE, ctypes.c_void_p(-1).value):
        return []

    found: list[dict] = []
    seen_paths: set[str] = set()
    cb_detail = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
    try:
        index = 0
        while index < 512:
            data = SP_DEVICE_INTERFACE_DATA()
            data.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
            if not setupapi.SetupDiEnumDeviceInterfaces(
                wintypes.HANDLE(handle), None, ctypes.byref(guid), index, ctypes.byref(data)
            ):
                break
            index += 1
            required = wintypes.DWORD(0)
            setupapi.SetupDiGetDeviceInterfaceDetailW(
                wintypes.HANDLE(handle), ctypes.byref(data), None, 0,
                ctypes.byref(required), None,
            )
            if required.value < 8:
                continue
            buffer = ctypes.create_string_buffer(required.value)
            ctypes.memmove(buffer, ctypes.byref(wintypes.DWORD(cb_detail)), 4)
            devinfo = SP_DEVINFO_DATA(cbSize=ctypes.sizeof(SP_DEVINFO_DATA))
            if not setupapi.SetupDiGetDeviceInterfaceDetailW(
                wintypes.HANDLE(handle), ctypes.byref(data), buffer, required.value,
                ctypes.byref(required), ctypes.byref(devinfo),
            ):
                continue
            # DevicePath 从缓冲区偏移 4 字节处开始（UTF-16LE NUL 结尾完整路径）
            path = ctypes.wstring_at(ctypes.addressof(buffer) + 4)
            path_key = path.lower() if path else ""
            if not path_key or path_key in seen_paths:
                continue
            seen_paths.add(path_key)

            with _HID_META_LOCK:
                has_cached = path_key in _HID_META_CACHE
                cached_meta = _HID_META_CACHE.get(path_key)
            if has_cached:
                if cached_meta is not None:
                    found.append(dict(cached_meta))
                continue

            meta = _read_hid_meta(path)
            if meta is None:
                # 首次读取句柄暂时忙碌时不缓存负结果，下次重扫允许重试
                continue
            is_gamepad_usage = meta["usage_page"] == 0x01 and meta["usage"] in (0x04, 0x05)
            if not is_gamepad_usage:
                # 忽略耳机音量键、鼠标/键盘子集合、厂商配置通道，缓存为 None 避免每轮重复打开句柄
                with _HID_META_LOCK:
                    _HID_META_CACHE[path_key] = None
                continue
            # 若 HID ProductString 缺失或仅为通用占位描述，尝试补查注册表 FriendlyName；
            # 不覆盖已包含具体型号/接收器字样的产品名（如 "BTP-KP20D XINPUT DONGLE"）。
            if _is_generic_hid_product(meta["product"]):
                for prop in (SPDRP_FRIENDLYNAME, SPDRP_DEVICEDESC):
                    pbuf = ctypes.create_unicode_buffer(256)
                    if setupapi.SetupDiGetDeviceRegistryPropertyW(
                        wintypes.HANDLE(handle), ctypes.byref(devinfo), prop,
                        None, pbuf, ctypes.sizeof(pbuf), None,
                    ):
                        val = pbuf.value.strip()
                        val_l = val.lower()
                        if val and not any(tok in val_l for tok in ("hid-compliant", "符合 hid", "hid 兼容")):
                            meta["product"] = val
                            break
            # 提取 Windows SetupAPI DeviceInstanceId（用于稳定区分复合/蓝牙/USB接口，绝不导出明文路径）
            try:
                setupapi.SetupDiGetDeviceInstanceIdW.argtypes = [
                    wintypes.HANDLE, ctypes.POINTER(SP_DEVINFO_DATA),
                    wintypes.LPWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                ]
                setupapi.SetupDiGetDeviceInstanceIdW.restype = wintypes.BOOL
                ibuf = ctypes.create_unicode_buffer(512)
                if setupapi.SetupDiGetDeviceInstanceIdW(
                    wintypes.HANDLE(handle), ctypes.byref(devinfo), ibuf, len(ibuf), None
                ):
                    meta["instance_id"] = ibuf.value.strip()
            except (AttributeError, OSError):
                meta.setdefault("instance_id", "")
            with _HID_META_LOCK:
                _HID_META_CACHE[path_key] = dict(meta)
            found.append(meta)
        with _HID_META_LOCK:
            for stale_key in [k for k in _HID_META_CACHE if k not in seen_paths]:
                _HID_META_CACHE.pop(stale_key, None)
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(wintypes.HANDLE(handle))
    return found


def _percentiles_brief(samples) -> dict:
    vals = sorted(float(x) for x in samples if x is not None and x >= 0.0)
    if not vals:
        return {"count": 0, "p50": None, "p95": None, "p99": None, "max": None}
    n = len(vals)
    return {
        "count": n,
        "p50": round(vals[n // 2], 3),
        "p95": round(vals[min(n - 1, int(n * 0.95))], 3),
        "p99": round(vals[min(n - 1, int(n * 0.99))], 3),
        "max": round(vals[-1], 3),
    }


def resolve_device_connection(
    *,
    vid: int = 0,
    pid: int = 0,
    product_name: str = "",
    hid_path: str = "",
    transport: str = "",
    instance_id: str = "",
    ambiguous: bool = False,
) -> tuple[str, str]:
    """统一三模连接方式与可信度判定（主界面 / 设备列表 / 震动 / 诊断 / 自动重连共用）。

    证据优先级：
    1. 明确系统蓝牙路径/枚举（bthle / bth / {00001124 / hid-bt）始终优先于候选 PID 表；
    2. 已知型号精确规则（如北通鲲鹏 20 的 2.4G / USB / 厂商 HID）；
    3. 明确路径/产品名线索；
    4. 无法可靠确认时返回 ("unconfirmed", "low")，绝不虚构连接方式。
    """
    path_l = f"{hid_path or ''} {instance_id or ''}".lower()
    trans_l = str(transport or "").lower()
    name_l = str(product_name or "").lower()

    # 1) 明确蓝牙系统路径（最高优先级，即使共享有线候选 PID 也不误报 USB）
    if "bthle" in path_l or "00001812" in path_l or trans_l == "hid-ble":
        return ("bluetooth_ble", "high")
    if ("bth" in path_l or "00001124" in path_l or "bthenum" in path_l
            or "bluetooth" in path_l or trans_l == "hid-bt"):
        return ("bluetooth_classic", "high")

    if ambiguous:
        return ("unconfirmed", "low")

    # 2) 北通鲲鹏 20 专项规则
    if is_betop_kunpeng20(vid, pid, product_name):
        return infer_kunpeng20_connection(
            vid, pid, hid_path, product_name, transport, instance_id=instance_id
        )

    # 3) 通用 2.4G / 接收器线索
    if any(tok in name_l for tok in ("2.4g", "dongle", "receiver", "接收器")):
        return ("2.4g_receiver", "medium")
    if "bluetooth" in name_l or "无线蓝牙" in name_l:
        return ("bluetooth", "medium")

    # 4) 明确 USB 路径或原生 USB HID
    if trans_l == "hid-usb" or ("hid#vid_" in path_l and "bth" not in path_l) or "usb\\" in path_l:
        return ("usb_wired", "high" if (vid and pid) else "medium")

    if trans_l == "winmm" and (vid and pid):
        return ("usb_wired", "medium")

    return ("unconfirmed", "low")


def compute_physical_device_id(
    *,
    vid: int = 0,
    pid: int = 0,
    serial: str = "",
    container_id: str = "",
    instance_id: str = "",
    path: str = "",
    name: str = "",
) -> str:
    """稳定物理设备标识（与 XInput 槽位号解耦，支持跨三模/槽位迁移关联配置）。"""
    import hashlib
    s = str(serial or "").strip().lower()
    if s:
        digest = hashlib.sha1(f"ser:{vid:04x}:{s}".encode("utf-8")).hexdigest()[:12]
        return f"phys:ser:{digest}"
    c = str(container_id or "").strip().lower()
    if c:
        digest = hashlib.sha1(f"ctr:{c}".encode("utf-8")).hexdigest()[:12]
        return f"phys:ctr:{digest}"
    if is_betop_kunpeng20(vid, pid, name):
        return "phys:model:betop_kunpeng_20"
    if vid and pid:
        return f"phys:usb:{vid:04x}:{pid:04x}"
    inst = str(instance_id or path or "").strip().lower()
    if inst:
        digest = hashlib.sha1(inst.encode("utf-8")).hexdigest()[:12]
        return f"phys:inst:{digest}"
    return ""


def detect_idle_receivers(pads: list[dict], active_devices: list[Device]) -> list[dict]:
    """检测已插入电脑但对应手柄未开机/未就绪的 2.4G 无线接收器（不因其他品牌手柄在线而漏报）。"""
    active_kp20 = any(
        d.connected and is_betop_kunpeng20(int(d.vid or 0), int(d.pid or 0), str(d.name or ""))
        for d in active_devices
    )
    idle: list[dict] = []
    if active_kp20:
        return idle
    for pad in pads:
        vid = int(pad.get("vid", 0) or 0)
        pid = int(pad.get("pid", 0) or 0)
        if (vid == BETOP_RECEIVER_VID and pid == 0x5191) or (vid == BETOP_VID and pid in (0x5191, 0x5159, 0x5172)):
            idle.append({
                "vid": f"0x{vid:04X}",
                "pid": f"0x{pid:04X}",
                "name": BETOP_KUNPENG20_PIDS.get(pid, "北通鲲鹏 20 接收器"),
                "connection_mode": "2.4g_receiver" if pid != 0x5172 else "vendor_hid",
            })
    return idle


class _RumbleSlotState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.generation: int = 0
        self.in_flight: bool = False
        self.stop_pending: bool = False
        self.last_sent: tuple[int, int] | None = None
        self.last_sent_at: float = 0.0
        self.stop_blocked: bool = False


class IsolatedRumbleWriter:
    """输入优先、停震免锁抢占的 XInput 震动隔离写入器。

    - 每槽位独立状态，绝不在持有任何锁期间调用可能阻塞的 XInputSetState；
    - 相同转速直接去重，30ms 内 <2% 微幅波动合并节流；
    - 停震指令 (0, 0) 立即递增槽位代次并免锁直发，即使前一次非零震动正在阻塞也不会被锁死；
    - 旧代次迟到返回的非零写入绝不会覆盖新代次的停震状态；
    - 槽位处于 driver_stalled 时拦截非零震动（仅放行停震归零）。
    """

    COALESCE_DELTA = 1310       # ~2% of 65535
    COALESCE_WINDOW_SEC = 0.030

    def __init__(self, backend: "XInputBackend") -> None:
        self._backend = backend
        self._slots = [_RumbleSlotState() for _ in range(MAX_CONTROLLERS)]
        self.set_state_ms: deque[float] = deque(maxlen=300)
        self.rumble_times: deque[float] = deque(maxlen=256)
        self.last_rc: int | None = None
        self.writes: int = 0
        self.coalesced: int = 0
        self.blocked_stalled: int = 0
        self.preempted_stops: int = 0
        self.stale_late_drops: int = 0
        self.errors: int = 0

    def _slot(self, index: int) -> _RumbleSlotState:
        return self._slots[max(0, min(MAX_CONTROLLERS - 1, int(index)))]

    def reset_slot(self, index: int) -> None:
        st = self._slot(index)
        with st.lock:
            st.generation += 1
            st.last_sent = None
            st.last_sent_at = 0.0
            st.stop_pending = False

    def is_slot_active(self, index: int) -> bool:
        """Return True if a non-zero write is in flight or last sent motors are non-zero."""
        st = self._slot(index)
        with st.lock:
            if st.in_flight:
                return True
            return bool(st.last_sent and (st.last_sent[0] or st.last_sent[1]))

    def write(self, index: int, l_speed: int, r_speed: int, *, force: bool = False) -> tuple[bool, int | None]:
        backend = self._backend
        if backend is None or not getattr(backend, "available", False):
            return False, None
        idx = int(index)
        st = self._slot(idx)
        is_stop = (l_speed == 0 and r_speed == 0)
        if not is_stop and idx in backend.stalled_slots:
            self.blocked_stalled += 1
            return False, None
        now = time.monotonic()
        target = (int(l_speed), int(r_speed))

        with st.lock:
            if is_stop:
                st.generation += 1
                st.stop_pending = True
                if st.in_flight:
                    self.preempted_stops += 1
                my_gen = st.generation
            else:
                if st.stop_pending and not force:
                    # 停震刚抢占：忽略过时的非零目标，等待停震完成或新周期
                    self.stale_late_drops += 1
                    return False, None
                prev = st.last_sent
                if not force and prev is not None:
                    if target == prev:
                        self.coalesced += 1
                        return True, 0
                    both_active = (bool(target[0]) == bool(prev[0]) and bool(target[1]) == bool(prev[1]))
                    if (both_active
                            and max(abs(target[0] - prev[0]), abs(target[1] - prev[1])) < self.COALESCE_DELTA
                            and (now - st.last_sent_at) < self.COALESCE_WINDOW_SEC):
                        self.coalesced += 1
                        return True, 0
                st.generation += 1
                my_gen = st.generation
                st.in_flight = True

        # 锁外执行底层 XInputSetState：即使非零写入阻塞，停震也能立即进入驱动而不被锁死！
        vib = XINPUT_VIBRATION(wLeftMotorSpeed=target[0], wRightMotorSpeed=target[1])
        started = time.perf_counter()
        backend.motor_windows[idx] = (started, None)
        try:
            rc = int(backend.dll.XInputSetState(idx, ctypes.byref(vib)))
        except OSError:
            rc = 1167
        finally:
            finished = time.perf_counter()
            backend.motor_windows[idx] = (started, finished)

        elapsed_ms = (finished - started) * 1000.0
        self.set_state_ms.append(elapsed_ms)
        self.last_rc = rc
        ok = (rc == 0)

        rezero_after_late = False
        with st.lock:
            if not is_stop:
                st.in_flight = False
            if my_gen != st.generation:
                # 在本调用阻塞期间已被更新代次（通常是停震）抢占：绝不覆盖最新状态
                self.stale_late_drops += 1
                if not is_stop and ok and (st.stop_pending or st.last_sent == (0, 0)):
                    # 迟到的非零写入刚返回成功，补发一次单次归零兜底，防止驱动乱序让马达继续转
                    rezero_after_late = True
            else:
                if is_stop:
                    st.stop_pending = False
                    st.stop_blocked = not ok
                if ok:
                    self.writes += 1
                    self.rumble_times.append(finished)
                    st.last_sent = target
                    st.last_sent_at = now
                else:
                    self.errors += 1
                    st.last_sent = None

        if rezero_after_late and backend is not None and getattr(backend, "available", False):
            try:
                zero = XINPUT_VIBRATION(0, 0)
                backend.dll.XInputSetState(idx, ctypes.byref(zero))
            except OSError:
                pass
            return ok, rc

        if (finished - started) >= 0.008:
            time.sleep(0.002)
        return ok, rc

    def rumble_hz(self) -> float:
        cutoff = time.perf_counter() - 1.0
        return float(sum(1 for t in self.rumble_times if t >= cutoff))


class XInputBackend:
    """读取 XInput 槽位状态，支持流式无阻塞快照、stale_grace、无阻塞 warming、代次隔离恢复与免锁停震。"""

    BATTERY_CACHE_SECONDS = 5.0

    def __init__(self) -> None:
        self.dll = XINPUT
        self.available = self.dll is not None
        self._packets: dict[int, int] = {}
        self._activity: dict[int, int] = {}
        self._battery_cache: dict[int, tuple[float, int | None]] = {}
        self._rumbling: set[int] = set()
        self._rumble_inflight: dict[int, int] = {}
        self._rumble_gen: dict[int, int] = {}
        self._last_set_code: dict[int, int] = {}
        self._rumble_lock = threading.Lock()
        self.motor_windows: dict[int, tuple[float, float | None]] = {}
        self._polls = [BoundedIO(f"pad-xinput-{i}") for i in range(MAX_CONTROLLERS)]
        self._streamers: dict[int, ResilientXInputReader] = {}
        self._streaming_enabled = False
        self._stream_lock = threading.Lock()
        self.rumble_writer = IsolatedRumbleWriter(self)
        self.stalled_slots: set[int] = set()
        self.warming_slots: set[int] = set()
        self.stale_slots: set[int] = set()
        self._last_failed_seq: dict[int, tuple[int, int]] = {}
        self._get_state_ms: deque[float] = deque(maxlen=300)
        self._battery_ms: deque[float] = deque(maxlen=64)
        self._last_get_state_rc: int | None = None
        self._last_battery_rc: int | None = None
        self._last_valid_at: dict[int, float] = {}
        self._last_change_at: dict[int, float] = {}

    def _raw_get_state(self, index: int) -> tuple[int, XINPUT_STATE]:
        state = XINPUT_STATE()
        rc = int(self.dll.XInputGetState(index, ctypes.byref(state)))
        return rc, state

    def start_streaming(self, slots: tuple[int, ...] = (0,)) -> None:
        """启动指定槽位的持续非阻塞轮询器（仅在 Daemon.run 运行期启用）。"""
        with self._stream_lock:
            self._streaming_enabled = True
            for slot in slots:
                if 0 <= slot < MAX_CONTROLLERS:
                    self._ensure_streamer_locked(slot)

    def ensure_streaming_slot(self, index: int) -> None:
        if not self._streaming_enabled or not 0 <= index < MAX_CONTROLLERS:
            return
        with self._stream_lock:
            if self._streaming_enabled:
                self._ensure_streamer_locked(index)

    def _ensure_streamer_locked(self, index: int) -> ResilientXInputReader:
        reader = self._streamers.get(index)
        if reader is None:
            reader = ResilientXInputReader(index, self._raw_get_state)
            self._streamers[index] = reader
        if not reader.active:
            reader.start()
        return reader

    def stop_streaming(self) -> None:
        with self._stream_lock:
            self._streaming_enabled = False
            streamers = list(self._streamers.values())
            self._streamers.clear()
        self.warming_slots.clear()
        self.stale_slots.clear()
        self._last_failed_seq.clear()
        for reader in streamers:
            reader.stop()

    def close(self) -> None:
        self.stop_streaming()
        for poll in self._polls:
            poll.close()
        # 打破 XInputBackend <-> IsolatedRumbleWriter 的循环引用，确保重建服务时立即释放内核句柄。
        writer = getattr(self, "rumble_writer", None)
        if writer is not None:
            writer._backend = None

    def recover_slot(self, index: int, *, force: bool = False, reason: str = "driver_stall") -> bool:
        """隔离指定槽位的卡死读取会话并按退避策略重建新代次。"""
        if not 0 <= index < MAX_CONTROLLERS:
            return False
        self.rumble_writer.reset_slot(index)
        recovered = False
        with self._stream_lock:
            streamer = self._streamers.get(index)
        if streamer is not None and streamer.active:
            if streamer.recover(force=force, reason=reason):
                recovered = True
        poll = self._polls[index]
        if poll.try_recover(force=force, reason=reason):
            recovered = True
        return recovered

    def last_disconnect_seq(self, index: int) -> tuple[int, int] | None:
        """Return (generation, seq) of the latest distinct failed XInput poll for this slot."""
        return self._last_failed_seq.get(int(index))

    def recovery_exhausted(self) -> bool:
        if global_stuck_exhausted():
            return True
        with self._stream_lock:
            streamers = list(self._streamers.values())
        if any(s.active and s.recovery_exhausted for s in streamers):
            return True
        return any(p.recovery_exhausted for p in self._polls)

    def generation(self, index: int = 0) -> int:
        if not 0 <= index < MAX_CONTROLLERS:
            return 0
        with self._stream_lock:
            streamer = self._streamers.get(index)
        if streamer is not None and streamer.active:
            return streamer.generation
        return self._polls[index].generation

    def diag_snapshot(self, slot: int | None = None) -> dict:
        active_workers = 0
        abandoned = 0
        max_block = 0.0
        total_rec = 0
        stale_drops = 0
        gen = 0
        exhausted = False
        with self._stream_lock:
            streamers = dict(self._streamers)
        for idx in range(MAX_CONTROLLERS):
            p = self._polls[idx]
            active_workers += p.active_worker_count()
            abandoned += len(p._abandoned)
            max_block = max(max_block, p.max_block_seconds())
            total_rec += p.total_recoveries
            exhausted = exhausted or p.recovery_exhausted
            s = streamers.get(idx)
            if s is not None and s.active:
                sd = s.diag_snapshot()
                active_workers += sd["active_workers"]
                abandoned += sd["abandoned_stuck"]
                max_block = max(max_block, sd["block_seconds"])
                total_rec += sd["total_recoveries"]
                stale_drops += sd["stale_drops"]
                exhausted = exhausted or sd["recovery_exhausted"]
                if slot is None or slot == idx:
                    gen = max(gen, sd["generation"])
            elif slot is None or slot == idx:
                gen = max(gen, p.generation)
        return {
            "streaming": self._streaming_enabled,
            "generation": gen,
            "active_workers": active_workers,
            "abandoned_stuck": abandoned,
            "global_stuck_threads": global_stuck_thread_count(),
            "max_block_sec": round(max_block, 3),
            "total_recoveries": total_rec,
            "recovery_exhausted": exhausted or global_stuck_exhausted(),
            "stale_drops": stale_drops,
            "stalled_slots": sorted(self.stalled_slots),
            "warming_slots": sorted(self.warming_slots),
            "stale_slots": sorted(self.stale_slots),
            "get_state_ms": _percentiles_brief(self._get_state_ms),
            "last_get_state_rc": self._last_get_state_rc,
            "set_state_ms": _percentiles_brief(self.rumble_writer.set_state_ms),
            "last_set_state_rc": self.rumble_writer.last_rc,
            "rumble_hz": self.rumble_writer.rumble_hz(),
            "rumble_coalesced": self.rumble_writer.coalesced,
            "rumble_blocked_stalled": self.rumble_writer.blocked_stalled,
            "rumble_preempted_stops": self.rumble_writer.preempted_stops,
            "rumble_dropped": self.rumble_writer.stale_late_drops,
            "rumble_timeouts": self.rumble_writer.errors,
            "battery_ms": _percentiles_brief(self._battery_ms),
            "last_battery_rc": self._last_battery_rc,
        }

    def last_set_code(self, index: int) -> int | None:
        return self._last_set_code.get(int(index))

    def _record_valid_state(self, index: int, state: XINPUT_STATE) -> XINPUT_STATE:
        now = time.monotonic()
        self._last_valid_at[index] = now
        packet = int(state.dwPacketNumber)
        previous = self._packets.get(index)
        if previous is not None and packet != previous:
            self._activity[index] = self._activity.get(index, 0) + 1
            self._last_change_at[index] = now
        elif previous is None:
            self._last_change_at[index] = now
        self._packets[index] = packet
        return state

    def replace_slot_owner(self, index: int) -> None:
        """Retire cached data and timers without sending the old pad's stop to its successor."""
        with self._rumble_lock:
            self._rumble_gen[index] = self._rumble_gen.get(index, 0) + 1
            self._rumbling.discard(index)
            self._last_set_code.pop(index, None)
            self._record_disconnected_slot(index)
            self._last_change_at.pop(index, None)
            self._last_valid_at.pop(index, None)
            self._last_failed_seq.pop(index, None)

    def _record_disconnected_slot(self, index: int) -> None:
        self._packets.pop(index, None)
        self._activity.pop(index, None)
        self._battery_cache.pop(index, None)
        self.rumble_writer.reset_slot(index)

    def state(self, index: int) -> XINPUT_STATE | None:
        if not self.available:
            return None
        if not 0 <= index < len(self._polls):
            return None

        # 运行时优先走零等待流式快照：严格执行 stale_grace，warming 绝不回退同步等待！
        with self._stream_lock:
            streamer = self._streamers.get(index) if self._streaming_enabled else None
        if streamer is not None and streamer.active:
            snap, status = streamer.read_nonblocking()
            if status == "ok" and snap is not None and snap.state is not None:
                self.stalled_slots.discard(index)
                self.warming_slots.discard(index)
                self.stale_slots.discard(index)
                self._last_failed_seq.pop(index, None)
                self._get_state_ms.append(snap.duration_ms)
                self._last_get_state_rc = snap.rc
                return self._record_valid_state(index, snap.state)
            if status == "warming":
                # 非阻塞预热：绝不回退到 BoundedIO.read_fresh 产生 ~300ms 阻塞和并发重复调用！
                self.warming_slots.add(index)
                self.stalled_slots.discard(index)
                self.stale_slots.discard(index)
                return None
            if status == "stale":
                # 超过 stale_grace (35ms) 但未达 stall_timeout (200ms)：立即停止复用旧摇杆/按键快照
                self.stale_slots.add(index)
                self.warming_slots.discard(index)
                return None
            if status == "disconnected":
                self.stalled_slots.discard(index)
                self.warming_slots.discard(index)
                self.stale_slots.discard(index)
                if snap is not None:
                    self._last_failed_seq[index] = (snap.generation, snap.seq)
                    self._get_state_ms.append(snap.duration_ms)
                    self._last_get_state_rc = snap.rc
                self._record_disconnected_slot(index)
                return None
            if status == "stalled":
                self.stalled_slots.add(index)
                self.warming_slots.discard(index)
                self.stale_slots.discard(index)
                self._last_get_state_rc = -1
                return None

        # 进程级阻塞线程已达上限时，绝不绕过上限回退到同步 BoundedIO.read_fresh 再造新卡死线程！
        if global_stuck_exhausted():
            self.stalled_slots.add(index)
            self.warming_slots.discard(index)
            self.stale_slots.discard(index)
            self._last_get_state_rc = -1
            return None

        started = time.perf_counter()

        def read_slot():
            state = XINPUT_STATE()
            return self.dll.XInputGetState(index, ctypes.byref(state)), state

        try:
            result, state = self._polls[index].read_fresh(read_slot)
        except TimeoutError:
            self.stalled_slots.add(index)
            self._last_get_state_rc = -1
            return None
        self._get_state_ms.append((time.perf_counter() - started) * 1000.0)
        self._last_get_state_rc = int(result)
        self.stalled_slots.discard(index)
        self.warming_slots.discard(index)
        self.stale_slots.discard(index)
        if result != 0:
            self._record_disconnected_slot(index)
            return None
        if self._streaming_enabled:
            self.ensure_streaming_slot(index)
        return self._record_valid_state(index, state)

    def activity(self, index: int) -> int:
        """该槽位自启动以来出现过的状态变化次数（0 = 从未动过，疑似虚拟设备）。"""
        return int(self._activity.get(index, 0))

    def invalidate_battery(self, index: int) -> None:
        self._battery_cache.pop(index, None)

    def battery(self, index: int) -> int | None:
        if not self.available or not hasattr(self.dll, "XInputGetBatteryInformation"):
            return None
        now = time.monotonic()
        cached = self._battery_cache.setdefault(index, (float("-inf"), None))
        if now - cached[0] < self.BATTERY_CACHE_SECONDS:
            return cached[1]
        info = XINPUT_BATTERY_INFORMATION()
        level: int | None = None
        started = time.perf_counter()
        rc = int(self.dll.XInputGetBatteryInformation(index, 0, ctypes.byref(info)))
        self._battery_ms.append((time.perf_counter() - started) * 1000.0)
        self._last_battery_rc = rc
        if rc == 0:
            if info.BatteryType == 1:
                level = 100
            elif info.BatteryType in (2, 3):
                level = {0: 10, 1: 35, 2: 70, 3: 100}.get(info.BatteryLevel)
        if self._battery_cache.get(index) is not cached:
            return None
        self._battery_cache[index] = (now, level)
        return level

    def set_motors(self, index: int, left: float, right: float) -> bool:
        """通过 IsolatedRumbleWriter 锁外写入马达，停震绝不等待被阻塞的非零写入。"""
        if not self.available or not hasattr(self.dll, "XInputSetState"):
            return False
        l_speed = max(0, min(65535, int(round(max(0.0, min(1.0, float(left))) * 65535))))
        r_speed = max(0, min(65535, int(round(max(0.0, min(1.0, float(right))) * 65535))))
        nonzero = bool(l_speed or r_speed)
        if nonzero and stop_in_progress(index):
            return False
        with self._rumble_lock:
            self._rumble_gen[index] = self._rumble_gen.get(index, 0) + 1
            my_gen = self._rumble_gen[index]
            if nonzero:
                # 登记在途非零写入，防止首次震动尚未返回期间调用普通 stop_rumble 时提前跳过归零！
                self._rumble_inflight[index] = self._rumble_inflight.get(index, 0) + 1
        # 锁外执行 IsolatedRumbleWriter.write：非零阻塞时 stop_rumble 仍可立即抢占执行！
        try:
            ok, rc = self.rumble_writer.write(index, l_speed, r_speed, force=(not nonzero))
        finally:
            if nonzero:
                with self._rumble_lock:
                    rem = self._rumble_inflight.get(index, 0) - 1
                    if rem <= 0:
                        self._rumble_inflight.pop(index, None)
                    else:
                        self._rumble_inflight[index] = rem
        with self._rumble_lock:
            if rc is not None:
                self._last_set_code[int(index)] = rc
            if ok and self._rumble_gen.get(index) == my_gen:
                if nonzero:
                    self._rumbling.add(index)
                else:
                    self._rumbling.discard(index)
        return ok

    def stop_rumble(self, index: int, *, force: bool = False, retries: int = 3,
                    expected_gen: int | None = None) -> bool:
        if not self.available or not hasattr(self.dll, "XInputSetState"):
            return False
        with self._rumble_lock:
            if expected_gen is not None and self._rumble_gen.get(index, 0) != expected_gen:
                return False  # A new owner has already issued a motor command.
            has_inflight = (
                self._rumble_inflight.get(index, 0) > 0
                or self.rumble_writer.is_slot_active(index)
            )
            if not force and index not in self._rumbling and not has_inflight:
                return True
            self._rumble_gen[index] = self._rumble_gen.get(index, 0) + 1
            my_gen = self._rumble_gen[index]
        # 锁外立即执行停震（绝不等待正在阻塞的非零 set_motors 释放锁！）
        ok = False
        attempts = max(1, int(retries))
        for attempt in range(attempts):
            sent, rc = self.rumble_writer.write(index, 0, 0, force=True)
            with self._rumble_lock:
                if rc is not None:
                    self._last_set_code[int(index)] = rc
            if sent:
                ok = True
                break
            if attempt + 1 < attempts:
                time.sleep(0.005)
        with self._rumble_lock:
            if ok and self._rumble_gen.get(index) == my_gen:
                self._rumbling.discard(index)
        return ok

    def stop_rumble_bounded(self, index: int, *, timeout: float = 0.25, retries: int = 1,
                            expected_gen: int | None = None) -> bool:
        """Bound cleanup waits, including when the driver never completes a zero write."""
        if not self.available or not hasattr(self.dll, "XInputSetState"):
            return False
        with self._rumble_lock:
            generation = self._rumble_gen.get(index, 0)
            if expected_gen is not None and generation != expected_gen:
                return False
            active = (index in self._rumbling or self._rumble_inflight.get(index, 0) > 0
                      or self.rumble_writer.is_slot_active(index))
        if not active and not stop_in_progress(index):
            return True
        return bounded_slot_stop(
            index, self, generation,
            lambda: self.stop_rumble(index, force=True, retries=retries, expected_gen=generation),
            timeout,
        )

    def active_motor_slots(self) -> set[int]:
        with self._rumble_lock:
            return set(self._rumbling).union(self._rumble_inflight)

    def rumble(self, index: int, strength: float = 0.45, duration: float = 0.22) -> bool:
        if not self.available or not hasattr(self.dll, "XInputSetState"):
            return False
        s = max(0.0, min(1.0, float(strength)))
        if int(s * 65535) == 0:
            return self.stop_rumble(index, force=True)
        # 绝不在持有 _rumble_lock 时调用阻塞 XInputSetState：统一走锁外 IsolatedRumbleWriter。
        if not self.set_motors(index, s, s * 0.7):
            return False
        with self._rumble_lock:
            gen = self._rumble_gen.get(index, 0)

        def _stop() -> None:
            time.sleep(max(0.05, min(0.8, duration)))
            self.stop_rumble(index, force=True, expected_gen=gen)

        threading.Thread(target=_stop, daemon=True).start()
        return True

    def read(self, index: int, *, device: Device | None = None) -> Reading:
        state = self.state(index)
        if state is None:
            return Reading(connected=False)
        pad = state.Gamepad
        pressed = frozenset(button for bit, button in BUTTON_BITS if pad.wButtons & bit)
        return Reading(
            connected=True,
            name=device.name if device else "XInput 手柄",
            kind=device.kind if device else Kind.XBOX,
            pressed=pressed,
            left_x=max(-1.0, min(1.0, pad.sThumbLX / 32767.0)),
            left_y=max(-1.0, min(1.0, pad.sThumbLY / 32767.0)),
            right_x=max(-1.0, min(1.0, pad.sThumbRX / 32767.0)),
            right_y=max(-1.0, min(1.0, pad.sThumbRY / 32767.0)),
            packet_number=int(state.dwPacketNumber),
            left_trigger=pad.bLeftTrigger / 255.0,
            right_trigger=pad.bRightTrigger / 255.0,
            activity=self.activity(index),
        )


class WinMMBackend:
    """DirectInput / 传统 USB 手柄回退通道（Windows 标准 winmm.dll）。"""

    _WINMM_BUTTONS = (
        (0x0001, Button.SOUTH),
        (0x0002, Button.EAST),
        (0x0004, Button.WEST),
        (0x0008, Button.NORTH),
        (0x0010, Button.L1),
        (0x0020, Button.R1),
        (0x0040, Button.BACK),
        (0x0080, Button.START),
        (0x0100, Button.L3),
        (0x0200, Button.R3),
    )

    def __init__(self) -> None:
        self.axes = WinMMAxes()
        self._poll = BoundedIO("pad-winmm")
        self._scan = BoundedIO("pad-winmm-scan")
        self.stalled_slots = set()
        self.dll = WINMM
        self.available = self.dll is not None

    def close(self) -> None:
        self._poll.close()
        self._scan.close()

    def device_count(self) -> int:
        """WinMM 自己报告的设备数；不受 XInput 的四槽上限约束。"""
        if not self.available or not hasattr(self.dll, "joyGetNumDevs"):
            return MAX_CONTROLLERS
        try:
            return max(0, int(self.dll.joyGetNumDevs()))
        except (OSError, ValueError, TypeError):
            return MAX_CONTROLLERS

    def caps(self, index: int) -> JOYCAPSW | None:
        if not self.available or not hasattr(self.dll, "joyGetDevCapsW"):
            return None
        if index >= self.device_count():
            return None
        info = JOYCAPSW()
        try:
            if self.dll.joyGetDevCapsW(index, ctypes.byref(info), ctypes.sizeof(info)) != 0:
                return None
        except (OSError, ValueError, TypeError):
            return None
        return info

    def probe(self, index: int) -> JOYINFOEX | None:
        if not self.available:
            return None
        if index >= self.device_count():
            return None
        info = JOYINFOEX(dwSize=ctypes.sizeof(JOYINFOEX), dwFlags=JOY_RETURNALL)
        if self.dll.joyGetPosEx(index, ctypes.byref(info)) != 0:
            return None
        return info

    def _sample(self, index):
        info = self.probe(index)
        return info, self.caps(index) if info is not None else None

    def read(self, index: int, *, device: Device | None = None) -> Reading:
        try:
            info, caps = self._poll.read_fresh(lambda: self._sample(index))
            self.stalled_slots.discard(index)
        except TimeoutError:
            self.stalled_slots.add(index)
            info = None
        except OSError:
            self.stalled_slots.discard(index)
            info = None
        if info is None:
            self.axes.missed(index, device)
            return Reading(connected=False)
        pressed = {btn for bit, btn in self._WINMM_BUTTONS if info.dwButtons & bit}
        pov = info.dwPOV
        if caps is None or not caps.wCaps & JOYCAPS_HASPOV:
            pov = 0xFFFF
        if pov != 0xFFFF and pov <= 36000:
            sector = int(((pov + 2250) % 36000) // 4500)
            if sector in (7, 0, 1):
                pressed.add(Button.DPAD_UP)
            if sector in (1, 2, 3):
                pressed.add(Button.DPAD_RIGHT)
            if sector in (3, 4, 5):
                pressed.add(Button.DPAD_DOWN)
            if sector in (5, 6, 7):
                pressed.add(Button.DPAD_LEFT)
        left, right, lt, diag = self.axes.read(index, device, caps, info)
        return Reading(
            connected=True,
            name=device.name if device else "DirectInput 手柄",
            kind=device.kind if device else Kind.XBOX,
            pressed=frozenset(pressed),
            left_x=left[0], left_y=left[1],
            right_x=right[0], right_y=right[1],
            left_trigger=lt, winmm_axes=diag,
        )


def _rank(pad: dict) -> int:
    """Sony / Nintendo 设备优先配对，其次国产 / 第三方。"""
    return 0 if int(pad.get("vid", 0) or 0) in (SONY_VID, NINTENDO_VID) else 1


def pair_slots(
    slots: list[int], pads: list[dict], *, activity: dict[int, int] | None = None
) -> dict[int, dict]:
    """把 HID 设备信息配到 XInput 槽位上，返回 {槽位: 设备信息}。

    有活动数据时只允许无歧义匹配。旧的无活动数据调用只用于展示，
    实际扫描使用 _session_pairs 保留已验证的槽位关联。
    """
    if activity is not None:
        mapped = _session_pairs(slots, pads, {})
        return {slot: mapped.get(slot, {}) for slot in slots}
    pairs = {s: pads[s] for s in slots if s < len(pads) and pads[s].get("vid")}
    rest = sorted((p for i, p in enumerate(pads) if i not in pairs), key=_rank)
    for slot in slots:
        if slot not in pairs:
            pairs[slot] = rest.pop(0) if rest else {}
    return pairs


def _hid_physical_key(pad: dict) -> str | None:
    """提取能唯一标识同一物理 HID 设备的键；无可靠标识时返回 None，避免误去重。"""
    vid = int(pad.get("vid", 0) or 0)
    pid = int(pad.get("pid", 0) or 0)
    serial = str(pad.get("serial", "") or "").strip().lower()
    if serial:
        return f"serial:{vid:04X}:{pid:04X}:{serial}"
    instance_id = str(pad.get("instance_id", "") or "").strip().lower()
    if instance_id:
        return f"inst:{instance_id}"
    path = str(pad.get("path", "") or "").strip().lower()
    if path:
        return f"path:{path}"
    return None


def _copy_hid_diag(dev: Device, reader) -> None:
    """把读取器的只读诊断计数同步到设备，供 UI 定位「已连接但零帧」。"""
    snapshot = getattr(reader, "diag_snapshot", None)
    if not callable(snapshot):
        return
    for key, value in snapshot().items():
        setattr(dev, key, value)


def _device_identity(source: object) -> tuple[str, object] | None:
    """可验证的设备身份，按可靠程度排序：

    serial / instance_id / path 才是「同一物理设备」的证据；VID/PID 只是型号
    身份——两台同型号手柄 VID/PID 完全相同，绝不能据此判为同一个实体而去重，
    否则第二台手柄会被静默删除（鲲鹏 20 双持场景）。仅在没有任何稳定标识时
    才退回到 vidpid / product 作为弱身份。
    """
    if source is None:
        return None
    # Device 实例：优先稳定序列标识。
    if hasattr(source, "vid") and hasattr(source, "pid"):
        serial = str(getattr(source, "serial", "") or "").strip().lower()
        if serial:
            return ("serial", serial)
        instance = str(getattr(source, "instance_id", "") or "").strip().lower()
        if instance:
            return ("instance", instance)
        path = str(getattr(source, "path", "") or "")
        if path:
            return ("hidpath", path.lower())
        vid = int(getattr(source, "vid", 0) or 0)
        pid = int(getattr(source, "pid", 0) or 0)
        if vid and pid:
            return ("vidpid", (vid, pid))
    if isinstance(source, dict):
        serial = str(source.get("serial", "") or "").strip().lower()
        if serial:
            return ("serial", serial)
        instance = str(source.get("instance_id", "") or "").strip().lower()
        if instance:
            return ("instance", instance)
        path = str(source.get("path", "") or "")
        if path:
            return ("hidpath", path.lower())
        vid = int(source.get("vid", 0) or 0)
        pid = int(source.get("pid", 0) or 0)
        if vid and pid:
            return ("vidpid", (vid, pid))
        product = str(source.get("product", "") or "")
        if product:
            return ("product", product)
    if isinstance(source, JOYCAPSW):
        name = str(source.szPname or "")
        if name:
            return ("product", name)
    return None


def _battery_or_none(backend, index):
    try:
        return backend.battery(index) if hasattr(backend, "battery") else None
    except OSError:
        return None


def _interface_index(pad):
    match = re.search(r"(?:^|[&#])ig_([0-9a-f]{2})(?:[&#]|$)",
                      str(pad.get("path") or ""), re.IGNORECASE)
    return int(match.group(1), 16) if match else None


def _complete_slot_permutation(slots, pads, previous):
    """Recognize a coherent change of every affected interface, not a lone IG hint."""
    if len(slots) < 2 or len(slots) != len(pads) or set(slots) != set(previous):
        return None
    tagged = {_interface_index(p): p for p in pads}
    if set(tagged) != set(slots):
        return None
    old_ids = [(d.vid, d.serial.strip().casefold()) for d in previous.values()]
    current = {slot: (int(p.get("vid") or 0), str(p.get("serial") or "").strip().casefold())
               for slot, p in tagged.items()}
    if (any(not serial for _, serial in old_ids) or len(set(old_ids)) != len(slots)
            or set(old_ids) != set(current.values())):
        return None
    moves = [i for i in slots if current[i] != (previous[i].vid, previous[i].serial.strip().casefold())]
    if not moves or any(_interface_index({"path": previous[i].path}) != i for i in moves):
        return None
    # Fresh serials form a full permutation. Do not pin them to their old slots.
    # IG is a hint only, so downgrade the transport until a subsequent scan.
    return {i: dict(p, _ambiguous_transport=True) if i in moves else p for i, p in tagged.items()}


def _session_pairs(slots, pads, previous):
    """Keep established slot bindings. HID list positions are not XInput identities."""
    migrated = _complete_slot_permutation(slots, pads, previous)
    if migrated is not None:
        return migrated
    pairs = {}
    remaining = list(pads)
    for slot in slots:
        old = previous.get(slot)
        if not old:
            continue
        matches = [p for p in remaining if (
            p["serial"].casefold() == old.serial.casefold() if old.serial and p.get("serial")
            else old.path and str(p.get("path")).casefold() == old.path.casefold())]
        if len(matches) == 1:
            item = matches[0]
            remaining.remove(item)
            old_product = getattr(old, "product_name", "") or old.name
            pairs[slot] = dict(item, product=item.get("product") or old_product,
                               path=item.get("path") or old.path, serial=item.get("serial") or old.serial,
                               vid=item.get("vid") or old.vid, pid=item.get("pid") or old.pid)

    free = [slot for slot in slots if slot not in pairs]
    # 仅在当前候选唯一时使用 IG 提示，不能把接口编号持久化为物理身份。
    for slot in list(free):
        ig_matches = [p for p in remaining if _interface_index(p) == slot]
        if len(ig_matches) == 1:
            item = ig_matches[0]
            remaining.remove(item)
            pairs[slot] = item
            free.remove(slot)
    # Preserve previous metadata during a missing/partial HID enumeration.
    # Do this after matching known paths so a missing pad cannot steal one.
    for slot in free:
        old = previous.get(slot)
        if old and not remaining:
            pairs[slot] = dict(vid=old.vid, pid=old.pid, path=old.path,
                               serial=old.serial, product=getattr(old, "product_name", "") or old.name,
                               instance_id=old.instance_id, container_id=old.container_id,
                               _ambiguous_transport=old.connection_mode == "unconfirmed")
    # A device previously associated with a missing slot may be a transient
    # read failure. Do not attach it to another, already occupied slot.
    if len(free) == len(remaining) == 1:
        slot = free[0]
        if slot in previous and any(d.path and d.path == remaining[0].get("path")
                                    for i, d in previous.items() if i not in slots):
            return pairs
        item = remaining[0]
        old = previous.get(slot)
        if old and not item.get("path") and not item.get("serial") and (
                not item.get("product") or classify_detail(item.get("vid", 0), item.get("pid", 0),
                                                           item["product"])[1] == old.name):
            item = dict(item, product=getattr(old, "product_name", "") or old.name, path=old.path, serial=old.serial,
                        vid=old.vid, pid=old.pid)
        pairs[slot] = item
    elif len(free) == 1 and len(remaining) > 1:
        # 三模共存保护（如 USB 数据线 + 2.4G 接收器同时插在电脑上，但仅 1 个 XInput 槽位活跃）：
        # 1) 过滤明显处于待机/回退态的接收器或厂商 HID（如 0x20DD:0x5191 或 0x5172）；
        # 2) 若剩余接口均属于同一型号家族（如北通鲲鹏 20 的有线 + 2.4G 接口），保留型号身份而不退化为通用 Xbox。
        slot = free[0]
        non_fallback = [
            p for p in remaining
            if not (int(p.get("vid", 0) or 0) == BETOP_RECEIVER_VID and int(p.get("pid", 0) or 0) == 0x5191)
            and not (int(p.get("vid", 0) or 0) == BETOP_VID and int(p.get("pid", 0) or 0) == 0x5172)
        ]
        pool = non_fallback or remaining
        ig_matches = [p for p in pool if _interface_index(p) == slot]
        if len(ig_matches) == 1:
            pairs[slot] = ig_matches[0]
        elif len(pool) == 1:
            pairs[slot] = pool[0]
        else:
            # 检查是否全部属于同一物理型号（例如同为北通鲲鹏 20 的 USB + 2.4G 接口）
            all_kp20 = all(
                is_betop_kunpeng20(int(p.get("vid", 0) or 0), int(p.get("pid", 0) or 0), str(p.get("product", "") or ""))
                for p in pool
            )
            if all_kp20:
                # 优先有线或带 ig_ 标识接口，同时标记连接方式待确认，绝不虚构且不退化为通用 Xbox
                def _kp20_rank(p: dict) -> tuple[int, int]:
                    pl = str(p.get("path", "") or "").lower()
                    pid_i = int(p.get("pid", 0) or 0)
                    return (0 if "ig_" in pl else 1, 0 if pid_i in (0x5190, 0x5158) else 1)

                chosen = dict(sorted(pool, key=_kp20_rank)[0])
                chosen["_ambiguous_transport"] = True
                pairs[slot] = chosen
    return pairs


def _dedup_xinput_hid_candidates(pads: list[dict]) -> list[dict]:
    """合并同一复合 USB/2.4G 接收器暴露的多 HID 子接口（如 mi_00 + col01/col02），避免重复识别或切换。"""
    deduped: list[dict] = []
    seen_groups: dict[str, int] = {}
    for pad in pads:
        vid = int(pad.get("vid", 0) or 0)
        pid = int(pad.get("pid", 0) or 0)
        if supports_native_hid(vid, pid):
            continue
        path = str(pad.get("path", "") or "").lower()
        serial = str(pad.get("serial", "") or "").strip().lower()
        group_key = ""
        if serial and vid and pid:
            group_key = f"s:{vid:04x}:{pid:04x}:{serial}"
        elif path and ("&col" in path or "&mi_" in path or "&ig_" in path):
            base = re.sub(r"&col\d+", "", path)
            base = re.sub(r"&ig_[0-9a-f]{2}", "", base)
            base = re.sub(r"&mi_[0-9a-f]{2}", "", base)
            if base != path:
                group_key = f"p:{vid:04x}:{pid:04x}:{base}"
        if group_key and group_key in seen_groups:
            idx = seen_groups[group_key]
            existing = deduped[idx]
            if (not existing.get("product") and pad.get("product")) or ("ig_" in path and "ig_" not in str(existing.get("path", "")).lower()):
                deduped[idx] = pad
            continue
        if group_key:
            seen_groups[group_key] = len(deduped)
        deduped.append(pad)
    return deduped


def discover(
    backend: XInputBackend | None = None,
    *,
    hid_pads: list[dict] | None = None,
    include_native_hid: bool = True,
    retry_slots=(),
    previous_slots=None,
    query_battery: bool = True,
) -> list[Device]:
    """列出所有在线手柄（XInput + 原生 HID DualSense / DS4 / Switch Pro）。"""
    backend = backend or XInputBackend()
    slots = []
    for index in range(MAX_CONTROLLERS):
        try:
            if backend.state(index) is not None or (index in retry_slots and backend.state(index) is not None):
                slots.append(index)
        except OSError:
            continue
    pads = list_hid_pads() if hid_pads is None else list(hid_pads)
    devices: list[Device] = []

    if slots:
        # 原生 HID 设备单独枚举，不能被虚拟 XInput 占位吞掉；同一接收器多 HID 子接口先去重。
        xinput_candidates = _dedup_xinput_hid_candidates(pads)
        pairs = _session_pairs(slots, xinput_candidates, previous_slots or {})
        for index in slots:
            info = pairs.get(index, {})
            vid = int(info.get("vid", 0) or 0)
            pid = int(info.get("pid", 0) or 0)
            product = str(info.get("product", "") or "")
            path = str(info.get("path", "") or "")
            serial = str(info.get("serial", "") or "")
            instance_id = str(info.get("instance_id", "") or "")
            container_id = str(info.get("container_id", "") or "")
            ambiguous = bool(info.get("_ambiguous_transport", False))
            kind, name, vendor, domestic = classify_detail(vid, pid, product)
            conn_mode, conn_conf = resolve_device_connection(
                vid=vid, pid=pid, product_name=product or name,
                hid_path=path, transport="xinput", instance_id=instance_id,
                ambiguous=ambiguous,
            )
            phys_id = compute_physical_device_id(
                vid=vid, pid=pid, serial=serial, container_id=container_id,
                instance_id=instance_id, path=path, name=name,
            )
            battery = _battery_or_none(backend, index) if query_battery else None
            activity = getattr(backend, "activity", None)
            act_val = activity(index) if callable(activity) else 0
            gen_fn = getattr(backend, "generation", None)
            gen_val = gen_fn(index) if callable(gen_fn) else 0
            devices.append(
                Device(
                    index=index,
                    kind=kind,
                    name=name,
                    vendor=vendor,
                    domestic=domestic,
                    vid=vid,
                    pid=pid,
                    transport="xinput",
                    path=path,
                    serial=serial,
                    battery=battery,
                    native_hid=False,
                    activity=int(act_val) if isinstance(act_val, (int, float)) else 0,
                    connection_mode=conn_mode,
                    connection_confidence=conn_conf,
                    physical_device_id=phys_id,
                    instance_id=instance_id,
                    container_id=container_id,
                    session_generation=int(gen_val) if isinstance(gen_val, (int, float)) else 0,
                    input_backend="xinput",
                    output_backend="xinput_rumble",
                    product_name=product,
                )
            )

    if include_native_hid:
        native_idx = 0
        seen_physical_keys: set[str] = set()
        for pad in pads:
            vid = int(pad.get("vid", 0) or 0)
            pid = int(pad.get("pid", 0) or 0)
            path = str(pad.get("path", "") or "")
            serial = str(pad.get("serial", "") or "")
            instance_id = str(pad.get("instance_id", "") or "")
            container_id = str(pad.get("container_id", "") or "")
            if not supports_native_hid(vid, pid):
                continue
            phys_key = _hid_physical_key(pad)
            if phys_key is not None:
                if phys_key in seen_physical_keys:
                    continue
                seen_physical_keys.add(phys_key)
            kind, name, vendor, domestic = classify_detail(vid, pid, str(pad.get("product", "") or ""))
            conn_mode, conn_conf = resolve_device_connection(
                vid=vid, pid=pid, product_name=str(pad.get("product", "") or name),
                hid_path=path, transport="hid", instance_id=instance_id,
            )
            phys_id = compute_physical_device_id(
                vid=vid, pid=pid, serial=serial, container_id=container_id,
                instance_id=instance_id, path=path, name=name,
            )
            devices.append(
                Device(
                    index=native_idx,
                    kind=kind,
                    name=name,
                    vendor=vendor,
                    domestic=domestic,
                    vid=vid,
                    pid=pid,
                    transport="hid",
                    path=path,
                    serial=serial,
                    native_hid=True,
                    input_len=int(pad.get("input_len", 0) or 0),
                    output_len=int(pad.get("output_len", 0) or 0),
                    hid_usage="0x{:02X}/0x{:02X}".format(
                        int(pad.get("usage_page", 0) or 0),
                        int(pad.get("usage", 0) or 0),
                    ),
                    connection_mode=conn_mode,
                    connection_confidence=conn_conf,
                    physical_device_id=phys_id,
                    instance_id=instance_id,
                    container_id=container_id,
                    input_backend="native_hid",
                    output_backend="native_hid",
                )
            )
            native_idx += 1

    return devices


def _xinput_motor_scale(level: float, start: float = DEFAULT_XINPUT_START, boost: bool = False) -> float:
    """将 Mixer [0..0.45] 输出映射到 ERM 偏心马达 [0..1.0]，带启转补偿与底噪死区。"""
    val = max(0.0, float(level))
    if val < 0.015:
        return 0.0
    norm = min(1.0, val / 0.45)
    if boost:
        # 提升弱脉冲，强脉冲平滑回到原上限，零输出及噪声门不变。
        norm = norm ** .70
    floor = max(0., min(.40, start))
    return min(1.0, floor + (1 - floor) * norm)


class XInputFeedbackAdapter:
    """把 XInput 手柄（Xbox / 盖世小鸡 / 飞智 / 北通等）适配为 FeedbackService 输出端。"""

    feedback_kind = "xinput"
    supports_hd_audio = False
    supports_triggers = False

    def __init__(
        self,
        xinput: XInputBackend,
        index: int,
        name: str = "",
        *,
        vid: int = 0,
        pid: int = 0,
        hid_path: str = "",
        connection_mode: str = "unconfirmed",
        connection_confidence: str = "low",
    ) -> None:
        self._xinput = xinput
        self.index = int(index)
        self.vid = int(vid or 0)
        self.pid = int(pid or 0)
        self.hid_path = str(hid_path or "")
        self.connection_mode = str(connection_mode or "unconfirmed")
        self.connection_confidence = str(connection_confidence or "low")
        self.activity = 0
        self.name = name
        self.path = f"xinput:{self.index}"
        self._connected = True
        self.connection_generation = 0
        self.last_valid_at = float("-inf")
        self.input_suspended = False
        self.input_gap_at = float("-inf")
        self.motor_error = ""
        self._last_motors: tuple[int, int] | None = None
        self._last_send_at = 0.0
        self.target_left = 0.0
        self.target_right = 0.0
        self.has_written_motors = False
        self.written_left = 0.0
        self.written_right = 0.0
        self.last_xinput_code: int | None = None
        self.write_error_count = 0

    @property
    def name(self):
        return self._name

    @name.setter
    def name(self, value):
        value = str(value or "")
        if getattr(self, "_name", None) != value:
            self._name = value
            self.auto_boost = bool(rumble_model_vendor(self._name))

    @property
    def connected(self) -> bool:
        return self._connected

    @connected.setter
    def connected(self, value: bool) -> None:
        if value != self._connected:
            self._last_motors = None
            self.has_written_motors = False
            self.last_xinput_code = None
            if value:
                # 同槽重连后，即使目标转速没变，Writer 也必须重新下发。
                self.connection_generation += 1
                self.motor_error = ""
            self._connected = value

    @property
    def feedback_name(self) -> str:
        return self.name or f"XInput 手柄 #{self.index + 1}"

    @property
    def feedback_ready(self) -> bool:
        return bool(self.connected and getattr(self._xinput, "available", False))

    @property
    def usb_feedback_ready(self) -> bool:
        return self.feedback_ready

    def force_zero(self, state):
        self._last_motors = None
        return self.write_output(state)

    def write_output(self, state) -> bool:
        if not self.feedback_ready:
            self._last_motors = None
            self.target_left = self.target_right = 0.0
            return False
        direct = getattr(state, "direct_motors", None)
        if direct is not None:
            left = max(0.0, min(1.0, float(direct[0])))
            right = max(0.0, min(1.0, float(direct[1])))
        else:
            start = getattr(state, "xinput_start", DEFAULT_XINPUT_START)
            boost = getattr(state, "xinput_boost", False)
            left = _xinput_motor_scale(getattr(state, "left", 0.0), start, boost)
            right_start = getattr(state, "right_start", None)
            right = _xinput_motor_scale(getattr(state, "right", 0.0),
                                        start if right_start is None else right_start, boost)
        if self.input_suspended and (left or right):
            return False
        self.target_left = round(left, 4)
        self.target_right = round(right, 4)
        l_speed = max(0, min(65535, int(round(left * 65535))))
        r_speed = max(0, min(65535, int(round(right * 65535))))
        target = (l_speed, r_speed)
        now = time.monotonic()
        prev = self._last_motors
        if prev is not None:
            if target == prev:
                return True
            # On active motors, coalesce tiny <2% fluctuations within 30 ms so wireless
            # 2.4 GHz dongles (GameSir / Xbox / BETOP) never see redundant 100 Hz IOCTL storms,
            # while transitions to or from zero always take effect immediately.
            both_active = (bool(l_speed) == bool(prev[0]) and bool(r_speed) == bool(prev[1]))
            if both_active and max(abs(l_speed - prev[0]), abs(r_speed - prev[1])) < 1310 and (now - self._last_send_at) < 0.03:
                return True
        self.output_attempts = getattr(self, "output_attempts", 0) + 1
        set_motors = getattr(self._xinput, "set_motors", None)
        if callable(set_motors):
            ok = bool(set_motors(self.index, left, right))
            code_fn = getattr(self._xinput, "last_set_code", None)
            if callable(code_fn):
                self.last_xinput_code = code_fn(self.index)
            else:
                self.last_xinput_code = 0 if ok else 1167
        else:
            ok = bool(self._xinput.rumble(self.index, max(left, right), 0.12))
            self.last_xinput_code = 0 if ok else 1167
        if ok:
            self._last_motors = target
            self._last_send_at = now
            self.has_written_motors = True
            self.written_left = round(l_speed / 65535.0, 4)
            self.written_right = round(r_speed / 65535.0, 4)
            # 成功的零输出也证明通道恢复，历史错误不应继续覆盖状态分类。
            self.motor_error = ""
        else:
            self._last_motors = None
            self.write_error_count += 1
            code_tag = f" (错误码 {self.last_xinput_code})" if self.last_xinput_code not in (None, 0) else ""
            self.motor_error = f"XInput 槽位 {self.index + 1} 震动写入失败{code_tag}，请检查连接和手柄模式"
        return ok


class GamepadManager:
    """统一管理 XInput、原生 HID（DualSense/DS4/Switch Pro）与 WinMM 回退读取。"""

    def __init__(self, xinput: XInputBackend | None = None, winmm: WinMMBackend | None = None) -> None:
        self.xinput = xinput or XInputBackend()
        self.winmm = winmm or WinMMBackend()
        self._hid_readers: dict[str, NativeHidReader] = {}
        self._reopen_after: dict[str, float] = {}
        self._slot_history: dict[int, Device] = {}
        self._xinput_adapters: dict[int, XInputFeedbackAdapter] = {}
        self.idle_receivers: list[dict] = []
        self._lock = threading.RLock()
        self._scan_lock = threading.Lock()

    def start_xinput_streaming(self) -> None:
        fn = getattr(self.xinput, "start_streaming", None)
        if callable(fn):
            fn()

    def stop_xinput_streaming(self) -> None:
        fn = getattr(self.xinput, "stop_streaming", None)
        if callable(fn):
            fn()

    def recover_stalled_slots(self, *, force: bool = False, reason: str = "driver_stall") -> list[int]:
        """对所有卡死的 XInput / WinMM 槽位触发带退避的代次隔离恢复，返回已重建的槽位。"""
        recovered: list[int] = []
        xi_recover = getattr(self.xinput, "recover_slot", None)
        if callable(xi_recover):
            for slot in list(getattr(self.xinput, "stalled_slots", ())):
                if xi_recover(slot, force=force, reason=reason):
                    recovered.append(int(slot))
        winmm_poll = getattr(self.winmm, "_poll", None)
        if isinstance(winmm_poll, BoundedIO) and getattr(self.winmm, "stalled_slots", None):
            winmm_poll.try_recover(force=force, reason=reason)
        return recovered

    def note_slot_gap(self, device, *, expired):
        with self._lock:
            if expired:
                # 保留只读证据到下一次扫描匹配：槽位号不是实体身份，清掉证据
                # 会让同一只手柄以通用身份重新出现并串用配置。
                self._slot_history[device.index] = device
                # XInput 槽位号不是实体身份。保留 path/serial/vid/pid/name 作为
                # 只读证据，让同一只手柄在漏报/重连后仍能匹配到自己的校准配置；
                # 只清除属于旧会话的可变状态，避免策略残留与配置串用。
                device.identity_stale = True
                try:
                    device.input_profile_override = None
                except Exception:
                    pass
                try:
                    device.session_key = ""
                except Exception:
                    pass
                adapter = self._xinput_adapters.get(device.index)
                if adapter is not None:
                    adapter.connected = False
                    adapter.name = device.name
                    adapter.vid = adapter.pid = 0
                    adapter.hid_path = ""
            else:
                self._slot_history[device.index] = device

    def refresh_batteries(self, devices: list[Device]) -> None:
        """仅供后台监控调用。驱动查询期间不能阻塞摇杆读取或震动输出。"""
        for device in devices:
            if device.transport != "xinput" or not device.connected:
                continue
            level = _battery_or_none(self.xinput, device.index)
            with self._lock:
                if self._slot_history.get(device.index) is device and device.connected:
                    device.battery = level

    def scan(self, pads: list[dict] | None = None) -> list[Device]:
        """扫描在线设备。

        pads 由后台监控线程在锁外预枚举后传入；此时跳过 SetupAPI 全量枚举，
        避免每 1.2s 一次的慢速 CreateFileW / HidD_* 阻塞 120Hz 主循环。
        不传时保持原有同步行为（界面「重新扫描」、后台线程缺席时的兜底）。
        """
        with self._scan_lock:
            if pads is None:
                pads = list_hid_pads()
            with self._lock:
                previous_slots = self._slot_history.copy()
                retry_slots = tuple(self._xinput_adapters)
            # Recheck missing live slots once before retiring their writers.
            devices = discover(self.xinput, hid_pads=pads, retry_slots=retry_slots,
                               previous_slots=previous_slots, query_battery=False)
            for dev in devices:
                previous = previous_slots.get(dev.index) if dev.transport == "xinput" else None
                if previous:
                    if _device_identity(previous) == _device_identity(dev):
                        dev.battery = previous.battery
                    elif isinstance(self.xinput, XInputBackend):
                        if ((previous.serial and dev.serial and previous.serial.casefold() != dev.serial.casefold())
                                or (not (previous.serial and dev.serial) and previous.path and dev.path
                                    and previous.path.casefold() != dev.path.casefold())):
                            self.xinput.replace_slot_owner(dev.index)
                        else:
                            self.xinput.invalidate_battery(dev.index)
            active_paths: set[str] = set()
            active_xinput_slots: set[int] = set()

            for dev in devices:
                if not dev.native_hid and dev.transport == "xinput":
                    active_xinput_slots.add(dev.index)
                    dev.identity_stale = False
                    activity = getattr(self.xinput, "activity", None)
                    dev.activity = int(activity(dev.index)) if callable(activity) else 0
                    continue
                if dev.native_hid and dev.path:
                    active_paths.add(dev.path)
                    with self._lock:
                        reader = self._hid_readers.get(dev.path)
                    now = time.monotonic()
                    stalled = (reader is not None and now >= self._reopen_after.get(dev.path, 0)
                               and getattr(reader, "input_stalled", lambda _: False)(now) is True)
                    if stalled:
                        self._reopen_after[dev.path] = now + 30.0
                    if reader is None or not reader.connected or stalled:
                        if reader is not None:
                            with self._lock:
                                self._hid_readers.pop(dev.path, None)
                            reader.close()
                        reader = NativeHidReader(
                            dev.path, dev.vid, dev.pid, dev.name, input_len=dev.input_len,
                            output_len=dev.output_len
                        )
                        try:
                            started = reader.start()
                        except (OSError, RuntimeError, ValueError):
                            started = False
                        if started:
                            with self._lock:
                                self._hid_readers[dev.path] = reader
                        else:
                            reader = None
                    if reader is not None:
                        dev.connected = reader.connected
                        dev.transport = reader.transport
                        dev.battery = reader.battery
                        dev.frames = int(getattr(reader, "frames_received", 0))
                        dev.data_ok = dev.frames > 0
                        rid = int(getattr(reader, "last_report_id", 0) or 0)
                        dev.last_report_id = f"0x{rid:02X}" if rid else ""
                        dev.report_mode = str(getattr(reader, "report_mode", "") or "")
                        _copy_hid_diag(dev, reader)
                    else:
                        dev.connected = False
                        dev.data_ok = False

            for path in self._reopen_after.keys() - active_paths:
                self._reopen_after.pop(path)
            with self._lock:
                retired = [self._hid_readers.pop(p) for p in self._hid_readers.keys() - active_paths]
            for reader in retired:
                reader.close()

            # WinMM 兼容通道独立扫描（M1）：不再因为已经发现 XInput / 原生 HID
            # 设备就跳过。XInput 手柄通常也会出现在 WinMM 的 joystick 枚举里，
            # 因此跳过已被 XInput 活跃槽位占用的 index，避免同一设备被重复注册；
            # 独立的 WinMM 手柄（在别的 index）则会被正常发现。
            if self.winmm.available:
                xinput_indices = {
                    d.index for d in devices if d.transport == "xinput"
                }
                known = {
                    identity
                    for dev in devices
                    if (identity := _device_identity(dev)) is not None
                }
                count = getattr(self.winmm, "device_count", None)
                scanner = getattr(self.winmm, "_scan", None)
                if isinstance(scanner, BoundedIO):
                    total = scanner.call(count, .2)
                else:
                    total = count() if callable(count) else MAX_CONTROLLERS
                for slot in range(max(0, int(total))):
                    try:
                        if isinstance(scanner, BoundedIO):
                            info, caps = scanner.call(lambda i=slot: self.winmm._sample(i), .2)
                            if info is None:
                                continue
                        else:
                            if self.winmm.probe(slot) is None:
                                continue
                            caps = self.winmm.caps(slot) if hasattr(self.winmm, "caps") else None
                    except OSError:
                        continue
                    # HID enumeration order is independent of joystick slots. Prefer
                    # corroborated model metadata, never copy pad zero to extra slots.
                    ids = (getattr(caps, "wMid", 0), getattr(caps, "wPid", 0))
                    name_hint = str(getattr(caps, "szPname", "") or "").strip().casefold()
                    matches = [p for p in pads if all(ids) and (p.get("vid"), p.get("pid")) == ids]
                    if not matches and name_hint:
                        matches = [p for p in pads if str(p.get("product", "")).strip().casefold() == name_hint]
                    if matches:
                        info = matches[0] if len(matches) == 1 else {
                            k: matches[0].get(k) for k in ("vid", "pid", "product")
                        }
                    else:
                        # A WinMM slot is not an index into SetupAPI either.
                        info = pads[0] if len(pads) == 1 and not name_hint and not all(ids) else {}
                    identity = _device_identity(info)
                    if identity is not None and identity in known:
                        continue
                    if identity is None and slot in xinput_indices:
                        continue
                    vid = int(info.get("vid", 0) or 0)
                    pid = int(info.get("pid", 0) or 0)
                    product = str(info.get("product", "") or "") or (
                        str(caps.szPname or "") if caps is not None else ""
                    )
                    kind, name, vendor, domestic = classify_detail(vid, pid, product)
                    devices.append(
                        Device(
                            index=slot,
                            kind=kind,
                            name=name if (vid or product) else f"DirectInput 手柄 #{slot + 1}",
                            vendor=vendor,
                            domestic=domestic,
                            vid=vid,
                            pid=pid,
                            transport="winmm",
                        )
                    )
            stale_slots = []
            idle_receivers = detect_idle_receivers(pads, devices)
            with self._lock:
                self.idle_receivers = idle_receivers
                if isinstance(self.winmm, WinMMBackend):
                    active = {dev.index for dev in devices if dev.transport == "winmm"}
                    for slot in self.winmm.axes.sessions.keys() - active:
                        self.winmm.axes.sessions.pop(slot)
                    self.winmm.stalled_slots.intersection_update(active)
                self._slot_history = {d.index: d for d in devices if d.transport == "xinput"}
                for slot, adapter in list(self._xinput_adapters.items()):
                    if slot not in active_xinput_slots:
                        # A slow scan may have missed a slot the mapping loop is still reading.
                        if time.monotonic() - adapter.last_valid_at < .125:
                            continue
                        self._xinput_adapters.pop(slot)
                        adapter.connected = False
                        generation = (self.xinput._rumble_gen.get(slot, 0)
                                      if isinstance(self.xinput, XInputBackend) else None)
                        stale_slots.append((slot, generation))
                        continue
                    dev = self._slot_history[slot]
                    old = previous_slots.get(slot)
                    if old and (old.serial.casefold() != dev.serial.casefold()
                                if old.serial and dev.serial else
                                old.path and dev.path and old.path.casefold() != dev.path.casefold()):
                        # A writer leased to the old pad must not target its replacement.
                        self._xinput_adapters.pop(slot)
                        adapter.connected = False
                        continue
                    adapter.name = dev.name
                    adapter.vid, adapter.pid = int(dev.vid or 0), int(dev.pid or 0)
                    adapter.hid_path = str(dev.path or "")
                    adapter.connection_mode = str(getattr(dev, "connection_mode", "unconfirmed") or "unconfirmed")
                    adapter.connection_confidence = str(getattr(dev, "connection_confidence", "low") or "low")
                    adapter.activity = dev.activity
                    if not adapter.input_suspended:
                        adapter.connected = True
            stop = getattr(self.xinput, "stop_rumble", None)
            if callable(stop):
                for slot, generation in stale_slots:
                    if isinstance(self.xinput, XInputBackend):
                        self.xinput.stop_rumble_bounded(slot, expected_gen=generation, timeout=0.05)
                    elif generation is None:
                        stop(slot)
                    else:
                        stop(slot, expected_gen=generation)
            return devices

    def feedback_reader(self, device):
        with self._lock:
            if device is None:
                return None
            if device.native_hid:
                reader = self._hid_readers.get(device.path)
                if reader is None:
                    return None
                ready = getattr(reader, "feedback_ready", reader.usb_feedback_ready)
                return reader if ready else None
            if device.transport == "xinput" and device.connected and getattr(self.xinput, "available", False):
                adapter = self._xinput_adapters.get(device.index)
                if adapter is None:
                    adapter = XInputFeedbackAdapter(
                        self.xinput, device.index, device.name,
                        vid=int(device.vid or 0), pid=int(device.pid or 0),
                        hid_path=str(device.path or ""),
                        connection_mode=str(getattr(device, "connection_mode", "unconfirmed") or "unconfirmed"),
                        connection_confidence=str(getattr(device, "connection_confidence", "low") or "low"),
                    )
                    adapter.activity = int(getattr(device, "activity", 0) or 0)
                    self._xinput_adapters[device.index] = adapter
                else:
                    adapter.name = device.name
                    if device.vid:
                        adapter.vid = int(device.vid)
                    if device.pid:
                        adapter.pid = int(device.pid)
                    if device.path:
                        adapter.hid_path = str(device.path)
                    adapter.connection_mode = str(getattr(device, "connection_mode", "unconfirmed") or "unconfirmed")
                    adapter.connection_confidence = str(getattr(device, "connection_confidence", "low") or "low")
                    adapter.activity = int(getattr(device, "activity", 0) or 0)
                return adapter if adapter.feedback_ready else None
            return None

    def read(self, device: Device) -> Reading:
        # 绝不在持有 self._lock 期间执行底层阻塞的 XInputGetState / joyGetPosEx，
        # 确保驱动卡死时重扫、停止映射、震动归零与退出仍可及时响应。
        if device.native_hid:
            with self._lock:
                reader = self._hid_readers.get(device.path) if device.path else None
            if reader is None or not reader.connected:
                device.connected = device.data_ok = False
                return Reading(connected=False, data_ok=False, name=device.name, kind=device.kind)
            device.connected = True
            device.transport = reader.transport
            device.battery = reader.battery
            reading = reader.read()
            device.frames = int(getattr(reader, "frames_received", 0))
            device.data_ok = bool(getattr(reading, "data_ok", True))
            device.last_report_id = str(getattr(reader, "last_report_id", "") or "")
            device.report_mode = str(getattr(reading, "report_mode", "") or "") or str(
                getattr(reader, "report_mode", "") or ""
            )
            _copy_hid_diag(device, reader)
            return reading
        if device.transport == "winmm":
            reading = self.winmm.read(device.index, device=device)
            device.connected = reading.connected
            device.data_ok = reading.connected and reading.data_ok
            return reading
        try:
            reading = self.xinput.read(device.index, device=device)
        except OSError:
            reading = Reading(connected=False, data_ok=False)
        now_mono = time.monotonic()
        device.connected = bool(reading.connected)
        device.data_ok = reading.connected and reading.data_ok
        gen_fn = getattr(self.xinput, "generation", None)
        if callable(gen_fn):
            gen_val = gen_fn(device.index)
            if isinstance(gen_val, (int, float)):
                device.session_generation = int(gen_val)
        if reading.connected:
            device.last_successful_read_at = now_mono
            if reading.data_ok:
                device.last_valid_sample_at = now_mono
            device.fault_reason = ""
            lc_map = getattr(self.xinput, "_last_change_at", None)
            if isinstance(lc_map, dict) and device.index in lc_map:
                device.last_input_change_at = float(lc_map[device.index])
        else:
            warming = getattr(self.xinput, "warming_slots", ())
            stale = getattr(self.xinput, "stale_slots", ())
            stalled = getattr(self.xinput, "stalled_slots", ())
            if device.index in warming:
                device.fault_reason = "warming"
            elif device.index in stale:
                device.fault_reason = "input_stale"
            elif device.index in stalled:
                device.fault_reason = "driver_stalled"
            else:
                device.fault_reason = "disconnected"
        with self._lock:
            adapter = self._xinput_adapters.get(device.index)
        if adapter is not None:
            device.last_output_result = "error" if adapter.motor_error else ("ok" if adapter.has_written_motors else "idle")
            # Only managed input sessions have a daemon to confirm expiry.
            if reading.connected:
                adapter.last_valid_at = now_mono
                adapter.input_suspended = False
                adapter.connected = True
            elif device.session_key and adapter.connected:
                adapter.input_suspended = True
                adapter.input_gap_at = time.perf_counter()
            else:
                adapter.connected = False
        device.activity = int(getattr(reading, "activity", 0) or 0)
        return reading

    def rumble(self, device: Device | None, strength: float = 0.45, duration: float = 0.22) -> bool:
        with self._lock:
            if device is None:
                return False
            if device.native_hid:
                reader = self._hid_readers.get(device.path) if device.path else None
                if reader is None or not reader.connected:
                    return False
                return reader.rumble(strength, duration)
            if device.transport == "xinput":
                return self.xinput.rumble(device.index, strength, duration)
            return False

    def feedback(
        self,
        device: "Device | None",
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
        """DualSense 触觉反馈；非原生 HID 手柄回退到 XInput 马达震动。"""
        with self._lock:
            if device is None:
                return False
            if device.native_hid:
                reader = self._hid_readers.get(device.path) if device.path else None
                if reader is None or not reader.connected:
                    return False
                return reader.feedback(
                    rumble,
                    trigger_strength=trigger_strength,
                    trigger_frequency=trigger_frequency,
                    trigger=trigger,
                    duration=duration,
                    trigger_ramp=trigger_ramp,
                    high=high,
                    low=low,
                    auto_off=auto_off,
                )
            if device.transport == "xinput" and trigger_strength <= 0.0:
                return self.xinput.rumble(device.index, rumble, duration)
            return False

    def clear_feedback(self, device: "Device | None") -> bool:
        """Release the manager lock before waiting on any device."""
        if device is None:
            return False
        if device.native_hid:
            with self._lock:
                reader = self._hid_readers.get(device.path) if device.path else None
            return reader.clear_feedback() if reader is not None else False
        if device.transport == "xinput":
            if isinstance(self.xinput, XInputBackend):
                return self.xinput.stop_rumble_bounded(device.index, timeout=0.025)
            stop = getattr(self.xinput, "stop_rumble", None)
            if callable(stop):
                return stop(device.index)
            return self.xinput.rumble(device.index, 0.0, 0.02)
        return False

    def close(self) -> bool:
        self.stop_xinput_streaming()
        slots_to_stop: set[int] = set()
        with self._scan_lock, self._lock:
            for reader in self._hid_readers.values():
                reader.close()
            self._hid_readers.clear()
            self._reopen_after.clear()
            for slot, adapter in list(self._xinput_adapters.items()):
                adapter.connected = False
                slots_to_stop.add(int(slot))
            self._xinput_adapters.clear()
        # 锁外执行带时间边界的停震清理，防止驱动挂起卡死 _scan_lock / _lock 或拖住退出流程。
        stop_bounded = getattr(self.xinput, "stop_rumble_bounded", None)
        stop_plain = getattr(self.xinput, "stop_rumble", None)
        if isinstance(self.xinput, XInputBackend):
            slots_to_stop.update(self.xinput.active_motor_slots())
        confirmed = True
        deadline = time.perf_counter() + 0.25
        for slot in sorted(slots_to_stop):
            if callable(stop_bounded):
                if not stop_bounded(slot, timeout=max(0., deadline - time.perf_counter()), retries=1):
                    confirmed = False
            elif callable(stop_plain):
                stop_plain(slot, retries=1)
        xi_close = getattr(self.xinput, "close", None)
        if callable(xi_close):
            xi_close()
        wm_close = getattr(self.winmm, "close", None)
        if callable(wm_close):
            wm_close()
        return confirmed
