"""WinMM-only stick identification, neutral checks and per-device calibration."""
from __future__ import annotations

from collections import deque
from hashlib import sha256
from itertools import permutations
import json
import os
from pathlib import Path
from secrets import token_hex
import tempfile
import time

# joystickapi.h: wCaps capability bits, not JOY_RETURN* request bits.
JOYCAPS_HASZ, JOYCAPS_HASR, JOYCAPS_HASU, JOYCAPS_HASV, JOYCAPS_HASPOV = 1, 2, 4, 8, 16
FLAGS = dict(Z=JOYCAPS_HASZ, R=JOYCAPS_HASR, U=JOYCAPS_HASU, V=JOYCAPS_HASV)
AXES = "XYZRUV"
# 连续采样的满偏是正常转向。只有持续满偏且采样长时间中断才要求回中。
EDGE_SAMPLE_GAP = 0.25
EDGE_STALL_SECONDS = 5.0


def ranges_for(caps):
    if caps is None:
        # X/Y are the only standard axes. Never infer optional axes from zeros.
        return {"X": (0, 65535), "Y": (0, 65535)}
    ranges = {}
    for a in AXES:
        if a in FLAGS and not caps.wCaps & FLAGS[a]:
            continue
        lo = getattr(caps, f"w{a}min", 0)
        hi = getattr(caps, f"w{a}max", 0)
        if 0 <= lo < hi <= 65535 and hi - lo >= 15:
            ranges[a] = (lo, hi)
    return ranges


class StickSession:
    def __init__(self, signature, ranges, profile):
        self.signature = signature
        self.key = sha256(repr(signature).encode()).hexdigest()
        self.token = token_hex(12)
        self.ranges = ranges
        self.options = ["".join(p) for p in permutations([a for a in FLAGS if a in ranges], 2)]
        self.history = deque(maxlen=600)
        self.session_key = ""
        self.missed_once = False
        self.configure(profile.get(self.key, {}))

    def configure(self, profile):
        if not isinstance(profile, dict):
            profile = {}
        choice = profile.get("layout")
        self.layout = choice if choice in self.options + ["off"] else "auto"
        auto_pair = next((p for p in ("RU", "ZR", "UV", "ZU", "RV", "ZV") if p in self.options), "")
        self.pair = auto_pair if self.layout == "auto" else self.layout
        if self.layout == "off":
            self.pair = ""
        # Disabling a Z-based stick must not turn its movement into trigger presses.
        self.z_as_trigger = "Z" not in (self.pair or auto_pair)
        if self.layout == "off" and profile.get("stick_z"):
            self.z_as_trigger = False
        self.centers = {}
        centers = profile.get("centers")
        if isinstance(centers, dict):
            for a, (lo, hi) in self.ranges.items():
                value = centers.get(a)
                if type(value) is int and lo + .3*(hi-lo) <= value <= hi - .3*(hi-lo):
                    self.centers[a] = value
        self.history.clear()
        self.left_ready = self.right_ready = self.trigger_ready = False
        self.neutral_frames = 0
        self.frozen = False
        self.anchor = None

    def normalized(self, axis, value):
        lo, hi = self.ranges[axis]
        center = self.centers.get(axis, (lo+hi)/2)
        return (value-center) / (hi-center if value >= center else center-lo)

    def profile(self, op, layout):
        if op == "reset":
            return {}
        if op == "layout" and layout in ["auto", "off", *self.options]:
            return dict(layout=layout, centers=self.centers,
                        stick_z=layout == "off" and not self.z_as_trigger)
        if op != "calibrate":
            raise ValueError("请选择当前设备支持的轴组合")
        now = time.monotonic()
        samples = [raw for stamp, raw in self.history if now - stamp <= .5]
        if len(samples) < 8 or now - self.history[-1][0] > .1 or now - self.history[-len(samples)][0] < .25:
            raise ValueError("请松开摇杆，保持静止半秒后重试")
        centers = {}
        for a in "XY" + self.pair:
            if a not in self.ranges:
                continue
            lo, hi = self.ranges[a]
            values = [r[a] for r in samples]
            center = round(sum(values) / len(values))
            if max(values)-min(values) > .03*(hi-lo) or not .3 <= (center-lo)/(hi-lo) <= .7:
                raise ValueError(f"{a} 轴不稳定或偏离中心过大，请检查轴布局并松开摇杆")
            centers[a] = center
        if not centers:
            raise ValueError("没有可校准的摇杆轴")
        return dict(layout=self.layout, centers=centers,
                    stick_z=self.layout == "off" and not self.z_as_trigger)

    def sample(self, info, now):
        raw = {a: int(getattr(info, f"dw{a}pos", 0)) for a in AXES}
        self.history.append((now, raw))
        values = {a: self.normalized(a, raw[a]) for a, (lo, hi) in self.ranges.items()
                  if lo <= raw[a] <= hi and hasattr(info, f"dw{a}pos")}
        left = right = (0., 0.)
        if "X" in values and "Y" in values:
            xy = values["X"], -values["Y"]
            if max(map(abs, xy)) <= .10:
                self.left_ready = True
            if self.left_ready:
                left = xy
        else:
            self.left_ready = False

        if not self.pair or not all(a in values for a in self.pair):
            self.neutral_frames = 0
            self.right_ready = False
            self.anchor = None
        else:
            rx, ry = values[self.pair[0]], -values[self.pair[1]]
            magnitude = max(abs(rx), abs(ry))
            self.neutral_frames = min(3, self.neutral_frames + 1) if magnitude <= .08 else 0
            if self.neutral_frames >= 3:
                self.right_ready = True
                self.frozen = False
            if not self.right_ready or magnitude < .98:
                self.anchor = None
            elif (self.anchor is None or now - self.history[-2][0] <= EDGE_SAMPLE_GAP
                  or max(abs(rx-self.anchor[0]), abs(ry-self.anchor[1])) > .01):
                self.anchor = rx, ry, now
            elif now - self.anchor[2] >= EDGE_STALL_SECONDS:
                self.frozen = True
                self.right_ready = False
            if self.right_ready:
                right = rx, ry

        lt = 0.
        if "Z" in values and self.z_as_trigger:
            lo, hi = self.ranges["Z"]
            trigger = (raw["Z"]-lo)/(hi-lo)
            if trigger <= .1:
                self.trigger_ready = True
            if self.trigger_ready:
                lt = trigger
        if self.frozen:
            reason = "采样中断后右摇杆仍满偏，已暂停鼠标。请松开摇杆回中"
        elif self.layout == "off":
            reason = "已禁用右摇杆"
        elif not self.pair:
            reason = "未确认两根右摇杆轴，已停用鼠标。请检查驱动或切换 XInput"
        elif not self.right_ready:
            reason = "等待右摇杆回中，请检查轴布局或校准"
        else:
            reason = "右摇杆已就绪"
        if not self.left_ready:
            reason += " · 左摇杆未回中或轴不可用"
        diag = dict(raw=raw, ranges=self.ranges, centers=self.centers, layout=self.layout,
                    pair=self.pair, options=self.options, token=self.token, status=reason,
                    leftReady=self.left_ready, rightReady=self.right_ready, frozen=self.frozen)
        return left, right, lt, diag


