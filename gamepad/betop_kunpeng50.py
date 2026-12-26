"""Dedicated BETOP Kunpeng 50 (北通鲲鹏 50) profile, ERM motor shaper, and action tuning.

Hardware facts verified from official BETOP manuals, Linux kernel xpad patches, and
Microsoft XInput specification:
- Vendor ID: 0x20BC (BETOP / ShenZhen ShanWan)
- Verified Kunpeng 50 PIDs in XUSB/PC mode: 0x5134 (BTP-KP50B), 0x514A (BTP-KP50C)
- PC Wired (USB) and 2.4GHz Receiver use standard Windows XInput (XInputSetState):
  wLeftMotorSpeed (low-frequency) + wRightMotorSpeed (high-frequency), 0..65535.
- Standard Windows XInput does NOT expose independent trigger motors (adaptive triggers
  remain disabled on XInput).
- Generic Windows names ("Xbox 360 Controller", "Xbox Wireless Controller") are NEVER
  auto-classified as Kunpeng 50; users can explicitly select the "北通鲲鹏 50" preset and
  persist it per device.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import re

from .mobapad_chitu import CHITU_PID, is_mobapad_chitu
from .pxn_p50s import PXN_P50S_ID, match_pxn_p50s

BETOP_VID = 0x20BC
BETOP_KUNPENG50_ID = "betop_kunpeng_50"
BETOP_KUNPENG50_DISPLAY = "北通鲲鹏 50"

# Verified Kunpeng 50 PIDs only (do not fabricate unverified PIDs).
BETOP_KUNPENG50_PIDS: dict[int, str] = {
    0x5134: "北通鲲鹏 50 (BTP-KP50B)",
    0x514A: "北通鲲鹏 50 (BTP-KP50C)",
}

# Compact lowercase alphanumeric tokens that unambiguously identify Kunpeng 50.
_KP50_NAME_TOKENS = (
    "kunpeng50",
    "鲲鹏50",
    "btpkp50",
    "kp50a",
    "kp50b",
    "kp50c",
    "kp50d",
    "kp50e",
    "kp50",
)

DEVICE_PRESETS = (
    "auto", "generic_xinput", BETOP_KUNPENG50_ID, PXN_P50S_ID,
    "dualsense", "switch_pro", "mobapad_chitu",
)

CALIBRATION_STEPS = (0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40)

# Initial recommended presets for BETOP Kunpeng 50 (marked for physical hardware tuning).
BETOP_QUICK_PRESETS: dict[str, dict] = {
    "soft": {
        "globalGain": 0.62,
        "leftGain": 1.0,
        "rightGain": 1.0,
        "minStartLeft": 0.16,
        "minStartRight": 0.16,
        "kickBoost": 0.24,
        "kickMs": 28,
        "minDurationMs": 55,
        "gamma": 0.85,
        "maxOutput": 0.80,
    },
    "balanced": {
        "globalGain": 0.80,
        "leftGain": 1.0,
        "rightGain": 1.0,
        "minStartLeft": 0.18,
        "minStartRight": 0.18,
        "kickBoost": 0.30,
        "kickMs": 35,
        "minDurationMs": 60,
        "gamma": 0.75,
        "maxOutput": 1.0,
    },
    "strong": {
        "globalGain": 0.95,
        "leftGain": 1.0,
        "rightGain": 1.0,
        "minStartLeft": 0.22,
        "minStartRight": 0.22,
        "kickBoost": 0.36,
        "kickMs": 42,
        "minDurationMs": 70,
        "gamma": 0.65,
        "maxOutput": 1.0,
    },
    "immersive": {
        "globalGain": 0.88,
        "leftGain": 1.0,
        "rightGain": 1.0,
        "minStartLeft": 0.20,
        "minStartRight": 0.20,
        "kickBoost": 0.32,
        "kickMs": 38,
        "minDurationMs": 65,
        "gamma": 0.70,
        "maxOutput": 1.0,
    },
}

BETOP_TUNING_LIMITS = {
    "globalGain": (0.0, 1.0),
    "leftGain": (0.0, 1.0),
    "rightGain": (0.0, 1.0),
    "minStartLeft": (0.0, 0.45),
    "minStartRight": (0.0, 0.45),
    "kickBoost": (0.0, 0.60),
    "kickMs": (0, 120),
    "minDurationMs": (0, 180),
    "gamma": (0.35, 1.50),
    "maxOutput": (0.0, 1.0),
    "noiseFloor": (0.005, 0.08),
}


def betop_tuning_defaults() -> dict:
    """Return initial BETOP Kunpeng 50 ERM tuning parameters (unverified starter preset)."""
    base = dict(BETOP_QUICK_PRESETS["balanced"])
    base["preset"] = "balanced"
    base["noiseFloor"] = 0.015
    return base


def _compact(text: str) -> str:
    return "".join(ch for ch in (text or "").casefold() if ch.isalnum())


def is_betop_kunpeng50(vid: int = 0, pid: int = 0, product_name: str = "") -> bool:
    """Return True only when VID/PID or explicit product name reliably identifies Kunpeng 50.

    Generic Xbox names ("Xbox 360 Controller", "Xbox Wireless Controller") NEVER match.
    """
    vid_i = int(vid or 0)
    pid_i = int(pid or 0)
    if vid_i == BETOP_VID and pid_i in BETOP_KUNPENG50_PIDS:
        return True
    compact = _compact(product_name)
    if not compact:
        return False
    return any(tok in compact for tok in _KP50_NAME_TOKENS)


def legacy_device_profile_key(device=None, reader=None) -> str:
    """旧版通用键，仅用于读取历史配置，不用于新设备写入。"""
    if device is None and reader is None:
        return ""
    vid = int(getattr(device, "vid", 0) or getattr(reader, "vid", 0) or 0)
    pid = int(getattr(device, "pid", 0) or getattr(reader, "pid", 0) or 0)
    transport = str(getattr(device, "transport", "") or getattr(reader, "transport", "") or "")
    raw_kind = str(getattr(reader, "feedback_kind", "") or transport or "unknown").casefold()
    kind = re.sub(r"[^a-z0-9_-]+", "", raw_kind)[:16] or "unknown"
    return f"{kind}:{vid:04x}:{pid:04x}" if vid and pid else f"{kind}:slot{int(getattr(device, 'index', 0) or 0)}"


_BRAND_TOKENS = ("mobapad", "chitu", "flydigi", "betop", "kunpeng", "pxn",
                 "gamesir", "8bitdo", "guli", "dualsense", "dualsense_bt",
                 "switch_pro", "switch2_pro", "xbox")


def device_profile_key(device=None, reader=None) -> str:
    """Stable, privacy-safe key that does not collide on generic Xbox VID/PID.

    Identity evidence is limited to a brand token from the product name or a
    one-way digest of an existing local identity; raw serial/path is never
    stored. Without such evidence the legacy generic key is kept for migration.
    """
    if device is None and reader is None:
        return ""
    vid = int(getattr(device, "vid", 0) or getattr(reader, "vid", 0) or 0)
    pid = int(getattr(device, "pid", 0) or getattr(reader, "pid", 0) or 0)
    transport = str(getattr(device, "transport", "") or getattr(reader, "transport", "") or "")
    raw_kind = str(getattr(reader, "feedback_kind", "") or transport or "unknown").casefold()
    kind = re.sub(r"[^a-z0-9_-]+", "", raw_kind)[:16] or "unknown"
    legacy = legacy_device_profile_key(device, reader)
    raw_name = str(
        getattr(device, "name", "")
        or getattr(reader, "feedback_name", "")
        or getattr(reader, "name", "")
        or ""
    ).casefold()
    # XInput 的 "xinput:0" 只是本次连接的槽位路由，不是实体身份。若把它
    # 哈希后当作身份，同槽轮换的不同品牌会继承彼此的校准参数。
    def stable_identity(value) -> str:
        text = str(value or "")
        return "" if re.fullmatch(r"xinput:\d+", text, flags=re.IGNORECASE) else text

    serial = str(getattr(device, "serial", "") or "")
    identity = serial or stable_identity(getattr(device, "path", "")) \
        or stable_identity(getattr(reader, "path", ""))
    evidence = ""
    if identity:
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
        evidence = "id_" + digest
    else:
        token = next((t for t in _BRAND_TOKENS if t in raw_name), "")
        if token and not (token == "xbox" and raw_name.strip() == "xbox 360 controller"):
            evidence = token
    # 中文商品名（飞智八爪鱼、盖世小鸡等）不含品牌 token，但仍然是稳定的
    # 实体证据；只有在完全没有名称与路径时才回退到通用 VID/PID 键。
    raw_name_for_evidence = str(
        getattr(device, "name", "")
        or getattr(reader, "feedback_name", "")
        or getattr(reader, "name", "")
        or ""
    ).strip().casefold()
    # "Xbox 360 Controller" 是历史通用键，保留旧键兼容既有配置。
    if (not evidence and raw_name_for_evidence
            and raw_name_for_evidence not in (
                "xinput", "controller", "gamepad", "手柄", "xbox 360 controller")):
        evidence = "name_" + hashlib.sha256(
            raw_name_for_evidence.encode("utf-8")).hexdigest()[:12]
    if evidence and vid and pid:
        return f"{legacy}:{evidence}"[:64]
    if not evidence and vid and pid:
        return legacy  # 无可区分证据时保持旧键，兼容历史配置
    if evidence and not vid:
        return f"{legacy}:{evidence}"[:64]
    raw_name = str(
        getattr(device, "name", "")
        or getattr(reader, "feedback_name", "")
        or getattr(reader, "name", "")
        or ""
    )
    name = _compact(raw_name)
    slot = getattr(device, "index", None)
    if slot is None:
        slot = getattr(reader, "index", 0)
    if name:
        if name.isascii() and re.fullmatch(r"[a-z0-9]+", name):
            return f"{kind}:{name[:32]}"
        ascii_part = "".join(ch for ch in name if ch.isascii() and ch.isalnum())[:16]
        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
        slug = f"{ascii_part}_{digest}" if ascii_part else f"name_{digest}"
        return f"{kind}:{slug}"[:64]
    return f"{kind}:slot{int(slot or 0)}"


def chitu_profile_key(device):
    """Do not bind a trigger override to a shared Xbox VID/PID or a reusable slot."""
    if device is None:
        return ""
    identity = getattr(device, "serial", "") or getattr(device, "path", "") or getattr(device, "session_key", "")
    if not identity:
        return ""
    fields = (getattr(device, "vid", 0), getattr(device, "pid", 0), getattr(device, "name", ""), identity)
    prefix = "chitu:" if getattr(device, "serial", "") or getattr(device, "path", "") else "session:"
    return prefix + hashlib.sha256(repr(fields).casefold().encode()).hexdigest()[:24]


# --- 输入稳定性策略：与震动渲染预设完全独立 ---------------------------------
# 输入保护只回答一个问题：这个实体设备是否需要魔派赤兔专用扳机防抖。
# 它绝不读取“震动预设”相关配置（devicePreset / devicePresets / xinputProfiles），
# 因此保存震动设置、继承旧北通/Xbox 震动配置都不可能改变 LT/RT 输入行为。
INPUT_PROFILE_KEY = "inputProfiles"          # 新版：用户显式指定的输入覆盖项
LEGACY_INPUT_PROFILE_KEY = "deviceInputProfiles"  # 迁移来源（若历史版本曾使用）


def resolve_input_profile(cfg: dict, *, device=None, reader=None) -> tuple[str, str]:
    """Resolve the *input stability* profile independently of vibration presets.

    Priority (highest first):
      1. An explicit input override bound to this exact physical device identity.
      2. Reliable 赤兔 identity from the product name (never from generic VID/PID).
      3. Generic input policy.

    Vibration configuration (``devicePreset`` / ``devicePresets`` /
    ``xinputProfiles``) is deliberately never consulted here. This guarantees
    that changing vibration strength, preset or grip switches can never enable
    or disable 赤兔 LT/RT release protection.
    """
    # 1a) 当前会话中用户对手柄的明确手动选择（会话级，断开重连自然清除）。
    #     这是用户“当前连接会话中的明确手动选择”，优先级高于自动识别。
    session_override = getattr(device, "input_profile_override", None)
    if session_override == CHITU_PID:
        return CHITU_PID, "manual"
    if session_override == "generic":
        return "generic", "manual"

    # 1b) Explicit per-physical-device input override only. 需要稳定实体身份，
    #    不接受通用 VID/PID 键，否则其他 Xbox 手柄会串用赤兔保护。
    key = chitu_profile_key(device)
    overrides = cfg.get(INPUT_PROFILE_KEY) or {}
    if key:
        explicit = overrides.get(key)
        if explicit == "generic":
            return "generic", "manual"
        if explicit == CHITU_PID:
            return CHITU_PID, "manual"

    # 2) Reliable 赤兔 identity from product name. 通用 045E:028E 不参与判定。
    name = str(
        getattr(device, "name", "")
        or getattr(reader, "feedback_name", "")
        or getattr(reader, "name", "")
        or ""
    )
    if is_mobapad_chitu(name):
        return CHITU_PID, "auto"

    # 3) Generic input policy.
    return "generic", "auto"


def resolve_device_preset(cfg: dict, *, device=None, reader=None) -> tuple[str, str]:
    """Determine the active device preset ID and its source ('manual' | 'auto').

    Priority:
    1. Per-device saved manual preset in cfg['devicePresets'][key] (if not 'auto')
    2. Global cfg['devicePreset'] (if explicitly set and not 'auto')
    3. Auto-detection from VID/PID/name/kind
    """
    dev_key = device_profile_key(device, reader)
    legacy_key = legacy_device_profile_key(device, reader)
    presets = cfg.get("devicePresets") or {}
    scoped = presets.get(chitu_profile_key(device))
    if scoped in DEVICE_PRESETS and scoped != "auto":
        return scoped, "manual"
    per_device = presets.get(dev_key)
    # 旧配置兼容：只有用户没有对当前设备键显式选择 auto 时才沿用旧通用键。
    # 明确选择 auto 后立即按真实身份重新识别，不受历史通用配置影响。
    if (scoped is None and per_device != "auto" and legacy_key != dev_key
            and per_device in (None,)):
        legacy_preset = presets.get(legacy_key)
        if legacy_preset in DEVICE_PRESETS and legacy_preset not in ("auto", CHITU_PID):
            per_device = legacy_preset
    if scoped != "auto" and per_device in DEVICE_PRESETS and per_device not in ("auto", CHITU_PID):
        return per_device, "manual"
    global_preset = cfg.get("devicePreset", "auto")
    if scoped != "auto" and global_preset in DEVICE_PRESETS and global_preset not in ("auto", CHITU_PID):
        return global_preset, "manual"

    vid = int(getattr(device, "vid", 0) or getattr(reader, "vid", 0) or 0)
    pid = int(getattr(device, "pid", 0) or getattr(reader, "pid", 0) or 0)
    name = str(getattr(device, "name", "") or getattr(reader, "feedback_name", "") or getattr(reader, "name", "") or "")
    if is_betop_kunpeng50(vid, pid, name):
        return BETOP_KUNPENG50_ID, "auto"
    if is_mobapad_chitu(name, vid, pid):
        return CHITU_PID, "auto"
    pxn_custom = (cfg.get("pxn") or {}).get("customIds") or ()
    if match_pxn_p50s(vid, pid, name, custom_ids=pxn_custom):
        return PXN_P50S_ID, "auto"
    kind = str(getattr(reader, "feedback_kind", "") or "")
    if kind in ("dualsense", "dualsense_bt"):
        return "dualsense", "auto"
    if kind in ("switch_pro", "switch2_pro"):
        return "switch_pro", "auto"
    return "generic_xinput", "auto"


# Dedicated dual-motor action profiles for BETOP Kunpeng 50 (relative target levels).
# Designed for asymmetric ERM motors: distinct intensity, duration, L/R balance, and rhythm.
BETOP_ACTION_PROFILES: dict[str, dict] = {
    "FootstepSlow": {
        "id": "Footstep", "name": "慢走", "track": "Movement", "wave": "pulse",
        "hz": 72, "endHz": 60, "ms": 65, "left": 0.20, "right": 0.15,
        "attack": 3, "decay": 26, "sustain": 0.55, "release": 18, "repeats": 1, "priority": 45, "cooldown": 220,
    },
    "Footstep": {
        "id": "Footstep", "name": "正常走路", "track": "Movement", "wave": "pulse",
        "hz": 90, "endHz": 70, "ms": 80, "left": 0.30, "right": 0.22,
        "attack": 3, "decay": 30, "sustain": 0.62, "release": 20, "repeats": 1, "priority": 50, "cooldown": 190,
    },
    "FootstepSprint": {
        "id": "Footstep", "name": "奔跑", "track": "Movement", "wave": "pulse",
        "hz": 110, "endHz": 85, "ms": 95, "left": 0.40, "right": 0.30,
        "attack": 2, "decay": 35, "sustain": 0.68, "release": 22, "repeats": 1, "priority": 52, "cooldown": 160,
    },
    "JumpTakeoff": {
        "id": "JumpTakeoff", "name": "起跳", "track": "Impact", "wave": "sweep",
        "hz": 85, "endHz": 170, "ms": 100, "left": 0.30, "right": 0.45,
        "attack": 3, "decay": 40, "sustain": 0.60, "release": 24, "repeats": 1, "priority": 65, "cooldown": 320,
    },
    "Vault": {
        "id": "JumpTakeoff", "name": "翻越", "track": "Impact", "wave": "sweep",
        "hz": 90, "endHz": 165, "ms": 130, "left": 0.40, "right": 0.55,
        "attack": 3, "decay": 50, "sustain": 0.62, "release": 28, "repeats": 1, "priority": 68, "cooldown": 320,
    },
    "Landing": {
        "id": "Landing", "name": "落地", "track": "Impact", "wave": "sweep",
        "hz": 115, "endHz": 48, "ms": 180, "left": 0.65, "right": 0.45,
        "attack": 2, "decay": 72, "sustain": 0.68, "release": 45, "repeats": 1, "priority": 82, "cooldown": 190,
    },
    "TreeChop": {
        "id": "TreeChop", "name": "砍树命中", "track": "Impact", "wave": "sweep",
        "hz": 120, "endHz": 52, "ms": 280, "left": 0.85, "right": 0.75,
        "attack": 2, "decay": 110, "sustain": 0.72, "release": 60, "repeats": 1, "priority": 85, "cooldown": 400,
    },
    "MiningHit": {
        "id": "MiningHit", "name": "采矿命中", "track": "Impact", "wave": "sweep",
        "hz": 175, "endHz": 85, "ms": 200, "left": 0.65, "right": 0.90,
        "attack": 2, "decay": 70, "sustain": 0.64, "release": 45, "repeats": 1, "priority": 85, "cooldown": 380,
    },
    "ItemPickup": {
        "id": "ItemPickup", "name": "拾取物品", "track": "Interaction", "wave": "sine",
        "hz": 165, "endHz": 120, "ms": 70, "left": 0.20, "right": 0.30,
        "attack": 3, "decay": 28, "sustain": 0.55, "release": 18, "repeats": 1, "priority": 50, "cooldown": 180,
    },
    "FishingCast": {
        "id": "FishingCast", "name": "抛竿", "track": "Interaction", "wave": "sweep",
        "hz": 100, "endHz": 150, "ms": 100, "left": 0.30, "right": 0.40,
        "attack": 3, "decay": 40, "sustain": 0.55, "release": 25, "repeats": 1, "priority": 58, "cooldown": 450,
    },
    # FishingBite: 150ms first heavy hit + 70ms pause + 160ms second heavy hit = 380ms dual-hit!
    "FishingBite": {
        "id": "FishingBite", "name": "鱼上钩", "track": "Impact", "wave": "sweep",
        "hz": 118, "endHz": 62, "ms": 380, "left": 1.00, "right": 1.00,
        "attack": 2, "decay": 96, "sustain": 0.95, "release": 30, "repeats": 2, "priority": 98, "cooldown": 1200,
    },
    "FishingPull": {
        "id": "FishingPull", "name": "收线", "track": "Interaction", "wave": "sweep",
        "hz": 86, "endHz": 118, "ms": 510, "left": 0.40, "right": 0.55,
        "attack": 4, "decay": 40, "sustain": 0.68, "release": 25, "repeats": 3, "priority": 62, "cooldown": 750,
    },
    "UIConfirm": {
        "id": "UIConfirm", "name": "菜单确认", "track": "Interface", "wave": "sine",
        "hz": 145, "endHz": 110, "ms": 60, "left": 0.15, "right": 0.20,
        "attack": 3, "decay": 24, "sustain": 0.50, "release": 15, "repeats": 1, "priority": 40, "cooldown": 160,
    },
}


def betop_effect_for(base_effect: dict, *, variant: str = "", stock=None) -> dict:
    """Merge BETOP Kunpeng 50 ERM tuning onto an effect while preserving user enabled/gain/track."""
    key = variant or base_effect.get("id", "")
    override = BETOP_ACTION_PROFILES.get(key)
    if override is None:
        return dict(base_effect)
    merged = deepcopy(base_effect)
    # Preserve user's enabled toggle, action gain slider, track assignment, and WAV if customized.
    if merged.get("wave") == "wav":
        return merged
    for field in ("wave", "hz", "endHz", "ms", "left", "right", "attack", "decay", "sustain", "release", "repeats"):
        merged[field] = override[field]
    # Apply each channel's edit relative to the factory baseline, once.
    for side, base in zip(("left", "right"), stock or (1., 1.)):
        value = base_effect.get(side, base)
        if not value:
            merged[side] = 0.
        elif base and value != base:
            merged[side] = min(1., merged[side] * value / base)
    merged["trigger"] = "none"  # XInput does not support DualSense adaptive triggers.
    return merged


def betop_preview_effect(action_key: str, cfg: dict) -> dict:
    """Build a preview effect for any of the 12 dedicated BETOP Kunpeng 50 preview buttons."""
    profile = BETOP_ACTION_PROFILES.get(action_key)
    if profile is None:
        raise ValueError("未知的北通试听动作：" + str(action_key))
    base_id = {"FootstepSlow": "SlowWalk", "Footstep": "Walk", "FootstepSprint": "Run"}.get(action_key, profile["id"])
    base = cfg.get("effects", {}).get(base_id) or cfg["effects"]["UIConfirm"]
    eff = dict(base)
    eff.update(profile)
    eff["id"] = "betop-preview-" + action_key
    eff["wav"] = ""
    eff["trigger"] = "none"
    eff["gain"] = float(base.get("gain", 1.0)) if base_id in cfg.get("effects", {}) else 1.0
    return eff


@dataclass
class _MotorChannelState:
    active: bool = False
    kick_until: float = 0.0
    hold_until: float = 0.0
    hold_level: float = 0.0
    smoothed: float = 0.0


class BetopMotorShaper:
    """Stateful ERM motor shaper for BETOP Kunpeng 50 (single-writer, zero extra threads).

    Guarantees:
    - Strict 0 input (or below noiseFloor) -> strict 0 output (never adds startup floor to silence).
    - Short-pulse startup kick boost (kickBoost for kickMs on 0 -> >0 edge).
    - Minimum effective duration (minDurationMs) held smoothly on normal pulse tail,
      immediately cancelled on reset() (emergency stop, unfocus, disconnect, exit).
    - Gamma curve + independent L/R motor gains + final maxOutput cap.
    """

    MIXER_MAX = 0.45

    def __init__(self) -> None:
        self._left = _MotorChannelState()
        self._right = _MotorChannelState()

    def reset(self) -> None:
        """Immediately cancel any active kick or minimum-duration hold."""
        self._left = _MotorChannelState()
        self._right = _MotorChannelState()

    def _shape_channel(
        self,
        ch: _MotorChannelState,
        raw: float,
        now: float,
        *,
        global_gain: float,
        side_gain: float,
        min_start: float,
        kick_boost: float,
        kick_ms: int,
        min_duration_ms: int,
        gamma: float,
        max_output: float,
        noise_floor: float,
        allow_hold: bool,
    ) -> float:
        max_out = max(0.0, min(1.0, float(max_output)))
        g_gain = max(0.0, min(1.0, float(global_gain)))
        s_gain = max(0.0, min(1.0, float(side_gain)))
        if max_out <= 0.0 or g_gain <= 0.0 or s_gain <= 0.0:
            ch.active = False
            ch.kick_until = 0.0
            ch.hold_until = 0.0
            ch.hold_level = 0.0
            ch.smoothed = 0.0
            return 0.0

        val = max(0.0, float(raw))
        floor = max(0.005, float(noise_floor))
        if val < floor:
            # Below deadzone: only maintain an already-started minimum effective pulse if allowed.
            if allow_hold and ch.active and now < ch.hold_until and ch.hold_level > 0.0:
                held = min(max_out, ch.hold_level)
                if now < ch.kick_until and kick_boost > 0.0:
                    held = min(max_out, max(held, kick_boost))
                return held
            ch.active = False
            ch.kick_until = 0.0
            ch.hold_until = 0.0
            ch.hold_level = 0.0
            ch.smoothed = 0.0
            return 0.0

        # Normalize against mixer max, apply user global & side gain, then nonlinear gamma curve.
        norm = min(1.0, (val / self.MIXER_MAX) * g_gain * s_gain)
        if norm <= 0.0:
            ch.active = False
            ch.smoothed = 0.0
            return 0.0
        curved = norm ** max(0.35, min(1.50, float(gamma)))
        m_start = min(max_out, max(0.0, min(0.45, float(min_start))))
        out = m_start + (max_out - m_start) * curved
        out = min(max_out, max(0.0, out))

        if not ch.active:
            ch.active = True
            ch.kick_until = now + max(0, int(kick_ms)) / 1000.0
            ch.hold_until = now + max(0, int(min_duration_ms)) / 1000.0
            ch.hold_level = out
            ch.smoothed = out
        else:
            # Gentle continuous smoothing (fast attack, smooth release) to prevent jitter.
            alpha = 0.75 if out >= ch.smoothed else 0.55
            ch.smoothed = ch.smoothed + alpha * (out - ch.smoothed)
            out = min(max_out, ch.smoothed)
            ch.hold_level = max(ch.hold_level * 0.85, out)

        if kick_boost > 0.0 and now < ch.kick_until:
            out = min(max_out, max(out, float(kick_boost)))
        return min(max_out, max(0.0, out))

    def shape(
        self,
        left_raw: float,
        right_raw: float,
        now: float,
        tuning: dict,
        *,
        allow_hold: bool = True,
    ) -> tuple[float, float]:
        """Map mixer [0..0.45] L/R amplitudes into XInput [0.0..1.0] motor speeds."""
        global_gain = float(tuning.get("globalGain", 0.80))
        left_gain = float(tuning.get("leftGain", 1.0))
        right_gain = float(tuning.get("rightGain", 1.0))
        min_l = float(tuning.get("minStartLeft", 0.18))
        min_r = float(tuning.get("minStartRight", 0.18))
        kick_boost = float(tuning.get("kickBoost", 0.30))
        kick_ms = int(tuning.get("kickMs", 35))
        min_dur_ms = int(tuning.get("minDurationMs", 60))
        gamma = float(tuning.get("gamma", 0.75))
        max_out = float(tuning.get("maxOutput", 1.0))
        noise_floor = float(tuning.get("noiseFloor", 0.015))

        out_l = self._shape_channel(
            self._left, left_raw, now,
            global_gain=global_gain, side_gain=left_gain, min_start=min_l,
            kick_boost=kick_boost, kick_ms=kick_ms, min_duration_ms=min_dur_ms,
            gamma=gamma, max_output=max_out, noise_floor=noise_floor, allow_hold=allow_hold,
        )
        out_r = self._shape_channel(
            self._right, right_raw, now,
            global_gain=global_gain, side_gain=right_gain, min_start=min_r,
            kick_boost=kick_boost, kick_ms=kick_ms, min_duration_ms=min_dur_ms,
            gamma=gamma, max_output=max_out, noise_floor=noise_floor, allow_hold=allow_hold,
        )
        return out_l, out_r


def shape_fishing_bite_dual_hit(elapsed_s: float) -> float:
    """Exact BETOP Kunpeng 50 FishingBite dual-hit envelope:
    0..150 ms: first heavy hit (1.0)
    150..220 ms: clean 70 ms pause (0.0)
    220..380 ms: second heavy hit (1.0)
    >= 380 ms: immediate 0.0
    """
    if elapsed_s < 0.0:
        return 0.0
    if elapsed_s < 0.150:
        return 1.0
    if elapsed_s < 0.220:
        return 0.0
    if elapsed_s < 0.380:
        return 1.0
    return 0.0
