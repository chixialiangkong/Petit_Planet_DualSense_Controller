"""Validated copy-on-write presets. Original bindings and haptics.json stay intact."""
import base64
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import wave

from .betop_kunpeng50 import (
    BETOP_QUICK_PRESETS,
    BETOP_TUNING_LIMITS,
    DEVICE_PRESETS,
    betop_tuning_defaults,
)
from .pxn_p50s import PXN_CONFIG_LIMITS, normalize_vid_pid, pxn_config_defaults
from .feedback_audio import ROOT
from .feedback_device import DEFAULT_XINPUT_START
from .storage_paths import user_data_dir

CONFIG_VERSION = 2
SUPPORTED_VERSIONS = (1, 2)
MODES = ("smart", "audio", "controller", "event", "mixed")
TRACKS = ("Movement", "Interaction", "Impact", "Environment", "Interface", "Trigger")
WAVES = ("sine", "pulse", "noise", "sweep", "wav")
TRIGGERS = ("off", "fixed", "segmented", "ramp", "dynamic", "vibration")
LIMITS = {
    "xinputStart": (0, .40),
    "gain": (0, 1), "left": (0, 1), "right": (0, 1), "sustain": (0, 1),
    "priority": (0, 100), "cooldown": (50, 10000), "hz": (25, 320), "endHz": (25, 320),
    "ms": (30, 3000), "attack": (0, 1000), "decay": (0, 1000), "release": (5, 1000),
    "repeats": (1, 8), "start": (0, 9), "end": (0, 9), "force": (0, 4), "frequency": (1, 100),
    "highPass": (15, 150), "lowPass": (60, 400), "gate": (0, .1),
    "threshold": (.01, .8), "boost": (0, 6), "background": (0, 1), "stepGate": (0, 500),
}


def tune_stock_effects(effects, tracks):
    """Upgrade only factory envelopes. Leave user levels, routes and WAVs alone."""
    fields = ("ms", "hz", "endHz", "left", "right", "attack", "decay", "sustain", "release", "repeats")
    profiles = {
        "JumpTakeoff": ((95, 72, 158, .42, .48, 4, 28, .45, 25, 1),
                        (135, 78, 172, .39, .54, 3, 58, .60, 36, 1)),
        "Landing": ((175, 125, 42, .80, .70, 5, 35, .60, 30, 1),
                    (205, 103, 48, .74, .57, 3, 82, .64, 65, 1)),
        "MiningHit": ((260, 155, 48, .92, 1., 2, 140, .75, 65, 1),
                      (220, 171, 82, .46, .77, 2, 65, .49, 50, 1)),
        "FishingBite": ((240, 132, 58, 1., 1., 2, 145, .84, 55, 1),
                        (380, 118, 62, 1., 1., 2, 96, .94, 74, 2)),
    }
    for key, (old, new) in profiles.items():
        item = effects.get(key, {})
        if item.get("wave") != "sweep" or tuple(item.get(k) for k in fields) != old:
            continue
        item.update(zip(fields, new))
        if key == "FishingBite" and item.get("track") == "Interaction":
            interaction = tracks.get("Interaction", {})
            if interaction.get("enabled", True) and interaction.get("gain", 1):
                item["track"] = "Impact"


def defaults():
    effects = {}
    for file in sorted((ROOT / "assets/haptics").glob("*/*.json")):
        obj = json.loads(file.read_text(encoding="utf8"))
        obj.setdefault("gain", 1.)
        effects[obj["id"]] = obj
    if not effects:
        raise ValueError("触觉素材库缺失")
    tune_stock_effects(effects, {})
    trigger = dict(mode="fixed", force=2, start=2, end=8, frequency=35)
    return dict(version=CONFIG_VERSION, tuning=2, enabled=True, gain=.48, mode="smart",
                autoRecover=True, allowFallback=True, fallbackMenuConfirm=False, firstRunNotice=True,
                pause=True, triggers=False, grips=True, jump=True,
                devicePreset="auto", devicePresets={}, betop=betop_tuning_defaults(),
                pxn=pxn_config_defaults(),
                xinputStart=DEFAULT_XINPUT_START, xinputCurve="auto",
                outputs={key: dict(enabled=True, gain=1.) for key in ("left", "right", "l2", "r2")},
                tracks={name: dict(enabled=True, gain=.8, priority=50) for name in TRACKS},
                dsp=dict(highPass=32, lowPass=210, gate=.00065, threshold=.1, boost=4, background=.022, stepGate=150),
                l2=trigger, r2=dict(mode="vibration", force=3, start=1, end=9, frequency=35), effects=effects)


