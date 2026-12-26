"""Cross-version single-instance mapping mutex and instance metadata helper.

Prevents multiple PetitPad daemons (different ports, --no-ui, or old/new EXEs)
from reading the same controller and sending duplicate SendInput events.
Never terminates any other process.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import secrets
import os
from pathlib import Path
import sys
import tempfile
import time

from .feedback_diag import count_other_petitpad_processes
from .storage_paths import user_data_dir

DEFAULT_MUTEX_NAME = "Local\\PetitPad.MappingDaemon.v1"
ERROR_ACCESS_DENIED = 5
ERROR_ALREADY_EXISTS = 183
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0x00000000


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


def get_process_create_time(pid: int) -> int | None:
    """Query a process's Win32 creation FILETIME (query-only) to defeat PID reuse."""
    if sys.platform != "win32" or type(pid) is not int or pid <= 0:
        return None
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
        ]
        k32.GetProcessTimes.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            code = wintypes.DWORD(0)
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)) or int(code.value) != STILL_ACTIVE:
                return None
            c_t, e_t, k_t, u_t = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
            if not k32.GetProcessTimes(handle, ctypes.byref(c_t), ctypes.byref(e_t), ctypes.byref(k_t), ctypes.byref(u_t)):
                return None
            return (int(c_t.dwHighDateTime) << 32) | int(c_t.dwLowDateTime)
        finally:
            k32.CloseHandle(handle)
    except (AttributeError, OSError):
        return None


def is_process_alive(pid: int, *, expected_create_time: int | None = None) -> bool:
    """Verify that pid is alive AND (when recorded) matches its original creation time."""
    if type(pid) is not int or pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    actual = get_process_create_time(pid)
    if actual is None:
        return False
    if expected_create_time is not None:
        try:
            exp = int(expected_create_time)
            if exp > 0 and actual != exp:
                return False
        except (TypeError, ValueError):
            pass
    return True


def is_instance_record_alive(record: dict | None) -> bool:
    """Return True only when instance.json refers to an actually live matching process."""
    if not isinstance(record, dict):
        return False
    pid = record.get("pid")
    if type(pid) is not int or pid <= 0:
        return False
    exp_ct = record.get("process_create_time")
    return is_process_alive(pid, expected_create_time=exp_ct if isinstance(exp_ct, int) and exp_ct > 0 else None)


def get_process_handle_count() -> int:
    """Return current process OS handle count for bounded resource telemetry."""
    if sys.platform != "win32":
        return 0
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetProcessHandleCount.restype = wintypes.BOOL
        count = wintypes.DWORD(0)
        if k32.GetProcessHandleCount(k32.GetCurrentProcess(), ctypes.byref(count)):
            return int(count.value)
    except (AttributeError, OSError):
        pass
    return 0


class InstanceShutdownSignal:
    """Named Win32 Event allowing clean shutdown signaling even in --no-ui (port=0) mode."""

    def __init__(self, name: str | None = None) -> None:
        self.name = name or f"Local\\PetitPad.Shutdown.{os.getpid()}.{secrets.token_hex(8)}"
        self._handle: int | None = None
        self._fallback = False
        self._closed = False
        if sys.platform == "win32":
            try:
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
                k32.CreateEventW.restype = wintypes.HANDLE
                handle = k32.CreateEventW(None, True, False, self.name)
                if handle:
                    self._handle = int(handle)
            except (AttributeError, OSError):
                self._handle = None

    @property
    def active(self) -> bool:
        return self._handle is not None and not self._closed

    def wait(self, timeout: float = 0.25) -> bool:
        """Return True if signaled within timeout seconds."""
        if self._closed:
            return False
        if self._handle is None or sys.platform != "win32":
            time.sleep(min(0.05, max(0.0, float(timeout))))
            return self._fallback
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k32.WaitForSingleObject.restype = wintypes.DWORD
            ms = max(0, int(round(float(timeout) * 1000)))
            return int(k32.WaitForSingleObject(wintypes.HANDLE(self._handle), ms)) == WAIT_OBJECT_0
        except (AttributeError, OSError):
            return False

    def trigger(self) -> bool:
        if self._handle is None or sys.platform != "win32":
            self._fallback = True
            return True
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.SetEvent.argtypes = [wintypes.HANDLE]
            k32.SetEvent.restype = wintypes.BOOL
            return bool(k32.SetEvent(wintypes.HANDLE(self._handle)))
        except (AttributeError, OSError):
            return False

    def close(self) -> None:
        self._closed = True
        handle = self._handle
        self._handle = None
        if handle and sys.platform == "win32":
            try:
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.CloseHandle.argtypes = [wintypes.HANDLE]
                k32.CloseHandle.restype = wintypes.BOOL
                k32.CloseHandle(wintypes.HANDLE(handle))
            except (AttributeError, OSError):
                pass


