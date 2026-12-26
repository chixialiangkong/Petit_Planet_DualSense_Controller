"""Device-specific tuning context resolution and output motor shaping."""
from __future__ import annotations

from dataclasses import dataclass

from .betop_kunpeng50 import (
    BETOP_KUNPENG50_ID,
    betop_effect_for,
    device_profile_key,
    legacy_device_profile_key,
    resolve_device_preset,
    shape_fishing_bite_dual_hit,
)
from .feedback_config import action_gain, output_gain
from .feedback_device import OFF, Output, describe_reader_capabilities
from .feedback_driver_state import (
    GRIP_DEVICES,
    reader_hd,
    reader_kind,
    reader_name,
    reader_triggers,
)
from .feedback_render import switch_output, xbox_output
from .pxn_p50s import PXN_P50S_ID


@dataclass(frozen=True)
class DeviceTuningContext:
    supports_hd: bool
    supports_triggers: bool
    device_kind: str
    device_name: str
    caps: object
    dev_key: str
    active_preset: str
    preset_source: str
    betop_active: bool
    pxn_active: bool
    boost: bool
    session: str = ""
    legacy_dev_key: str = ""
    # 一次性解析的完整有效 XInput 配置：起振/停止/增益/曲线/回退来源全部统一，
    # 前端显示、诊断、渲染与最终输出都读取同一份结果（问题8.2）。
    xinput_profile: dict | None = None
    xinput_profile_source: str = ""


DUALSENSE_USB_MOTOR_PROFILE = {
    "noise_floor": .012,
    "start_threshold": .032,
    "stop_threshold": .016,
    "idle_reset": .30,
}
DUALSENSE_BT_MOTOR_PROFILE = {
    "noise_floor": .018,
    "start_threshold": .040,
    "stop_threshold": .022,
    "idle_reset": .45,
}


class DualSenseMotorShaper:
    """Noise floor + start/stop hysteresis for DualSense classic HID motors.

    Applies only to the traditional USB HID / Bluetooth HID motor paths; the
    USB 4-channel HD audio haptics path and virtual XInput path bypass it.
    Strong discrete actions (chop / mine / fish / vault / footstep) pass
    unchanged; low-level ambient music rumble below the start threshold never
    spins the motors at all.
    """

    def __init__(self):
        self.profiles = {
            "dualsense": DUALSENSE_USB_MOTOR_PROFILE,
            "dualsense_bt": DUALSENSE_BT_MOTOR_PROFILE,
        }
        self.filtered_samples = 0
        self.last_raw = (0.0, 0.0)
        self.last_shaped = (0.0, 0.0)
        self.reset()

    def reset(self):
        self._on = {"left": False, "right": False}
        self._last_active = {"left": -1e9, "right": -1e9}

    def _shape_side(self, side: str, raw: float, now: float, profile: dict,
                    legal_event: bool = False) -> float:
        raw = max(0.0, min(1.0, float(raw)))
        on = self._on[side]
        if on and now - self._last_active[side] > profile["idle_reset"]:
            on = self._on[side] = False
        # At 5% master gain a confirmed short reel can peak below the
        # conventional noise gate. Do not boost a zero or an unclassified bed.
        if raw < (.006 if legal_event else profile["noise_floor"]):
            raw = 0.0
        elif legal_event and raw < profile["start_threshold"]:
            # 设备能力驱动的弱事件补偿：只对合法离散动作把低于启动阈值的
            # 输出抬到设备实际可起振的范围，并保留动作之间的强弱层次。
            # 用户强度为零、关闭单侧马达或停止指令时 raw == 0，绝不补偿。
            raw = profile["start_threshold"] + .25 * raw
        if raw <= 0.0:
            self._on[side] = False
            return 0.0
        if on:
            if raw <= profile["stop_threshold"]:
                self._on[side] = False
                return 0.0
        else:
            if raw < profile["start_threshold"]:
                return 0.0
            self._on[side] = True
        self._last_active[side] = now
        return raw

    def shape(self, left: float, right: float, now: float, kind: str = "dualsense",
              *, legal_event: bool = False):
        profile = self.profiles.get(kind, DUALSENSE_USB_MOTOR_PROFILE)
        raw_l, raw_r = max(0.0, float(left)), max(0.0, float(right))
        out_l = self._shape_side("left", raw_l, now, profile, legal_event)
        out_r = self._shape_side("right", raw_r, now, profile, legal_event)
        if (raw_l > 0.0 and out_l == 0.0) or (raw_r > 0.0 and out_r == 0.0):
            self.filtered_samples += 1
        self.last_raw = (raw_l, raw_r)
        self.last_shaped = (out_l, out_r)
        return out_l, out_r