def output_gain(cfg, side):
    channel = cfg["outputs"][side]
    if not channel["enabled"]:
        return 0.
    if side in ("left", "right"):
        return channel["gain"] if cfg["grips"] else 0.
    track = cfg["tracks"]["Trigger"]
    if not cfg["triggers"] or not track["enabled"] or cfg[side]["mode"] == "off" or not cfg[side]["force"]:
        return 0.
    return channel["gain"] * track["gain"]


def action_gain(cfg, effect):
    if not cfg["jump"] and effect["id"] in ("JumpTakeoff", "Landing"):
        return 0.
    track = cfg["tracks"][effect["track"]]
    return effect["gain"] if effect["enabled"] and track["enabled"] and track["gain"] else 0.


def merge(cfg, patch):
    if not isinstance(patch, dict):
        raise ValueError("配置应为对象")
    for k, v in patch.items():
        if k == "devicePresets":
            if not isinstance(v, dict):
                raise ValueError("参数无效 devicePresets")
            merged_map = dict(cfg["devicePresets"])
            for dk, dv in v.items():
                if not isinstance(dk, str) or not re.fullmatch(r"[a-z0-9:_-]{1,64}", dk):
                    raise ValueError("参数无效 devicePresets")
                if dv is None:
                    merged_map.pop(dk, None)
                    continue
                if dv not in DEVICE_PRESETS:
                    raise ValueError("参数无效 devicePresets")
                merged_map[dk] = dv
            cfg["devicePresets"] = merged_map
            continue
        if k == "customIds" and "intensity" in cfg:
            if not isinstance(v, list) or len(v) > 16:
                raise ValueError("参数无效 customIds")
            cfg["customIds"] = list(dict.fromkeys(normalize_vid_pid(item) for item in v))
            continue
        if k not in cfg:
            raise ValueError("未知配置项 " + k)
        old = cfg[k]
        if isinstance(old, dict):
            merge(old, v)
            continue
        valid = False
        if type(old) is bool:
            valid = type(v) is bool
        elif k in PXN_CONFIG_LIMITS and "customIds" in cfg:
            lo, hi = PXN_CONFIG_LIMITS[k]
            valid = type(v) in (float, int) and lo <= v <= hi
        elif k in BETOP_TUNING_LIMITS and "minStartLeft" in cfg:
            lo, hi = BETOP_TUNING_LIMITS[k]
            is_int_only = k in ("kickMs", "minDurationMs")
            valid = type(v) in ((int,) if is_int_only else (float, int)) and lo <= v <= hi
        elif k == "preset" and "minStartLeft" in cfg:
            valid = v in (*BETOP_QUICK_PRESETS.keys(), "custom")
        elif k == "devicePreset":
            valid = v in DEVICE_PRESETS
        elif k in LIMITS:
            lo, hi = LIMITS[k]
            valid = (type(v) in (float, int) and lo <= v <= hi and
                     (k in ("gain", "left", "right", "sustain", "gate", "threshold", "boost", "background", "xinputStart")
                      or type(v) is int))
        elif k == "xinputCurve":
            valid = v in ("auto", "linear", "boost")
        elif k == "version" and "effects" in cfg:
            valid = type(v) is int and v in SUPPORTED_VERSIONS
        elif k == "mode":
            valid = v in (TRIGGERS if "force" in cfg else MODES)
        elif k == "wave":
            valid = v in WAVES
        elif k == "wav":
            valid = isinstance(v, str) and (not v or re.fullmatch(r"[a-f0-9]{64}", v))
        elif k == "track" and cfg.get("id") == "FishingBite":
            valid = v in ("Interaction", "Impact")
        elif k == "trigger":
            valid = v in ("none", "l2", "r2", "both")
        else:
            valid = type(v) is type(old) and v == old
        if not valid:
            raise ValueError("参数无效 " + k)
        cfg[k] = v
    if "start" in cfg and cfg["start"] > cfg["end"]:
        raise ValueError("扳机起点不能大于终点")
    if "gate" in cfg and (cfg["highPass"] >= cfg["lowPass"] or cfg["gate"] >= cfg["threshold"]):
        raise ValueError("请检查通带和压缩阈值")
    return cfg