class WinMMAxes:
    def __init__(self):
        self.sessions = {}
        self.profiles = {}
        self.path = None

    def load(self, path: Path):
        self.path = path
        try:
            profiles = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(profiles, dict):
                self.profiles = profiles
        except (OSError, ValueError):
            pass

    def update(self, index, token, op, layout):
        session = self.sessions.get(index)
        if not session or token != session.token:
            raise ValueError("设备已变化，请等待数据刷新")
        profile = session.profile(op, layout)
        profiles = self.profiles.copy()
        if profile:
            profiles[session.key] = profile
        else:
            profiles.pop(session.key, None)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
                tmp = Path(f.name)
            try:
                tmp.write_text(json.dumps(profiles), encoding="utf-8")
                os.replace(tmp, self.path)
            finally:
                tmp.unlink(missing_ok=True)
        self.profiles = profiles
        session.configure(profile)

    def missed(self, index, device):
        session = self.sessions.get(index)
        if (session and not session.missed_once and session.session_key
                and session.session_key == getattr(device, "session_key", "")):
            session.missed_once = True
        else:
            self.sessions.pop(index, None)

    def read(self, index, device, caps, info):
        ranges = ranges_for(caps)
        signature = (index, getattr(device, "usb_id", ""), getattr(caps, "szPname", ""),
                     getattr(caps, "wMid", None), getattr(caps, "wPid", None),
                     getattr(caps, "wCaps", None), tuple(ranges.items()))
        session = self.sessions.get(index)
        now = time.monotonic()
        key = getattr(device, "session_key", "")
        if (session is None or session.signature != signature or session.session_key != key
                or (session.missed_once and (not session.history
                    or not 0 <= now - session.history[-1][0] <= .025))):
            session = self.sessions[index] = StickSession(signature, ranges, self.profiles)
            session.session_key = key
        session.missed_once = False
        return session.sample(info, now)