def resolve_device_context(svc, reader, cfg, now) -> DeviceTuningContext:
    """Resolve active device capabilities, per-device preset, and endpoint status."""
    supports_hd = reader_hd(reader)
    supports_triggers = reader_triggers(reader)
    device_kind = reader_kind(reader)
    device_name = reader_name(reader)
    # Identity and configuration are stable between scans/settings updates.
    # Do not hash device paths or reclassify the same model at audio tick rate.
    device = svc._connected_device
    cache_key = (id(cfg), id(device), id(reader), device_kind, device_name,
                 getattr(reader, "connection_generation", None), getattr(reader, "vid", 0),
                 getattr(reader, "pid", 0), supports_hd, supports_triggers)
    cached = getattr(svc, "_tuning_cache", None)
    if cached and cached[0] == cache_key:
        _, caps, dev_key, active_preset, preset_source = cached
    else:
        caps = describe_reader_capabilities(reader, custom_ids=(cfg.get("pxn") or {}).get("customIds", ()))
        dev_key = device_profile_key(device, reader)
        active_preset, preset_source = resolve_device_preset(cfg, device=device, reader=reader)
        svc._tuning_cache = cache_key, caps, dev_key, active_preset, preset_source
    svc._active_device_key = dev_key
    svc._active_device_preset = active_preset
    svc._device_preset_source = preset_source
    legacy_key = legacy_device_profile_key(device, reader)
    betop_active = (device_kind == "xinput" and active_preset == BETOP_KUNPENG50_ID)
    pxn_active = (device_kind == "xinput" and active_preset == PXN_P50S_ID)
    # 统一参数来源：起振值、曲线、增益都从同一个 profile 解析，避免“曲线用
    # cfg、起振用 legacy 键”这类部分继承问题（问题8.2）。
    profiles = cfg.get("xinputProfiles", {})
    xinput_profile = None
    profile_source = "global"
    if dev_key in profiles:
        xinput_profile = profiles[dev_key]
        profile_source = "device"
    elif legacy_key and legacy_key != dev_key and legacy_key in profiles:
        xinput_profile = profiles[legacy_key]
        profile_source = "legacy"
    effective_xinput = dict(xinput_profile) if xinput_profile else dict(cfg)
    svc._xinput_profile_source = profile_source
    curve = effective_xinput.get("xinputCurve", cfg.get("xinputCurve", "auto"))
    boost = device_kind == "xinput" and not betop_active and not pxn_active and (
        curve == "boost" or (curve == "auto" and bool(getattr(reader, "auto_boost", False)))
    )
    if supports_hd:
        if not svc.hd and now >= svc.next_probe:
            svc._probe(now)
    else:
        svc.endpoint = {}
        svc.endpoint_status = {
            "dualsense_bt": "DualSense 蓝牙 · 双马达与自适应扳机",
            "ds4": "DualShock 4 · 双马达震动",
            "switch_pro": "Switch Pro · HD Rumble",
            "switch2_pro": "Switch 2 Pro · USB HD Rumble 2（实验性）",
            "xinput": (
                f"北通鲲鹏 50 专用调校 · XInput 双马达 ({cfg['betop'].get('preset', 'balanced')})"
                if betop_active
                else "莱仕达 PXN-P50S · XInput 标准双马达震动"
                if pxn_active
                else "XInput 双马达震动 · " + ("弱震增强" if boost else "标准")
            ),
        }.get(device_kind, "握把震动")

    return DeviceTuningContext(
        supports_hd=supports_hd,
        supports_triggers=supports_triggers,
        device_kind=device_kind,
        device_name=device_name,
        caps=caps,
        session=getattr(device, "session_key", ""),
        dev_key=dev_key,
        legacy_dev_key=legacy_device_profile_key(device, reader),
        active_preset=active_preset,
        preset_source=preset_source,
        betop_active=betop_active,
        pxn_active=pxn_active,
        boost=boost,
        xinput_profile=effective_xinput,
        xinput_profile_source=profile_source,
    )