def signal_instance_shutdown(record: dict | None) -> bool:
    """Signal a verified live PetitPad instance (including --no-ui port=0) via its shutdown Event."""
    if sys.platform != "win32" or not isinstance(record, dict):
        return False
    event_name = str(record.get("shutdown_event") or "").strip()
    if not event_name.startswith("Local\\PetitPad.Shutdown."):
        return False
    if not is_instance_record_alive(record):
        return False
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        k32.OpenEventW.restype = wintypes.HANDLE
        k32.SetEvent.argtypes = [wintypes.HANDLE]
        k32.SetEvent.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        handle = k32.OpenEventW(EVENT_MODIFY_STATE, False, event_name)
        if not handle:
            return False
        try:
            return bool(k32.SetEvent(handle))
        finally:
            k32.CloseHandle(handle)
    except (AttributeError, OSError):
        return False


def instance_info_path(root: Path | None = None) -> Path:
    base = root if root is not None else user_data_dir()
    return base / "instance.json"


def read_instance_info(root: Path | None = None) -> dict:
    path = instance_info_path(root)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return {}


def last_workbench() -> tuple[str, int] | None:
    """Recover a route only. The caller must verify the live owner separately."""
    try:
        data = json.loads((user_data_dir() / "workbench.json").read_text(encoding="utf-8"))
        key, port = data["installation"], data["ports"][0]
        if (isinstance(key, str) and len(key) == 32 and all(c in "0123456789abcdef" for c in key)
                and type(port) is int and 0 < port < 65536):
            return key, port
    except (IndexError, KeyError, OSError, ValueError, TypeError):
        pass
    return None


def workbench_routes(port: int, root: Path | None = None) -> tuple[str, list[int]]:
    """Remember the last loopback ports and a per-installation UI identifier.

    This identifier is for matching builds, never for authorizing commands.
    """
    directory = root or user_data_dir()
    path = directory / "workbench.json"
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(previous, dict):
            previous = {}
    except (OSError, ValueError):
        previous = {}
    identity = previous.get("installation")
    if (not isinstance(identity, str) or len(identity) != 32
            or any(c not in "0123456789abcdef" for c in identity)):
        identity = secrets.token_hex(16)
    ports = [port]
    history = previous.get("ports")
    if isinstance(history, list):
        for old in history[:64]:
            if type(old) is int and 0 < old < 65536 and old not in ports:
                ports.append(old)
    data = {"installation": identity, "ports": ports[:64]}
    if previous != data:
        pending = None
        try:
            directory.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                             delete=False, prefix=".workbench-") as f:
                pending = Path(f.name)
                json.dump(data, f)
            os.replace(pending, path)
        except OSError:
            if pending is not None:
                try:
                    pending.unlink(missing_ok=True)
                except OSError:
                    pass
    return identity, ports[:64]


_OWNED_RECORD_STAMP: tuple[int, float, int | None] | None = None


