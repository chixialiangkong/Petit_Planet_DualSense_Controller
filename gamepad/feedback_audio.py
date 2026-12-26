"""Block-oriented ABI. ctypes releases the GIL for native calls."""
from __future__ import annotations

import ctypes as c
import hashlib
from pathlib import Path
import platform
import sys

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
DLL = ROOT / "PetitAudio.dll" if getattr(sys, "frozen", False) else ROOT / "build/haptics/PetitAudio.dll"
PROCESS_LOOPBACK_MIN_BUILD = 20348  # Windows Server 2022 / Windows 11 21H2+
CAPTURE_RING_FRAMES = 9600
F = c.c_float
Block = F * 960
PCM = c.c_short * 960
Stats = c.c_uint * 5
Ptr = c.c_void_p

_UNSUPPORTED_LOOPBACK_CODES = frozenset({
    0x80004001,  # E_NOTIMPL
    0x80004002,  # E_NOINTERFACE
    0x80070032,  # ERROR_NOT_SUPPORTED
    0x80070057,  # E_INVALIDARG (Win10 < 20348 rejects VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK)
})


class _RTL_OSVERSIONINFOW(c.Structure):
    _fields_ = [
        ("dwOSVersionInfoSize", c.c_ulong),
        ("dwMajorVersion", c.c_ulong),
        ("dwMinorVersion", c.c_ulong),
        ("dwBuildNumber", c.c_ulong),
        ("dwPlatformId", c.c_ulong),
        ("szCSDVersion", c.c_wchar * 128),
    ]


def _windows_version_tuple() -> tuple[int, int, int]:
    if sys.platform != "win32":
        return (0, 0, 0)
    try:
        ntdll = c.WinDLL("ntdll")
        info = _RTL_OSVERSIONINFOW()
        info.dwOSVersionInfoSize = c.sizeof(info)
        if ntdll.RtlGetVersion(c.byref(info)) == 0:
            return (int(info.dwMajorVersion), int(info.dwMinorVersion), int(info.dwBuildNumber))
    except (AttributeError, OSError):
        pass
    try:
        v = sys.getwindowsversion()
        return (int(v.major), int(v.minor), int(v.build))
    except AttributeError:
        return (0, 0, 0)


def windows_audio_capabilities() -> dict:
    """Detect OS version and whether Windows WASAPI Process Loopback is supported."""
    if sys.platform != "win32":
        return {
            "platform": sys.platform,
            "osName": platform.system(),
            "major": 0,
            "minor": 0,
            "build": 0,
            "processLoopbackSupported": False,
            "reason": "非 Windows 系统不支持进程回环采音",
        }
    major, minor, build = _windows_version_tuple()
    is_win11 = major > 10 or (major == 10 and build >= 22000)
    os_name = f"Windows 11 (Build {build})" if is_win11 else f"Windows {major}.{minor} (Build {build})"
    supported = major > 10 or (major == 10 and build >= PROCESS_LOOPBACK_MIN_BUILD)
    if supported:
        reason = "系统支持 WASAPI 进程树回环采音"
    else:
        reason = (
            f"当前系统 {os_name} 不支持进程回环采音（需 Windows 11 或 Windows 10 Build "
            f"{PROCESS_LOOPBACK_MIN_BUILD}+），将自动使用手柄动作备用震动"
        )
    return {
        "platform": "win32",
        "osName": os_name,
        "major": major,
        "minor": minor,
        "build": build,
        "processLoopbackSupported": supported,
        "reason": reason,
    }


def is_loopback_unsupported_error(exc: BaseException) -> bool:
    code = getattr(exc, "hresult", None)
    if isinstance(code, int) and (code & 0xFFFFFFFF) in _UNSUPPORTED_LOOPBACK_CODES:
        return True
    text = str(exc).upper()
    return any(f"0X{c_:08X}" in text for c_ in _UNSUPPORTED_LOOPBACK_CODES)


def checked(hr):
    if hr < 0:
        code = hr & 0xffffffff
        messages = {
            0x80004001: "当前 Windows 版本不支持进程回环采音",
            0x80004002: "系统音频接口不支持进程回环采音",
            0x80070032: "当前系统不支持进程回环采音",
            0x80070057: "进程回环采音参数不受当前系统支持",
            0x80070490: "找不到 HID 设备实例",
            0x8007048F: "未找到同一手柄的音频端点",
            0x88890008: "端点未支持 48 kHz 四声道格式",
            0x88890004: "音频设备已切换或断开",
            0x88890017: "Windows 音频服务未运行",
            0x80070034: "匹配到多个端点",
            0x800705B4: "音频激活超时",
            0x80070005: "访问被拒绝或无法确认设备归属",
        }
        err = OSError(f"{messages.get(code, 'WASAPI 调用失败')} (0x{code:08X})")
        err.hresult = code
        raise err
    return hr


class Audio:
    def __init__(self):
        lib = self.lib = c.CDLL(str(DLL))
        lib.pp_open.restype = Ptr
        # Optional split-DSP ABI (PetitPad v2.0.6+): separates ambient bed from
        # footstep accent. Older DLLs don't export these; Signal falls back safely.
        for name, args in {
            "process_split": [PCM, Block, Block, Ptr, Ptr, Ptr],
            "mix_channels_split": [Block, Block, Block, F, F, F, Ptr, F, F],
        }.items():
            fn = getattr(lib, "pp_" + name, None)
            if fn is not None:
                fn.argtypes = args
                fn.restype = None
        for name, args in {
            "close": [], "stop_render": [], "stop_capture": [], "capture": [c.c_uint],
            "endpoint": [c.c_wchar_p, c.c_wchar_p, Stats, c.c_int],
            "read": [PCM, Stats], "write": [Block],
        }.items():
            fn = getattr(lib, "pp_" + name)
            fn.argtypes = [Ptr, *args]
            if name in ("close", "stop_render", "stop_capture"):
                fn.restype = None
        self.ctx = lib.pp_open()
        if not self.ctx:
            raise OSError("音频线程 COM 初始化失败")
        self.stats, self.pcm = Stats(), PCM()

    def endpoint(self, path, start=False):
        buf, fmt = c.create_unicode_buffer(512), Stats()
        hr = self.lib.pp_endpoint(self.ctx, path, buf, fmt, start)
        label = f"{fmt[0]} Hz · {fmt[1]} ch · {fmt[2]} bit {'float' if fmt[4] else 'PCM'} · mask {fmt[3]:#x}"
        try:
            checked(hr)
        except OSError as exc:
            raise OSError(f"{exc} {label if fmt[0] else ''}") from exc
        return {"id": buf.value, "format": label, "key": hashlib.sha256(
            (path + buf.value + label).encode()).hexdigest()}

    def capture(self, pid):
        checked(self.lib.pp_capture(self.ctx, pid))

    def read(self):
        checked(self.lib.pp_read(self.ctx, self.pcm, self.stats))
        return self.pcm

    def write(self, block):
        return checked(self.lib.pp_write(self.ctx, block)) == 0

    def stop_render(self):
        self.lib.pp_stop_render(self.ctx)

    def stop_capture(self):
        self.lib.pp_stop_capture(self.ctx)

    def close(self):
        if self.ctx:
            self.lib.pp_close(self.ctx)
            self.ctx = None