def decode_wav(data):
    if len(data) > 1160000:
        raise ValueError("素材超过 3 秒容量")
    try:
        with wave.open(io.BytesIO(data)) as w:
            channels, width, rate, frames = w.getparams()[:4]
            if channels not in (1, 2, 4) or width != 2 or not 8000 <= rate <= 96000 or not 0 < frames <= 3 * rate:
                raise ValueError("需要 3 秒内的 PCM16 WAV，单、双或四声道，8–96 kHz")
            raw = w.readframes(frames)
            if len(raw) != frames * channels * 2:
                raise ValueError("WAV 内容不完整")
    except (wave.Error, EOFError) as exc:
        raise ValueError("WAV 格式无效") from exc
    if channels == 2 and rate == 48000:
        return raw
    # One-time import off the render thread. Quad files use only the last pair.
    from array import array
    src = memoryview(raw).cast("h")
    result = array("h")
    for i in range(round(frames * 48000 / rate)):
        x = min(frames - 1, i * rate / 48000)
        p = int(x)
        for ch in (max(0, channels - 2), channels - 1):
            a = src[p * channels + ch]
            b = src[min(frames - 1, p + 1) * channels + ch]
            result.append(round(a + (b - a) * (x - p)))
    return result.tobytes()


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class Presets:
    def __init__(self, root=None):
        self.root = root or user_data_dir() / "feedback"
        self.file = self.root / "settings.json"
        self.lock = threading.RLock()
        self.error = ""
        self.config = defaults()
        self.samples = {}
        self.is_first_run = not self.file.exists()
        self.migrated_from = None
        self.backup_path = ""
        marker = self.root / "verified.txt"
        self.verified = marker.read_text().strip() if marker.exists() else ""
        if self.file.exists():
            try:
                original = self.file.read_bytes()
                raw = json.loads(original.decode("utf8"))
                if not isinstance(raw, dict):
                    raise ValueError("配置格式无效")
                raw_version = raw.get("version", 1)
                if type(raw_version) is not int or raw_version not in SUPPORTED_VERSIONS:
                    raise ValueError("暂不支持此配置版本")
                if raw_version < CONFIG_VERSION:
                    self.migrated_from = raw_version
                    v2_backup = self.root / "settings.before-v2.0.2.json"
                    if not v2_backup.exists():
                        try:
                            atomic(v2_backup, original)
                        except OSError:
                            pass
                    if v2_backup.exists():
                        self.backup_path = str(v2_backup)
                if "tuning" not in raw:
                    tune_stock_effects(raw.get("effects", {}), raw.get("tracks", {}))
                # Existing saved configs should not be treated as first-run popups.
                raw.setdefault("firstRunNotice", False)
                raw["version"] = CONFIG_VERSION
                self.update(raw, persist=False)
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                self.error = str(exc)

    def verify(self, key):
        atomic(self.root / "verified.txt", key.encode())
        self.verified = key

    def upload(self, encoded):
        raw = decode_wav(base64.b64decode(encoded, validate=True))
        key = hashlib.sha256(raw).hexdigest()
        atomic(self.root / (key + ".pcm"), raw)
        return key

    def update(self, patch, persist=True, reset=False):
        with self.lock:
            if self.error and not reset:
                raise ValueError("旧配置读取失败，请先备份并恢复默认设置")
            cfg = merge(defaults() if reset else deepcopy(self.config), patch)
            cfg["version"] = CONFIG_VERSION
            samples = {}
            for effect in cfg["effects"].values():
                if effect["wave"] == "wav":
                    key = effect["wav"]
                    if not key:
                        raise ValueError("请先导入 WAV")
                    raw = (self.root / (key + ".pcm")).read_bytes()
                    if hashlib.sha256(raw).hexdigest() != key or len(raw) > 576000 or len(raw) % 4:
                        raise ValueError("素材损坏")
                    samples[key] = raw
            if persist:
                if self.error and self.file.exists():
                    corrupt_backup = self.root / "settings.backup.json"
                    atomic(corrupt_backup, self.file.read_bytes())
                    self.backup_path = str(corrupt_backup)
                elif self.file.exists():
                    backup = self.root / "settings.before-controls.json"
                    tuning_backup = self.root / "settings.before-tuning.json"
                    v2_backup = self.root / "settings.before-v2.0.2.json"
                    if not backup.exists() or not tuning_backup.exists() or not v2_backup.exists():
                        original = self.file.read_bytes()
                        try:
                            saved = json.loads(original)
                        except (ValueError, UnicodeDecodeError):
                            saved = {}
                        if isinstance(saved, dict):
                            if "outputs" not in saved and not backup.exists():
                                atomic(backup, original)
                            if "tuning" not in saved and not tuning_backup.exists():
                                atomic(tuning_backup, original)
                            if saved.get("version", 1) < CONFIG_VERSION and not v2_backup.exists():
                                atomic(v2_backup, original)
                                self.backup_path = str(v2_backup)
                # 保持默认起振值时，旧版仍能读取新版保存的设置。
                saved_cfg = dict(cfg)
                if saved_cfg["xinputStart"] == DEFAULT_XINPUT_START:
                    del saved_cfg["xinputStart"]
                if saved_cfg["xinputCurve"] == "auto":
                    del saved_cfg["xinputCurve"]
                atomic(self.file, json.dumps(saved_cfg, ensure_ascii=False, indent=2).encode())
                self.is_first_run = False
            self.samples = samples
            self.config = cfg
            self.error = ""
            return cfg