def write_instance_info(
    *,
    port: int,
    build_id: str,
    version: str,
    root: Path | None = None,
    mode: str | None = None,
    shutdown_event: str = "",
    installation: str = "",
) -> dict:
    global _OWNED_RECORD_STAMP
    path = instance_info_path(root)
    pid = os.getpid()
    started_at = round(time.time(), 3)
    create_time = get_process_create_time(pid)
    resolved_mode = str(mode) if mode else ("ui" if int(port) > 0 else "no-ui")
    payload = {
        "pid": pid,
        "port": int(port),
        "mode": resolved_mode,
        "build_id": str(build_id or ""),
        "version": str(version or ""),
        "started_at": started_at,
        "process_create_time": create_time,
        "shutdown_event": str(shutdown_event or ""),
        "installation": str(installation or ""),
    }
    tmp_path: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".instance.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = fh.name
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2))
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, path)
        _OWNED_RECORD_STAMP = (pid, started_at, create_time)
        tmp_path = None
    except OSError:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return payload


def clear_instance_info(root: Path | None = None, *, started_at: float | None = None) -> None:
    path = instance_info_path(root)
    try:
        current = read_instance_info(root)
        if not current:
            return
        if int(current.get("pid") or 0) != os.getpid():
            return
        expected_started = started_at
        if expected_started is None and _OWNED_RECORD_STAMP and _OWNED_RECORD_STAMP[0] == os.getpid():
            expected_started = _OWNED_RECORD_STAMP[1]
        if expected_started is not None and current.get("started_at") not in (None, expected_started):
            # A newer record for the same PID exists (or test fixture replaced it): do not clobber.
            return
        path.unlink(missing_ok=True)
    except OSError:
        pass


def other_petitpad_count() -> int:
    """Safely count other running PetitPad*.exe processes without touching them."""
    try:
        return int(count_other_petitpad_processes())
    except Exception:
        return 0


class MappingInstanceLock:
    """Process-wide single-instance mutex preventing duplicate controller mapping."""

    def __init__(self, name: str = DEFAULT_MUTEX_NAME) -> None:
        self.name = name
        self._handle: int | None = None
        self.acquired = False
        self.already_running = False
        self.last_error = 0

    def acquire(self) -> bool:
        """Attempt to claim the mapping mutex. Returns True if this process owns mapping."""
        if self.acquired:
            return True
        if sys.platform != "win32":
            self.acquired = True
            self.already_running = False
            return True
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            k32.CreateMutexW.restype = wintypes.HANDLE
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL

            ctypes.set_last_error(0)
            handle = k32.CreateMutexW(None, False, self.name)
            err = int(ctypes.get_last_error())
            self.last_error = err
            if not handle:
                if err == ERROR_ACCESS_DENIED:
                    # Another elevated/different-integrity PetitPad process holds this mutex.
                    self.acquired = False
                    self.already_running = True
                    return False
                # A failed claim cannot prove the previous mapper released its device.
                self.acquired = False
                self.already_running = False
                return False
            if err == ERROR_ALREADY_EXISTS:
                k32.CloseHandle(wintypes.HANDLE(handle))
                self._handle = None
                self.acquired = False
                self.already_running = True
                return False
            self._handle = int(handle)
            self.acquired = True
            self.already_running = False
            return True
        except (AttributeError, OSError):
            self.acquired = False
            self.already_running = False
            return False

    def release(self) -> None:
        handle = self._handle
        self._handle = None
        self.acquired = False
        if handle and sys.platform == "win32":
            try:
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.CloseHandle.argtypes = [wintypes.HANDLE]
                k32.CloseHandle.restype = wintypes.BOOL
                k32.CloseHandle(wintypes.HANDLE(handle))
            except (AttributeError, OSError):
                pass

    def __enter__(self) -> MappingInstanceLock:
        self.acquire()
        return self

    def __exit__(self, *_exc) -> None:
        self.release()