def prepare_arbitrated_effect(svc, cfg, effect, now, *, gait: int = 0):
    """Apply device-specific effect adaptation (such as BETOP Kunpeng 50 dual-hit)."""
    event_id = effect["id"]
    betop_on = (
        svc._active_device_preset == BETOP_KUNPENG50_ID
        and reader_kind(svc.reader) == "xinput"
    )
    if not betop_on:
        return effect
    variant = ""
    if event_id in ("SlowWalk", "Walk", "Run"):
        variant = "FootstepSlow" if gait == 1 else ("FootstepSprint" if gait == 3 else "Footstep")
    play_eff = betop_effect_for(effect, variant=variant, stock=svc.store.stock_levels.get(event_id))
    if event_id == "FishingBite" and play_eff["wave"] != "wav":
        if not action_gain(cfg, play_eff):
            return None
        # Schedule exact 150ms hit + 70ms pause + 160ms hit dual-hit envelope!
        svc._betop_bite = (now, play_eff["gain"] * .8)
    elif event_id == "FishingPull":
        # Smoothly transition remaining FishingBite pulses into FishingPull.
        svc._betop_bite = None
    return play_eff


def shape_device_output(svc, *, out, now, cfg, ctx: DeviceTuningContext, live: bool):
    """Shape mixer Output for calibration, PXN tests, BETOP ERM, XInput curves, and triggers."""
    # 1) Motor startup calibration pulse (raw duty cycle, zero shaper interference).
    calibrating = False
    if svc._calibration is not None:
        cal_side, cal_level, cal_until = svc._calibration
        # 原始转速测试在零全局强度下必须立即停止；不允许绕过混音继续驱动马达。
        if now >= cal_until or svc.inhibit or not cfg.get("gain", 0):
            svc._calibration = None
        else:
            calibrating = True
            dl = cal_level if cal_side == "left" and output_gain(cfg, "left") else 0.0
            dr = cal_level if cal_side == "right" and output_gain(cfg, "right") else 0.0
            out = Output(dl * 0.45, dr * 0.45, direct_motors=(dl, dr))

    # 2) PXN-P50S timed/faded rumble test pulse (single-writer, zero extra threads).
    pxn_testing = False
    if not calibrating and svc._pxn_envelope is not None:
        if svc.inhibit or not cfg.get("gain", 0):
            svc._pxn_envelope = None
        else:
            pxn_levels = svc._pxn_envelope.evaluate(now)
            if pxn_levels is None:
                svc._pxn_envelope = None
            else:
                pxn_testing = True
                pxn_cfg = cfg.get("pxn") or {}
                p_int = float(pxn_cfg.get("intensity", 1.0))
                pl = max(0.0, min(1.0, pxn_levels[0] * p_int * float(pxn_cfg.get("leftGain", 1.0)) * (1.0 if output_gain(cfg, "left") > 0 else 0.0)))
                pr = max(0.0, min(1.0, pxn_levels[1] * p_int * float(pxn_cfg.get("rightGain", 1.0)) * (1.0 if output_gain(cfg, "right") > 0 else 0.0)))
                out = Output(pl * 0.45, pr * 0.45, direct_motors=(pl, pr))

    # Slow controller steps are attenuated before mixing. Restore only that
    # attenuation for classic DualSense motors. Leave HD, silence and every
    # other action (including overlapping voices) untouched.
    if (ctx.device_kind in ("dualsense", "dualsense_bt") and not out.audio
            and not calibrating and not pxn_testing and len(svc.mixer.voices) == 1):
        step = svc.mixer.voices[0]
        if (not step.manual and step.effect["id"] == "SlowWalk"
                and step.effect["gain"] < cfg["effects"]["SlowWalk"]["gain"]):
            out = Output(min(.45, out.left * 2), min(.45, out.right * 2), l2=out.l2, r2=out.r2)

    # 3) DualSense USB classic HID path (not the 4-channel HD audio path).
    shaper = getattr(svc, "dualsense_shaper", None)
    if not calibrating and not pxn_testing and ctx.device_kind == "dualsense" and not out.audio:
        if shaper is not None:
            left, right = shaper.shape(out.left, out.right, now, "dualsense",
                                       legal_event=bool(svc.mixer.voices))
        else:
            left, right = out.left, out.right
        out = Output(
            left, right,
            l2=out.l2 if ctx.supports_triggers else OFF,
            r2=out.r2 if ctx.supports_triggers else OFF,
            audio=False,
        )

    # 4) Standard / device-specific motor shaping.
    if not calibrating and not pxn_testing and ctx.device_kind in (*GRIP_DEVICES, "dualsense_bt"):
        test = next((v.effect["id"] for v in svc.mixer.voices if v.manual), "")
        left = 0 if test == "test-motorRight" else out.left
        right = 0 if test == "test-motorLeft" else out.right
        if ctx.betop_active:
            betop_cfg = cfg["betop"]
            bite_direct = None
            if svc._betop_bite is not None:
                b_start, b_gain = svc._betop_bite
                b_elapsed = now - b_start
                if (b_elapsed >= 0.380 or svc.inhibit or now < svc.mixer.voice_blocked
                        or not any(v.effect["id"] == "FishingBite" for v in svc.mixer.voices)):
                    svc._betop_bite = None
                else:
                    b_env = shape_fishing_bite_dual_hit(b_elapsed)
                    if b_env <= 0.0:
                        svc.betop_shaper.reset()
                        bite_direct = (0.0, 0.0)
                    else:
                        max_o = float(betop_cfg.get("maxOutput", 1.0))
                        g_scale = float(betop_cfg.get("globalGain", 0.80)) * min(1.0, float(cfg["gain"]) / 0.48) * b_gain
                        lg = output_gain(cfg, "left") * float(betop_cfg.get("leftGain", 1.0))
                        rg = output_gain(cfg, "right") * float(betop_cfg.get("rightGain", 1.0))
                        bite_direct = (
                            min(max_o, max(0.0, b_env * g_scale * lg * cfg["effects"]["FishingBite"]["left"])),
                            min(max_o, max(0.0, b_env * g_scale * rg * cfg["effects"]["FishingBite"]["right"])),
                        )
            if bite_direct is not None:
                shaped_l, shaped_r = bite_direct
            else:
                shaped_l, shaped_r = svc.betop_shaper.shape(
                    left, right, now, betop_cfg,
                    allow_hold=not svc.inhibit and bool(svc.mixer.voices),
                )
            if test == "test-motorRight" or not output_gain(cfg, "left"):
                shaped_l = 0.0
            if test == "test-motorLeft" or not output_gain(cfg, "right"):
                shaped_r = 0.0
            out = Output(left, right, direct_motors=(shaped_l, shaped_r))
        elif ctx.pxn_active:
            pxn_cfg = cfg.get("pxn") or {}
            p_int = float(pxn_cfg.get("intensity", 1.0))
            p_lg = float(pxn_cfg.get("leftGain", 1.0))
            p_rg = float(pxn_cfg.get("rightGain", 1.0))
            # PXN 保留原有固定归零门槛，但对已确认且未被开关静音的合法动作
            # 做有限弱震补偿；零强度、噪声、停止与关闭通道仍严格为零。
            legal = any(not v.manual and action_gain(
                cfg, cfg["effects"].get(v.effect["id"], v.effect)) > 0
                for v in svc.mixer.voices)
            def weak(value):
                if legal and .005 <= value < .015:
                    return .015
                return value if value >= .015 else 0.0
            dl = min(1.0, (weak(left) / 0.45) * p_int * p_lg)
            dr = min(1.0, (weak(right) / 0.45) * p_int * p_rg)
            if test == "test-motorRight":
                dl = 0.0
            elif test == "test-motorLeft":
                dr = 0.0
            out = Output(left, right, direct_motors=(dl, dr))
        elif ctx.device_kind == "xinput" and (left or right):
            voice = svc.mixer.voices[0] if svc.mixer.voices else None
            # 与曲线/boost 使用同一份已解析 profile，杜绝起振值与曲线来自
            # 不同回退层级导致的部分继承串用（问题8.2）。
            profile = getattr(ctx, "xinput_profile", None) or cfg
            out = xbox_output(Output(left, right), voice, profile, ctx.boost)
        elif ctx.device_kind == "switch_pro":
            voice = svc.mixer.voices[0] if svc.mixer.voices else None
            out = switch_output(Output(left, right), voice)
        elif ctx.device_kind == "dualsense_bt":
            if shaper is not None:
                left, right = shaper.shape(left, right, now, "dualsense_bt",
                                           legal_event=bool(svc.mixer.voices))
            out = Output(left, right, l2=out.l2, r2=out.r2, audio=False)
        else:
            out = Output(left, right)
    elif not calibrating and not pxn_testing and not ctx.supports_triggers and (out.l2 != OFF or out.r2 != OFF):
        out = Output(out.left, out.right, audio=out.audio)

    return out, calibrating, pxn_testing
