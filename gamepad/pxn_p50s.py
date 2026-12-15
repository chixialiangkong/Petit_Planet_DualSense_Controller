"""PXN-P50S (莱仕达 PXN-P50S) device identification and standard XInput Rumble adapter.

Design boundaries:
- Zero fabricated VID/PIDs or proprietary HID packets: hardware IDs are matched via
  explicit product names or user-configured VID:PID entries (`pxn.customIds`), never guessed.
- Standard Windows API only (`XInputSetState` via existing XInputBackend / Writer);
  no third-party SDL dependency and no interference with DualSense HD Audio or triggers.
- DirectInput / WinMM devices without exposed XInput or verified FFB report
  `is_rumble_supported() == False` with clear guidance to switch to PC/XInput mode.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import time

PXN_P50S_ID = "pxn_p50s"
PXN_P50S_DISPLAY = "莱仕达 PXN-P50S"

# Explicit PXN-P50S product name tokens (compact lowercase alphanumeric).
# Never matches generic "Xbox 360 Controller" or unrelated PXN models.
_PXN_P50S_NAME_TOKENS = (
    "pxnp50s",
    "莱仕达p50s",
    "p50s",
)

_VID_PID_RE = re.compile(r"^(?:0x)?([0-9a-fA-F]{4}):(?:0x)?([0-9a-fA-F]{4})$")

# Software output intensity presets (note: software level, not physical amplitude).
PXN_TEST_PRESETS: dict[str, dict] = {
    "light": {"label": "轻微震动", "left": 0.20, "right": 0.20, "duration": 0.35},
    "normal": {"label": "普通震动", "left": 0.40, "right": 0.40, "duration": 0.45},
    "strong": {"label": "强烈震动", "left": 0.75, "right": 0.75, "duration": 0.50},
    "max": {"label": "最大震动", "left": 1.00, "right": 1.00, "duration": 0.50},
    "left": {"label": "左侧测试", "left": 1.00, "right": 0.00, "duration": 0.50},
    "right": {"label": "右侧测试", "left": 0.00, "right": 1.00, "duration": 0.50},
}

PXN_CONFIG_LIMITS = {
    "intensity": (0.0, 1.0),
    "leftGain": (0.0, 1.0),
    "rightGain": (0.0, 1.0),
}


def pxn_config_defaults() -> dict:
    """Default configurable PXN-P50S settings (no hardcoded unverified VID/PID)."""
    return {
        "intensity": 1.0,
        "leftGain": 1.0,
        "rightGain": 1.0,
        "customIds": [],
    }


def _compact(text: str) -> str:
    return "".join(ch for ch in (text or "").casefold() if ch.isalnum())


def normalize_vid_pid(entry: str) -> str:
    """Validate and normalize a 'VID:PID' string into 'XXXX:YYYY' uppercase hex."""
    if not isinstance(entry, str):
        raise ValueError("VID:PID 项必须为字符串")
    m = _VID_PID_RE.fullmatch(entry.strip())
    if not m:
        raise ValueError(f"无效的 VID:PID 格式：{entry!r}（示例：045E:028E）")
    return f"{m.group(1).upper()}:{m.group(2).upper()}"


def parse_vid_pid_pairs(custom_ids) -> set[tuple[int, int]]:
    pairs: set[tuple[int, int]] = set()
    if not isinstance(custom_ids, (list, tuple, set)):
        return pairs
    for item in custom_ids:
        if not isinstance(item, str):
            continue
        m = _VID_PID_RE.fullmatch(item.strip())
        if m:
            pairs.add((int(m.group(1), 16), int(m.group(2), 16)))
    return pairs


def infer_connection_transport(hid_path: str = "", transport: str = "") -> str:
    """Infer USB vs Bluetooth vs XInput/WinMM transport from Windows device path and backend."""
    path_low = (hid_path or "").lower()
    if any(tok in path_low for tok in ("bth", "bluetooth", "bthport", "00001124-", "00001812-")):
        return "bluetooth"
    if "\\\\?\\usb#" in path_low or "\\\\?\\hid#vid_" in path_low:
        return "usb"
    t = (transport or "").lower()
    if t == "hid-bt":
        return "bluetooth"
    if t == "hid-usb":
        return "usb"
    if t in ("xinput", "winmm", "usb", "bluetooth"):
        return t
    return "unknown"


def match_pxn_p50s(
    vid: int = 0,
    pid: int = 0,
    product_name: str = "",
    *,
    custom_ids=(),
) -> bool:
    """Identify PXN-P50S via configurable VID:PID pairs or explicit model name.

    Generic Xbox names ("Xbox 360 Controller", "Xbox Wireless Controller") NEVER match
    unless the user explicitly binds that device manually.
    """
    vid_i = int(vid or 0)
    pid_i = int(pid or 0)
    if vid_i and pid_i and (vid_i, pid_i) in parse_vid_pid_pairs(custom_ids):
        return True
    compact = _compact(product_name)
    if not compact:
        return False
    return any(tok in compact for tok in _PXN_P50S_NAME_TOKENS)


@dataclass(frozen=True)
class RumbleCapabilities:
    """Standardized rumble capability description returned by get_rumble_capabilities()."""

    supported: bool
    backend: str                  # "xinput" | "winmm_none" | "unsupported"
    transport: str                # "usb" | "bluetooth" | "xinput" | "winmm" | "unknown"
    independent_motors: bool
    max_motor_value: int          # 65535 for XInput, 0 when unsupported
    supports_duration: bool
    supports_fade: bool
    supports_hd_haptics: bool
    supports_adaptive_triggers: bool
    hardware_verified: bool
    reason: str = ""

    def as_dict(self) -> dict:
        return {
            "supported": self.supported,
            "backend": self.backend,
            "transport": self.transport,
            "independentMotors": self.independent_motors,
            "maxMotorValue": self.max_motor_value,
            "supportsDuration": self.supports_duration,
            "supportsFade": self.supports_fade,
            "supportsHdHaptics": self.supports_hd_haptics,
            "supportsAdaptiveTriggers": self.supports_adaptive_triggers,
            "hardwareVerified": self.hardware_verified,
            "reason": self.reason,
        }


class RumbleAdapter:
    """Unified standard Rumble control interface for non-DualSense controllers."""

    def set_rumble(self, left: float, right: float) -> bool:
        raise NotImplementedError

    def stop_rumble(self) -> bool:
        raise NotImplementedError

    def set_rumble_duration(self, left: float, right: float, duration: float, *, now: float | None = None) -> bool:
        raise NotImplementedError

    def fade_rumble(
        self,
        left: float,
        right: float,
        duration: float,
        *,
        fade_in: float = 0.0,
        fade_out: float = 0.0,
        now: float | None = None,
    ) -> bool:
        raise NotImplementedError

    def is_rumble_supported(self) -> bool:
        raise NotImplementedError

    def get_rumble_capabilities(self) -> RumbleCapabilities:
        raise NotImplementedError


@dataclass
class _TimedEnvelope:
    left: float
    right: float
    started_at: float
    duration: float
    fade_in: float = 0.0
    fade_out: float = 0.0

    def evaluate(self, now: float) -> tuple[float, float] | None:
        elapsed = now - self.started_at
        if elapsed < 0.0:
            return (0.0, 0.0)
        if elapsed >= self.duration:
            return None
        scale = 1.0
        if self.fade_in > 0.0 and elapsed < self.fade_in:
            scale = min(scale, elapsed / self.fade_in)
        remaining = self.duration - elapsed
        if self.fade_out > 0.0 and remaining < self.fade_out:
            scale = min(scale, remaining / self.fade_out)
        scale = max(0.0, min(1.0, scale))
        return (self.left * scale, self.right * scale)


class PxnP50sRumbleAdapter(RumbleAdapter):
    """Standard XInput dual-motor Rumble adapter for PXN-P50S.

    - Reuses PetitPad's XInputBackend (`XInputSetState`) without spawning per-call stop threads.
    - Supports direct calls (`set_rumble`, `stop_rumble`), timed bursts (`set_rumble_duration`),
      and smooth ramps (`fade_rumble`) evaluated cleanly on tick (`tick(now)` / `sample(now)`).
    - Deduplicates redundant identical writes and immediately zeroes on disconnect/stop.
    - Reports unsupported cleanly on WinMM/DirectInput without sending unverified HID reports.
    """

    def __init__(
        self,
        xinput_backend=None,
        slot: int | None = None,
        *,
        name: str = PXN_P50S_DISPLAY,
        vid: int = 0,
        pid: int = 0,
        hid_path: str = "",
        transport: str = "xinput",
        connected: bool = True,
    ) -> None:
        self._xinput = xinput_backend
        self.slot = slot
        self.name = name or PXN_P50S_DISPLAY
        self.vid = int(vid or 0)
        self.pid = int(pid or 0)
        self.hid_path = str(hid_path or "")
        self.transport = str(transport or "xinput")
        self._connected = bool(connected)
        self._envelope: _TimedEnvelope | None = None
        self._last_written: tuple[int, int] | None = None
        self.current_left = 0.0
        self.current_right = 0.0
        self.write_errors = 0
        self.last_error = ""

    @property
    def connected(self) -> bool:
        return self._connected

    @connected.setter
    def connected(self, value: bool) -> None:
        val = bool(value)
        if val != self._connected:
            self._connected = val
            if not val:
                self._envelope = None
                self.current_left = 0.0
                self.current_right = 0.0
                # Best-effort stop on disconnect without retrying a dead handle infinitely.
                if self._xinput is not None and self.slot is not None:
                    stop = getattr(self._xinput, "stop_rumble", None)
                    if callable(stop):
                        try:
                            stop(self.slot, retries=1)
                        except Exception:
                            pass
                self._last_written = None
            else:
                self._last_written = None
                self.last_error = ""

    def rebind_slot(self, new_slot: int | None, *, connected: bool = True) -> None:
        """Handle XInput slot index changes cleanly: stop old slot and reset state."""
        if self.slot is not None and self.slot != new_slot and self._xinput is not None:
            stop = getattr(self._xinput, "stop_rumble", None)
            if callable(stop):
                try:
                    stop(self.slot, force=True, retries=1)
                except Exception:
                    pass
        self.slot = new_slot
        self._connected = bool(connected and new_slot is not None)
        self._envelope = None
        self._last_written = None
        self.current_left = 0.0
        self.current_right = 0.0

    def is_rumble_supported(self) -> bool:
        if not self._connected:
            return False
        if self.transport == "winmm":
            return False
        return bool(
            self._xinput is not None
            and getattr(self._xinput, "available", False)
            and self.slot is not None
            and 0 <= int(self.slot) < 4
        )

    def get_rumble_capabilities(self) -> RumbleCapabilities:
        conn = infer_connection_transport(self.hid_path, self.transport)
        if self.transport == "winmm":
            return RumbleCapabilities(
                supported=False,
                backend="winmm_none",
                transport="winmm",
                independent_motors=False,
                max_motor_value=0,
                supports_duration=False,
                supports_fade=False,
                supports_hd_haptics=False,
                supports_adaptive_triggers=False,
                hardware_verified=False,
                reason="当前处于 DirectInput / WinMM 仅输入模式，未暴露可用震动通道，请切换至 PC / XInput 模式",
            )
        supported = self.is_rumble_supported()
        return RumbleCapabilities(
            supported=supported,
            backend="xinput" if supported else "unsupported",
            transport=conn,
            independent_motors=supported,
            max_motor_value=65535 if supported else 0,
            supports_duration=supported,
            supports_fade=supported,
            supports_hd_haptics=False,
            supports_adaptive_triggers=False,
            hardware_verified=False,  # Must remain False until physically tested on PXN-P50S!
            reason="" if supported else "手柄未连接或 XInput 通道不可用",
        )

    @staticmethod
    def _clamp01(value: float) -> float:
        try:
            v = float(value)
        except (TypeError, ValueError):
            return 0.0
        if v != v:  # NaN
            return 0.0
        return max(0.0, min(1.0, v))

    def set_rumble(self, left: float, right: float) -> bool:
        """Set independent L/R motor speeds [0.0..1.0] via XInputSetState (0..65535)."""
        l_val = self._clamp01(left)
        r_val = self._clamp01(right)
        if not self.is_rumble_supported():
            self.current_left = self.current_right = 0.0
            self.last_error = "PXN-P50S 当前不支持或未建立 XInput 震动通道"
            return False
        l_word = int(round(l_val * 65535))
        r_word = int(round(r_val * 65535))
        target = (l_word, r_word)
        if target == self._last_written:
            self.current_left, self.current_right = l_val, r_val
            return True
        set_motors = getattr(self._xinput, "set_motors", None)
        if callable(set_motors):
            ok = bool(set_motors(int(self.slot), l_val, r_val))
        else:
            ok = False
        if ok:
            self._last_written = target
            self.current_left, self.current_right = l_val, r_val
            if l_word or r_word:
                self.last_error = ""
        else:
            self._last_written = None
            self.current_left = self.current_right = 0.0
            self.write_errors += 1
            self.last_error = f"PXN-P50S (XInput 槽位 {int(self.slot) + 1}) 震动写入失败"
        return ok

    def stop_rumble(self) -> bool:
        """Immediately cancel any timed/faded envelope and zero both motors."""
        self._envelope = None
        self.current_left = 0.0
        self.current_right = 0.0
        if self._xinput is None or self.slot is None:
            self._last_written = None
            return True
        stop = getattr(self._xinput, "stop_rumble", None)
        if callable(stop):
            ok = bool(stop(int(self.slot), force=True, retries=2))
            if ok:
                self._last_written = (0, 0)
            return ok
        return self.set_rumble(0.0, 0.0)

    def set_rumble_duration(
        self,
        left: float,
        right: float,
        duration: float,
        *,
        now: float | None = None,
    ) -> bool:
        """Schedule a bounded-duration rumble without spawning a delayed stop thread."""
        return self.fade_rumble(left, right, duration, fade_in=0.0, fade_out=0.0, now=now)

    def fade_rumble(
        self,
        left: float,
        right: float,
        duration: float,
        *,
        fade_in: float = 0.0,
        fade_out: float = 0.0,
        now: float | None = None,
    ) -> bool:
        """Schedule a smooth fade-in / fade-out rumble evaluated on tick()."""
        if not self.is_rumble_supported():
            self.last_error = "PXN-P50S 当前未建立 XInput 震动通道"
            return False
        dur = max(0.03, min(3.0, float(duration)))
        l_val = self._clamp01(left)
        r_val = self._clamp01(right)
        if l_val <= 0.0 and r_val <= 0.0:
            return self.stop_rumble()
        fi = max(0.0, min(dur, float(fade_in)))
        fo = max(0.0, min(dur - fi, float(fade_out))) if (fi + float(fade_out) > dur) else max(0.0, float(fade_out))
        t0 = time.perf_counter() if now is None else float(now)
        self._envelope = _TimedEnvelope(
            left=l_val, right=r_val, started_at=t0, duration=dur, fade_in=fi, fade_out=fo,
        )
        return self.tick(t0)

    def sample(self, now: float) -> tuple[float, float] | None:
        """Evaluate active timed/faded envelope at timestamp `now` without writing hardware."""
        if self._envelope is None:
            return None
        result = self._envelope.evaluate(now)
        if result is None:
            self._envelope = None
            return None
        return result

    def tick(self, now: float | None = None) -> bool:
        """Advance timed/faded envelope and write motor state via XInputSetState."""
        t = time.perf_counter() if now is None else float(now)
        if self._envelope is None:
            return True
        levels = self._envelope.evaluate(t)
        if levels is None:
            self._envelope = None
            return self.set_rumble(0.0, 0.0)
        return self.set_rumble(levels[0], levels[1])
