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
import time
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

CONFIG_VERSION = 3
SUPPORTED_VERSIONS = (1, 2, 3)
MODES = ("smart", "audio", "controller", "event", "mixed")
TRACKS = ("Movement", "Interaction", "Impact", "Environment", "Interface", "Trigger")
# Footstep is retained for migration of pre-split settings and sample labels only.
MOVEMENT_EFFECTS = ("SlowWalk", "Walk", "Run")
GAIT_EFFECT = {1: "SlowWalk", 2: "Walk", 3: "Run"}
# Retired keys are accepted only to migrate historical settings.
RETIRED = frozenset(("Rain", "WaterSplash"))
# 钓鱼三个阶段是真正独立的动作开关：不受任何逻辑轨道开关/增益影响，也不受
# 自适应扳机开关影响。普通双马达手柄必须能独立获得抛竿/咬钩/拉扯震动。
INDEPENDENT_ACTIONS = ("FishingCast", "FishingBite", "FishingPull")
FISHING_ACTIONS = INDEPENDENT_ACTIONS
WAVES = ("sine", "pulse", "noise", "sweep", "wav")
TRIGGERS = ("off", "fixed", "segmented", "ramp", "dynamic", "vibration")
LIMITS = {
    "xinputStart": (0, .40), "xinputRight": (0, .40),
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


def _split_movement(effects):
    """Create independent slow / normal / run switches from one legacy Footstep preset."""
    base = dict(effects.get("Footstep", {}))
    specs = {
        "SlowWalk": ("慢走", .62, 70, 60, 65, .30, .22, 230),
        "Walk": ("正常走路", 1., 90, 70, 80, .60, .44, 190),
        "Run": ("奔跑", 1.35, 110, 85, 90, .82, .62, 155),
    }
    for key, (name, scale, hz, end_hz, ms, left, right, cooldown) in specs.items():
        eff = dict(base)
        eff.update(id=key, name=name, track="Movement", wave="pulse", hz=hz, endHz=end_hz,
                   ms=ms, left=left, right=right, attack=3, decay=30, sustain=.60,
                   release=20, repeats=1, cooldown=cooldown, priority=base.get("priority", 50),
                   trigger="none", wav="")
        eff["gain"] = max(0., min(1., float(base.get("gain", 1.)) * scale))
        effects[key] = eff


def _extra_effects(effects):
    """Tool input edge and acoustically confirmed cast.

    They never pretend to be confirmed TreeChop / MiningHit / FishingBite outcomes.
    """
    base = effects.get("Footstep", {})
    for key, name, hz, end_hz, ms, left, right, priority in (
        ("ToolSwing", "工具挥动（操作反馈）", 115, 80, 70, .26, .30, 38),
        ("FishingCast", "抛竿", 145, 96, 75, .32, .38, 62),
    ):
        eff = dict(base)
        eff.update(id=key, name=name, track="Interaction" if key == "ToolSwing" else "Impact",
                   wave="pulse", hz=hz, endHz=end_hz, ms=ms, left=left, right=right,
                   attack=4, decay=28, sustain=.35, release=22, repeats=1, wav="",
                   trigger="none", cooldown=220 if key == "ToolSwing" else 320, priority=priority)
        effects[key] = eff


def defaults():
    effects = {}
    for file in sorted((ROOT / "assets/haptics").glob("*/*.json")):
        obj = json.loads(file.read_text(encoding="utf8"))
        if obj["id"] in RETIRED:
            continue
        obj.setdefault("gain", 1.)
        effects[obj["id"]] = obj
    if not effects:
        raise ValueError("触觉素材库缺失")
    tune_stock_effects(effects, {})
    _split_movement(effects)
    _extra_effects(effects)
    trigger = dict(mode="fixed", force=2, start=2, end=8, frequency=35)
    return dict(version=CONFIG_VERSION, tuning=2, enabled=True, gain=.48, mode="smart",
                autoRecover=True, allowFallback=True, fallbackMenuConfirm=False, firstRunNotice=True,
                pause=True, triggers=False, grips=True, jump=True, ambient=False, fishingVision=False,
                xinputSeparate=False, xinputRight=DEFAULT_XINPUT_START, xinputProfiles={},
                devicePreset="auto", devicePresets={}, inputProfiles={}, betop=betop_tuning_defaults(),
                pxn=pxn_config_defaults(),
                xinputStart=DEFAULT_XINPUT_START, xinputCurve="auto",
                outputs={key: dict(enabled=True, gain=1.) for key in ("left", "right", "l2", "r2")},
                tracks={name: dict(enabled=True, gain=.8, priority=50) for name in TRACKS},
                dsp=dict(highPass=32, lowPass=210, gate=.00065, threshold=.1, boost=4, background=0., stepGate=150),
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


def track_gain(cfg, effect):
    """Logical track gain for mixing; independent actions never borrow a track switch."""
    if effect is None or effect["id"] in RETIRED:
        return 0.
    if effect["id"] in INDEPENDENT_ACTIONS:
        return 1.0
    track = cfg["tracks"][effect["track"]]
    return track["gain"] if track["enabled"] else 0.


def action_gain(cfg, effect):
    if effect is None or effect["id"] in RETIRED:
        return 0.
    if not cfg["enabled"] or effect["id"] == "Footstep":
        return 0.
    if not cfg["jump"] and effect["id"] in ("JumpTakeoff", "Landing"):
        return 0.
    if effect["id"] in INDEPENDENT_ACTIONS:
        # Only the action's own switch and the global master switch apply.
        return effect["gain"] if effect["enabled"] else 0.
    return effect["gain"] if effect["enabled"] and track_gain(cfg, effect) else 0.


def movement_gain(cfg, gait: int = 2):
    effect = cfg["effects"].get(GAIT_EFFECT.get(gait))
    return action_gain(cfg, effect) if effect else 0.


def next_gait(previous, actions, rising, moving, magnitude):
    """0 idle, 1 slow, 2 walk, 3 run. Sprint is an edge, never a held modifier."""
    if not moving or magnitude < .24:
        return 0
    if "slow_walk" in actions:
        return 1
    if (previous == 3) != ("sprint" in rising):
        return 3
    return 1 if magnitude < .48 else 2


def migrate_to_v3(raw):
    """Old configs get three explicit movement switches derived from Footstep."""
    if not isinstance(raw, dict):
        return raw
    effects = raw.get("effects")
    if not isinstance(effects, dict):
        return raw
    legacy = effects.get("Footstep") or {}
    enabled = bool(legacy.get("enabled", True))
    gain = float(legacy.get("gain", 1.))
    raw["ambient"] = False
    for key in MOVEMENT_EFFECTS:
        if key in effects:
            continue
        eff = dict(legacy)
        eff["id"] = key
        eff["name"] = {"SlowWalk": "慢走", "Walk": "正常走路", "Run": "奔跑"}[key]
        eff["enabled"] = enabled
        eff["gain"] = max(0., min(1., gain))
        eff.setdefault("track", "Movement")
        eff.setdefault("trigger", "none")
        effects[key] = eff
    # 旧版本把 FishingPull 放在 Trigger 轨道，导致普通双马达手柄的钓鱼拉扯
    # 被「扳机轨道 / 自适应扳机」隐性关闭。迁移到交互轨道，只改逻辑轨道，
    # 完整保留用户明确设置的 enabled / gain / 强度 / 通道静音。
    pull = effects.get("FishingPull")
    if isinstance(pull, dict) and pull.get("track") == "Trigger":
        pull["track"] = "Interaction"
    # New operation cues come from their own factory profiles, never legacy footstep levels.
    return raw


def migrate_action_routes(raw):
    """Idempotent route migration for already-v3 configs (no user levels touched)."""
    if not isinstance(raw, dict):
        return raw
    effects = raw.get("effects")
    if not isinstance(effects, dict):
        return raw
    pull = effects.get("FishingPull")
    if isinstance(pull, dict) and pull.get("track") == "Trigger":
        pull["track"] = "Interaction"
    return raw


def merge(cfg, patch):
    if not isinstance(patch, dict):
        raise ValueError("配置应为对象")
    for k, v in patch.items():
        if k in RETIRED and "Footstep" in cfg:
            # Never load a retired PCM or expose it as a playable action.
            if not isinstance(v, dict) or ("wav" in v and v["wav"] and not re.fullmatch(r"[a-f0-9]{64}", str(v["wav"]))) or v.get("attack", 0) < 0:
                raise ValueError("无效的旧环境素材")
            continue
        if k == "xinputProfiles":
            if not isinstance(v, dict) or len(v) > 128:
                raise ValueError("无效的 XInput 型号配置")
            profiles = dict(cfg[k])
            for name, item in v.items():
                if not re.fullmatch(r"xinput:[a-z0-9:_-]{1,56}", name):
                    raise ValueError("无效的 XInput 型号")
                base = {field:cfg[field] for field in
                        ("xinputStart", "xinputRight", "xinputSeparate", "xinputCurve")}
                if not isinstance(item, dict) or item.keys() != base.keys():
                    raise ValueError("XInput 参数不完整")
                profiles[name] = merge(base, item)
            if len(profiles) > 128:
                raise ValueError("XInput 型号配置过多")
            cfg[k] = profiles
            continue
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
        if k == "inputProfiles":
            # 输入稳定性策略，与震动预设完全独立。仅接受实体设备身份键，
            # 不接受通用 VID/PID 键，避免跨设备串用输入保护。
            if not isinstance(v, dict) or len(v) > 128:
                raise ValueError("参数无效 inputProfiles")
            merged_map = dict(cfg.get("inputProfiles") or {})
            for ik, iv in v.items():
                if not isinstance(ik, str) or not re.fullmatch(r"[a-z0-9:_-]{1,64}", ik):
                    raise ValueError("参数无效 inputProfiles 键")
                if iv is None:
                    merged_map.pop(ik, None)
                    continue
                if iv not in ("generic", "mobapad_chitu"):
                    raise ValueError("参数无效 inputProfiles 值")
                merged_map[ik] = iv
            if sum(not key.startswith("session:") for key in merged_map) > 128:
                raise ValueError("输入配置过多")
            cfg["inputProfiles"] = merged_map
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
                     (k in ("gain", "left", "right", "sustain", "gate", "threshold", "boost", "background", "xinputStart", "xinputRight")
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
        cfg[k] = False if k == "ambient" else 0. if k == "background" else v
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
        self.stock_levels = {k: (v["left"], v["right"]) for k, v in self.config["effects"].items()}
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
                # Older builds accidentally persisted volatile session keys.
                if isinstance(raw.get("inputProfiles"), dict):
                    raw["inputProfiles"] = {k: v for k, v in raw["inputProfiles"].items()
                                            if not k.startswith("session:")}
                raw_version = raw.get("version", 1)
                if type(raw_version) is not int or raw_version not in SUPPORTED_VERSIONS:
                    raise ValueError("暂不支持此配置版本")
                if raw_version < CONFIG_VERSION:
                    self.migrated_from = raw_version
                    backup_name = (
                        "settings.before-v2.0.2.json" if raw_version <= 1
                        else "settings.before-v2.0.6.json"
                    )
                    backup = self.root / backup_name
                    if not backup.exists():
                        try:
                            atomic(backup, original)
                        except OSError:
                            pass
                    if backup.exists():
                        self.backup_path = str(backup)
                if "tuning" not in raw:
                    tune_stock_effects(raw.get("effects", {}), raw.get("tracks", {}))
                if raw_version < 3 or "Footstep" in raw.get("effects", {}):
                    migrate_to_v3(raw)
                migrate_action_routes(raw)
                # Existing saved configs should not be treated as first-run popups.
                raw.setdefault("firstRunNotice", False)
                raw["version"] = CONFIG_VERSION
                self.update(raw, persist=False)
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                self.error = str(exc)
                # Keep original settings.json intact, and fail safe by pausing auto-feedback
                # so a corrupted config never re-enables vibration the user had turned off.
                self.config = defaults()
                self.config["enabled"] = False
                self.config["firstRunNotice"] = False
                self.samples = {}

    def verify(self, key):
        atomic(self.root / "verified.txt", key.encode())
        self.verified = key

    def upload(self, encoded):
        raw = decode_wav(base64.b64decode(encoded, validate=True))
        key = hashlib.sha256(raw).hexdigest()
        atomic(self.root / (key + ".pcm"), raw)
        return key

    def _create_reset_backup(self, original):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        candidate = self.root / f"settings.before-reset-{stamp}.json"
        suffix = 1
        while candidate.exists():
            candidate = self.root / f"settings.before-reset-{stamp}-{suffix}.json"
            suffix += 1
        atomic(candidate, original)
        return candidate

    def update(self, patch, persist=True, reset=False):
        with self.lock:
            if self.error and not reset:
                raise ValueError("旧配置读取失败，请先备份并恢复默认设置")
            cfg = merge(defaults() if reset else deepcopy(self.config), patch)
            cfg["version"] = CONFIG_VERSION
            cfg["pause"] = True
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
                if reset and self.file.exists():
                    try:
                        original = self.file.read_bytes()
                        if self.error:
                            backup_target = self.root / "settings.backup.json"
                            atomic(backup_target, original)
                        else:
                            backup_target = self._create_reset_backup(original)
                        self.backup_path = str(backup_target)
                    except OSError as exc:
                        raise OSError("备份旧配置失败，已中止恢复默认：" + str(exc)) from exc
                elif self.error and self.file.exists():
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
                            saved_version = saved.get("version", 1)
                            if saved_version < CONFIG_VERSION:
                                target = v2_backup if saved_version <= 1 else self.root / "settings.before-v2.0.6.json"
                                if not target.exists():
                                    atomic(target, original)
                                    self.backup_path = str(target)
                # 保持默认起振值时，旧版仍能读取新版保存的设置。
                saved_cfg = dict(cfg)
                saved_cfg.pop("ambient", None)
                saved_cfg["dsp"] = {k: v for k, v in cfg["dsp"].items() if k != "background"}
                saved_cfg["tracks"] = {k: v for k, v in cfg["tracks"].items() if k != "Environment"}
                saved_cfg["devicePresets"] = {k: v for k, v in cfg["devicePresets"].items()
                                              if not k.startswith("session:")}
                saved_cfg["inputProfiles"] = {k: v for k, v in cfg["inputProfiles"].items()
                                              if not k.startswith("session:")}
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
