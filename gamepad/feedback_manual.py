"""Manual feedback commands, calibration/preview validation, and worker queue execution."""
from __future__ import annotations

import ctypes as c
import math
from pathlib import Path
import time

from .betop_kunpeng50 import (
    BETOP_QUICK_PRESETS,
    DEVICE_PRESETS,
    betop_preview_effect,
    betop_tuning_defaults,
)
from .feedback_capture import validate_record_command
from .feedback_config import output_gain
from .feedback_device import describe_device_capabilities
from .feedback_driver_state import (
    GRIP_DEVICES,
    MOTOR_TESTS,
    reader_hd,
    reader_kind,
    reader_ready,
    reader_triggers,
)
from .feedback_mixer import Mixer, Signal
from .pxn_p50s import PXN_TEST_PRESETS, _TimedEnvelope


def dispatch_command(svc, op, data):
    """Validate and execute or enqueue an HTTP/UI feedback command."""
    if op == "stop":
        svc.stop(True)
    elif op == "cut":
        svc.stop()
    elif op == "resume":
        svc.inhibit = False
    elif op == "vision_icon":
        return svc.vision.calibrate(data)
    elif op == "diagnose":
        return svc.diagnose(data.get("daemon") if isinstance(data, dict) else None)
    elif op == "set_device_preset":
        preset = str(data.get("preset", "auto"))
        if preset not in DEVICE_PRESETS:
            raise ValueError("不支持的设备预设：" + preset)
        explicit_key = str(data.get("deviceKey") or "").strip()
        has_live_reader = reader_ready(svc.latest[1]) or reader_ready(svc.reader)
        dev_key = explicit_key or (svc._active_device_key if has_live_reader else "")
        from .betop_kunpeng50 import chitu_profile_key, device_profile_key
        from .mobapad_chitu import CHITU_PID
        device = svc._connected_device
        scoped = chitu_profile_key(device)
        if "deviceSession" in data and data["deviceSession"] != getattr(device, "session_key", ""):
            raise ValueError("当前手柄已切换，请重新选择预设")
        if device is not None and (not device.connected or ("deviceSession" in data and not scoped)):
            raise ValueError("设备连接尚未确认，请重新选择预设")
        if scoped:
            actual = device_profile_key(device, svc.latest[1])
            if explicit_key and explicit_key != actual:
                raise ValueError("当前手柄已切换，请重新选择预设")
            # 'auto' masks inherited overrides for this device without
            # erasing a sibling's legacy model-wide or global setting.
            patch = {"devicePresets": {scoped: preset}}
            dev_key = scoped
        elif preset == CHITU_PID:
            raise ValueError("请先连接并选中要适配的手柄")
        elif dev_key:
            patch = {"devicePresets": {dev_key: preset}}
            if svc.store.config.get("devicePreset", "auto") != "auto":
                patch["devicePreset"] = "auto"
        else:
            patch = {"devicePreset": preset}
        # Apply both choices atomically. Auto removes the manual input
        # override, including a generic override on a recognized Chitu.
        policies = {CHITU_PID: CHITU_PID, "generic_xinput": "generic", "auto": None}
        override = policies.get(preset)
        if scoped and preset in policies:
            patch["inputProfiles"] = {scoped: override}
        svc.store.update(patch, persist=not dev_key.startswith("session:"))
        if device is not None:
            device.input_profile_override = override
        svc.stop()
        return {"ok": True, "deviceKey": dev_key, "preset": preset}
    elif op == "betop_quick_preset":
        name = str(data.get("preset", "balanced"))
        if name not in BETOP_QUICK_PRESETS:
            raise ValueError("未知的北通快捷预设：" + name)
        betop_patch = dict(BETOP_QUICK_PRESETS[name], preset=name, noiseFloor=betop_tuning_defaults()["noiseFloor"])
        svc.store.update({"betop": betop_patch})
        svc.stop()
        return {"ok": True, "betop": svc.store.config["betop"]}
    elif op == "calibrate":
        if data.get("stop"):
            svc._calibration = None
            svc.stop()
            return {"ok": True, "stopped": True}
        cfg = svc.store.config
        reader = svc.latest[1]
        if svc.inhibit:
            raise ValueError("已紧急停止，请先恢复")
        if not svc.worker.is_alive() or reader is None or not reader_ready(reader):
            raise ValueError("请先连接支持震动的手柄（如北通鲲鹏 50 PC/XInput 模式）")
        side = str(data.get("side", "left"))
        if side not in ("left", "right"):
            raise ValueError("校准侧必须为 left 或 right")
        level = float(data.get("level", 0.15))
        if not math.isfinite(level) or not (0.01 <= level <= 0.60):
            raise ValueError("校准强度需在 1%–60% 之间")
        duration = float(data.get("duration", 0.30))
        if not math.isfinite(duration) or not (0.08 <= duration <= 0.80):
            raise ValueError("校准时长需在 80–800 ms 之间")
        # 原始马达测试必须遵守与常规震动相同的零强度规则：全局或本侧为 0%
        # 时不得绕过混音下发原始转速（问题9）。
        if (not cfg["grips"] or not cfg["gain"] or not cfg["outputs"][side]["enabled"]
                or not cfg["outputs"][side]["gain"]):
            raise ValueError("请先开启握把震动、全局强度及对应马达强度（均需大于 0%）")
        if len(svc.commands) >= svc.commands.maxlen:
            raise ValueError("测试队列已满")
        svc.commands.append((time.perf_counter(), svc.epoch, "calibrate", {
            "side": side, "level": level, "duration": duration,
        }))
        return {"ok": True}
    elif op == "pxn_stop":
        svc._pxn_envelope = None
        svc.stop()
        return {"ok": True}
    elif op in ("pxn_test", "pxn_fade"):
        cfg = svc.store.config
        reader = svc.latest[1]
        if svc.inhibit:
            raise ValueError("已紧急停止，请先恢复")
        if not svc.worker.is_alive() or reader is None or not reader_ready(reader):
            raise ValueError("请先连接支持 XInput 震动的 PXN-P50S 手柄")
        if not cfg["grips"] or not cfg["gain"]:
            raise ValueError("请先开启握把震动并确认全局强度大于 0")
        preset_key = data.get("preset")
        if preset_key:
            if preset_key not in PXN_TEST_PRESETS:
                raise ValueError("未知的 PXN 测试预设：" + str(preset_key))
            spec = PXN_TEST_PRESETS[preset_key]
            left = float(spec["left"])
            right = float(spec["right"])
            duration = float(data.get("duration", spec["duration"]))
        else:
            left = float(data.get("left", 0.40))
            right = float(data.get("right", 0.40))
            duration = float(data.get("duration", 0.45))
        fade_in = float(data.get("fadeIn", 0.12 if op == "pxn_fade" else 0.0))
        fade_out = float(data.get("fadeOut", 0.22 if op == "pxn_fade" else 0.0))
        for val in (left, right, duration, fade_in, fade_out):
            if not math.isfinite(val):
                raise ValueError("震动参数必须是有限数值")
        if not (0.0 <= left <= 1.0 and 0.0 <= right <= 1.0):
            raise ValueError("左右马达强度需在 0%–100% 之间")
        if not (0.05 <= duration <= 3.0):
            raise ValueError("持续时间需在 0.05–3.0 秒之间")
        if fade_in < 0.0 or fade_out < 0.0:
            raise ValueError("渐强/渐弱时间不能为负")
        if left == 0.0 and right == 0.0:
            svc._pxn_envelope = None
            svc.stop()
            return {"ok": True}
        if len(svc.commands) >= svc.commands.maxlen:
            raise ValueError("测试队列已满")
        svc.commands.append((time.perf_counter(), svc.epoch, "pxn_test", {
            "left": left, "right": right, "duration": duration,
            "fadeIn": fade_in, "fadeOut": fade_out,
            "label": str(preset_key or ("fade" if op == "pxn_fade" else "custom")),
        }))
        return {"ok": True}
    elif op == "betop_preview":
        cfg = svc.store.config
        reader = svc.latest[1]
        if svc.inhibit:
            raise ValueError("已紧急停止，请先恢复")
        if not svc.worker.is_alive() or reader is None or not reader_ready(reader):
            raise ValueError("请先连接支持震动的手柄（如北通鲲鹏 50 PC/XInput 模式）")
        if not cfg["gain"] or not (output_gain(cfg, "left") or output_gain(cfg, "right")):
            raise ValueError("请先启用握把震动并确认强度大于 0")
        action_key = str(data.get("action", ""))
        # Validate action_key synchronously so invalid inputs return 400 immediately.
        betop_preview_effect(action_key, cfg)
        if len(svc.commands) >= svc.commands.maxlen:
            raise ValueError("测试队列已满")
        svc.commands.append((time.perf_counter(), svc.epoch, "betop_preview", {"action": action_key}))
        return {"ok": True}
    elif op in ("save", "reset"):
        previous = svc.store.config
        svc.store.update(data.get("config", {}), reset=op == "reset")
        current = svc.store.config
        if not current["fishingVision"]:
            svc.vision.cancel()
        if op == "reset" or any(previous[k] != current[k] for k in
                                ("enabled", "mode", "pause", "autoRecover", "allowFallback", "devicePreset", "devicePresets")):
            svc.stop()
        elif any(previous[k] != current[k] for k in ("outputs", "grips", "triggers", "gain", "tracks")):
            svc.commands.clear()
        if op == "reset":
            backup_name = Path(svc.store.backup_path).name if svc.store.backup_path else ""
            return {"ok": True, "backupFile": backup_name}
    elif op == "import":
        return {"wav": svc.store.upload(data["data"])}
    elif op == "wave":
        from .feedback_audio import DLL
        signal = Signal(c.CDLL(str(DLL)))
        mixer = Mixer(signal)
        cfg = svc.store.config
        effect = cfg["effects"][data["id"]]
        mixer.play(cfg, effect, 0, svc.store.samples, manual=True)
        left, right = [], []
        stride = max(1, effect["ms"] * 48 // 960)
        for i in range(0, effect["ms"], 10):
            mixer.render(cfg, i / 1000, True, False)
            left.extend(signal.block[::stride * 2])
            right.extend(signal.block[1::stride * 2])
        return dict(left=left, right=right)
    elif op == "verify":
        key = svc.status.get("endpoint", {}).get("key")
        if not key or not all((key, side) in svc.tests for side in ("ch3", "ch4")):
            raise ValueError("请先分别完成声道 3 和 4 的试播")
        svc.store.verify(key)
    elif op == "label":
        svc.dataset.label(svc.clip, data["event"], data["positive"])
    elif op == "remove":
        svc.dataset.remove(data["key"])
    elif op == "export":
        return {"path": svc.dataset.export(list(svc.detector.log))}
    elif op in MOTOR_TESTS or op in ("preview", "rumble", "l2", "r2", "ch3", "ch4", "record"):
        cfg = svc.store.config
        reader = svc.latest[1]
        if svc.inhibit:
            raise ValueError("已紧急停止，请先恢复")
        if not svc.worker.is_alive() or reader is None or (
            reader_kind(reader) in GRIP_DEVICES and not reader_ready(reader)
        ):
            caps = describe_device_capabilities(svc._connected_device, None)
            if svc._connected_device is not None and caps.hint:
                raise ValueError(caps.hint)
            raise ValueError(
                "请连接支持震动的手柄（DualSense USB/蓝牙 / DualShock 4 / XInput / Switch Pro / Switch 2 Pro USB）并启用手柄映射"
            )
        if op == "preview" and (data.get("id") == "Footstep" or data.get("id") not in cfg["effects"]):
            raise ValueError("请选择触觉素材")
        if op in ("l2", "r2"):
            if not reader_triggers(reader):
                raise ValueError("当前手柄不支持自适应扳机（仅 DualSense / DualSense Edge 可用）")
            if not (cfg["gain"] and output_gain(cfg, op)):
                raise ValueError("请先启用对应扳机和预设，确认强度大于 0")
        if op in MOTOR_TESTS or op in ("ch3", "ch4", "rumble"):
            if op in MOTOR_TESTS and reader_kind(reader) not in (*GRIP_DEVICES, "dualsense_bt"):
                raise ValueError("单侧测试需要 XInput、Switch Pro、Switch 2 Pro、DualShock 4 或蓝牙 DualSense 手柄")
            if op in ("ch3", "ch4") and not reader_hd(reader):
                raise ValueError("当前手柄走双马达/握把震动，无需四声道试播")
            sides = {"ch3": ("left",), "ch4": ("right",), "rumble": ("left", "right")}
            channels = (MOTOR_TESTS[op],) if op in MOTOR_TESTS else sides[op]
            if not cfg["gain"] or not any(output_gain(cfg, side) for side in channels):
                raise ValueError("请先启用对应握把，确认强度大于 0")
            for field in ("strength", "duration"):
                value = data.get(field, 0)
                if type(value) not in (float, int) or not math.isfinite(value):
                    raise ValueError("震动强度和时长必须是有限数值")
        if op == "record":
            validate_record_command(svc, cfg)
            svc.record_at = time.perf_counter() + 6
            svc.clip = None
            return {"ok": True}
        if op in ("ch3", "ch4") and not svc.status.get("endpoint"):
            raise ValueError("没有匹配的四声道端点")
        if len(svc.commands) >= svc.commands.maxlen:
            raise ValueError("测试队列已满")
        svc.commands.append((time.perf_counter(), svc.epoch, op, data))
    else:
        raise ValueError("未知操作")
    return {"ok": True}


def run_manual_commands(svc, now, cfg) -> None:
    """Drain queued manual test/calibration commands on the feedback worker thread."""
    while svc.commands:
        try:
            created, epoch, op, data = svc.commands.popleft()
        except IndexError:
            return
        if epoch != svc.epoch or now - created > .25:
            svc.dropped += 1
            continue
        cfg = svc.store.config
        # 用户可能在命令入队后把强度调成 0%；出队时再次确认，避免旧测试
        # 绕过零强度规则驱动原始马达。
        zero_gain = (not cfg.get("gain") or not cfg.get("grips", True))
        if op == "calibrate":
            side_cfg = cfg.get("outputs", {}).get(data.get("side"), {})
            if zero_gain or not side_cfg.get("enabled") or not side_cfg.get("gain"):
                svc._calibration = None
                svc.dropped += 1
                continue
            svc.mixer.voices.clear()
            svc._betop_bite = None
            svc.betop_shaper.reset()
            svc._calibration = (
                data["side"],
                float(data["level"]),
                now + float(data.get("duration", 0.30)),
            )
            svc._record_action(f"calibrate-{data['side']}-{round(data['level'] * 100)}%", "manual")
            continue
        if op == "pxn_test":
            if zero_gain:
                svc._pxn_envelope = None
                svc.dropped += 1
                continue
            svc._calibration = None
            svc._betop_bite = None
            svc.mixer.voices.clear()
            dur = max(0.05, min(3.0, float(data["duration"])))
            fi = max(0.0, min(dur, float(data.get("fadeIn", 0.0))))
            fo = (
                max(0.0, min(dur - fi, float(data.get("fadeOut", 0.0))))
                if (fi + float(data.get("fadeOut", 0.0)) > dur)
                else max(0.0, float(data.get("fadeOut", 0.0)))
            )
            svc._pxn_envelope = _TimedEnvelope(
                left=float(data["left"]),
                right=float(data["right"]),
                started_at=now,
                duration=dur,
                fade_in=fi,
                fade_out=fo,
            )
            svc._record_action("pxn-" + str(data.get("label", "test")), "manual")
            continue
        if op == "betop_preview":
            svc._calibration = None
            svc.mixer.voices.clear()
            action_key = data["action"]
            effect = betop_preview_effect(action_key, cfg)
            if action_key == "FishingBite":
                svc._betop_bite = (now, float(effect.get("gain", 1.0)))
            else:
                svc._betop_bite = None
            if svc.mixer.play(cfg, effect, now, svc.store.samples, manual=True):
                svc._record_action(action_key, "manual")
            continue
        svc._calibration = None
        effect = cfg["effects"][data["id"]] if op == "preview" else cfg["effects"]["UIConfirm"]
        if op != "preview":
            default_strength, default_duration = (.32, .5) if op in MOTOR_TESTS else (.5, .4)
            strength = max(0., min(.55, float(data.get("strength", default_strength))))
            duration = float(data.get("duration", default_duration))
            ms = int(max(50, min(3000, duration * 1000)))
            effect = dict(
                effect, id="test-" + op, wave="sine", wav="", hz=100, ms=ms,
                left=strength, right=strength, attack=5, sustain=1, release=15,
                trigger="none", repeats=1, gain=1.,
            )
            if op in MOTOR_TESTS or (op == "rumble" and reader_kind(svc.reader) in (*GRIP_DEVICES, "dualsense_bt")):
                # 快速切换左右测试时取消前一个脉冲，保留混音器的连续输出限时。
                svc.mixer.voices.clear()
                if op in MOTOR_TESTS:
                    effect["right" if MOTOR_TESTS[op] == "left" else "left"] = 0
            elif op in ("ch3", "ch4"):
                svc.mixer.clear()
                svc.unverified = op
                effect.update(left=.5 if op == "ch3" else 0, right=.5 if op == "ch4" else 0)
            elif op in ("l2", "r2"):
                effect.update(trigger=op, left=0, right=0, ms=2000)
        if svc.mixer.play(cfg, effect, now, svc.store.samples, manual=True):
            svc._record_action(effect["id"], "manual")
