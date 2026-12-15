"""Application boundary for Petit Planet feedback. No hardware calls from HTTP or input."""
from collections import deque
import ctypes as c
import math
import sys
import threading
import time

from .betop_kunpeng50 import (
    BETOP_KUNPENG50_ID,
    BETOP_QUICK_PRESETS,
    BetopMotorShaper,
    DEVICE_PRESETS,
    betop_effect_for,
    betop_preview_effect,
    betop_tuning_defaults,
    device_profile_key,
    resolve_device_preset,
    shape_fishing_bite_dual_hit,
)
from .feedback_audio import (
    Audio,
    CAPTURE_RING_FRAMES,
    PCM,
    is_loopback_unsupported_error,
    windows_audio_capabilities,
)
from .feedback_config import Presets, action_gain, output_gain
from .feedback_device import (
    OFF,
    Output,
    Writer,
    describe_device_capabilities,
    describe_reader_capabilities,
)
from .feedback_diag import run_diagnostics
from .feedback_events import Dataset, Detector
from .feedback_fallback import (
    ActionEventArbiter,
    ControllerActionFallback,
    SOURCE_AUDIO_CONFIRMED,
    SOURCE_AUDIO_TEMPLATE,
    SOURCE_FALLBACK,
    SmartDriverController,
)
from .feedback_mixer import Mixer, Signal
from .pxn_p50s import PXN_P50S_ID, PXN_TEST_PRESETS, PxnP50sRumbleAdapter, _TimedEnvelope

MOTOR_TESTS = {"motorLeft": "left", "motorRight": "right"}
GRIP_DEVICES = ("xinput", "switch_pro", "switch2_pro", "ds4")
_AUDIO_CONFIRMED_EVENTS = frozenset({
    "TreeChop", "MiningHit", "FishingBite", "FishingPull", "JumpTakeoff", "Landing",
})


def _reader_ready(reader) -> bool:
    if reader is None:
        return False
    ready = getattr(reader, "feedback_ready", None)
    if ready is not None:
        return bool(ready)
    return bool(getattr(reader, "usb_feedback_ready", False))


def _reader_hd(reader) -> bool:
    return bool(getattr(reader, "supports_hd_audio", True))


def _reader_triggers(reader) -> bool:
    return bool(getattr(reader, "supports_triggers", True))


def _reader_kind(reader) -> str:
    return str(getattr(reader, "feedback_kind", "") or "dualsense")


def _reader_name(reader) -> str:
    name = getattr(reader, "feedback_name", None)
    if name:
        return str(name)
    raw = getattr(reader, "name", None)
    if raw:
        return str(raw)
    return {
        "dualsense": "USB DualSense",
        "dualsense_bt": "蓝牙 DualSense",
        "ds4": "DualShock 4 无线控制器",
        "switch_pro": "Switch Pro 控制器",
        "switch2_pro": "Switch 2 Pro 控制器",
        "xinput": "XInput 手柄",
    }.get(_reader_kind(reader), "手柄")


class FeedbackService:
    # Keep USB haptics connected across brief mapping-thread stalls; only drop
    # on true reader disconnect or an actual mapping-thread hang (>= 2.5 s).
    STALE_WARN_S = .20
    STALE_ABORT_S = 2.50
    FRAME_MAX_AGE_S = .45
    # Absorb brief Windows focus micro-flickers (toast / overlay / Alt-Tab edge)
    # without tearing down capture or losing active fishing/jump detector state.
    FG_BLIP_GRACE_S = .22

    def __init__(self, store=None, audio_factory=Audio, on_game_event=None, os_caps=None):
        self.store = store or Presets()
        self.dataset = Dataset(self.store.root)
        self.detector = Detector()
        self.audio_factory = audio_factory
        self.on_game_event = on_game_event
        self.os_audio = dict(os_caps) if isinstance(os_caps, dict) else windows_audio_capabilities()
        self.driver = SmartDriverController(
            loopback_supported=bool(self.os_audio.get("processLoopbackSupported", True)),
            loopback_reason=str(self.os_audio.get("reason", "")),
        )
        self.fallback = ControllerActionFallback()
        self.arbiter = ActionEventArbiter()
        self.betop_shaper = BetopMotorShaper()
        self._betop_bite = None      # (started_at, effect_gain)
        self._calibration = None     # (side, level, until)
        self._pxn_envelope = None    # _TimedEnvelope for PXN-P50S duration/fade tests
        self._active_device_preset = "generic_xinput"
        self._device_preset_source = "auto"
        self._active_device_key = ""
        self.frames = deque(maxlen=128)
        self.commands = deque(maxlen=16)
        self.errors = deque(maxlen=12)
        self.interrupts = deque(maxlen=24)
        self.writer = Writer()
        self.done = threading.Event()
        self.worker = threading.Thread(target=self._run, name="petitpad-feedback", daemon=True)
        self.status = {}
        self.record_at = 0
        self.clip = None
        self.epoch = 0
        self.inhibit = False
        self.latest = (0, None, 0, False)
        self._game_running = False
        self._pid_reason = "no_window"
        self._connected_device = None
        self._fg_lost_at = None
        self._was_live = False
        self.dll_loaded = False
        self.dll_error = ""
        self.dropped = self.impulses = 0
        self.stalls = self.expired_frames = self.capture_catchups = 0
        self.max_input_lag_ms = 0.
        self._stalled = False
        self._seen_bg_limits = self._seen_voice_limits = 0
        self.tests = set()
        self.connected = None
        self.audio_clock = None
        self.last_action = ""
        self.last_action_source = ""
        self.last_action_at = 0.0
        self._driver_decision = None
        # Ensure _tick can safely run in unit tests even before _run() starts.
        self.audio = None
        self.mixer = Mixer(None)
        self.reader = self.key = None
        self.hd = self.capturing = False
        self.endpoint = {}
        self.capture_status = self.endpoint_status = ""
        self.retry_cap = self.retry_hd = self.next_probe = 0
        self.recording = None
        self.unverified = ""
        self.delay = None
        self.full = 0

    def start(self):
        self.writer.thread.start()
        self.worker.start()

    def set_connected_device(self, device, game=None):
        """Record connected device metadata even when no feedback writer is ready (e.g. WinMM)."""
        self._connected_device = device
        if isinstance(game, dict):
            self._game_running = bool(game.get("game_running", False) or game.get("game_pid", 0))
            self._pid_reason = str(game.get("game_pid_reason", "") or ("ok" if game.get("game_pid") else "no_window"))

    def publish(self, reader, game, actions, moving, building, menu, *, move_mag=0.0, device=None):
        now = time.perf_counter()
        pid = int(game.get("game_pid", 0)) if isinstance(game, dict) else 0
        fg = bool(game.get("foreground", False)) if isinstance(game, dict) else False
        self._game_running = bool((game.get("game_running", False) if isinstance(game, dict) else False) or pid)
        self._pid_reason = str(
            (game.get("game_pid_reason", "") if isinstance(game, dict) else "")
            or ("ok" if pid else ("no_window" if not self._game_running else "exe_unverified"))
        )
        if device is not None:
            self._connected_device = device
        self.latest = (now, reader, pid, fg)
        if self.store.config["enabled"] and reader:
            self.frames.append((now, self.epoch, actions, bool(moving), bool(building), bool(menu), float(move_mag)))

    def invalidate(self):
        if self.latest[1] is not None:
            self.latest = (0, None, 0, False)
            self.stop()

    def stop(self, emergency=False):
        self.record_at = 0
        if emergency:
            self.inhibit = True
        self._fg_lost_at = None
        self._was_live = False
        self._betop_bite = None
        self._calibration = None
        self._pxn_envelope = None
        self.betop_shaper.reset()
        self.epoch += 1
        self.commands.clear()
        self.frames.clear()
        self.writer.set()

    def close(self):
        self.stop(True)
        self.done.set()
        if self.worker.is_alive():
            self.worker.join(2.5)
        self.writer.close()

    def state(self, full=False):
        last_interrupt = self.interrupts[-1] if self.interrupts else None
        result = dict(
            self.status,
            running=self.worker.is_alive(),
            errors=list(self.errors),
            queue=len(self.commands),
            dropped=self.dropped,
            hidErrors=self.writer.errors,
            lastWriteError=self.writer.last_error,
            lastWriteErrorAt=self.writer.last_error_at,
            paused=self.inhibit,
            configError=self.store.error,
            isFirstRun=self.store.is_first_run,
            migratedFrom=self.store.migrated_from,
            dllLoaded=self.dll_loaded,
            dllError=self.dll_error,
            osAudio=self.os_audio,
            dedupDropped=self.arbiter.dedup_dropped,
            lastAction=self.last_action,
            lastActionSource=self.last_action_source,
            lastActionAt=self.last_action_at,
            lastInterrupt=last_interrupt,
            captureRingFrames=CAPTURE_RING_FRAMES,
            log=list(self.detector.log)[-12:],
            templateCount=len(self.dataset.templates),
            stalls=self.stalls,
            maxInputLagMs=self.max_input_lag_ms,
            expiredFrames=self.expired_frames,
            captureCatchups=self.capture_catchups,
            bgLimits=self._seen_bg_limits,
            voiceLimits=self._seen_voice_limits,
            interrupts=list(self.interrupts)[-12:],
        )
        if full:
            result.update(config=self.store.config, samples=self.dataset.items)
        return result

    def diagnose(self, daemon_snap=None):
        return run_diagnostics(self, daemon_snap=daemon_snap, os_caps=self.os_audio)

    def command(self, op, data):
        if op == "stop":
            self.stop(True)
        elif op == "cut":
            self.stop()
        elif op == "resume":
            self.inhibit = False
        elif op == "diagnose":
            return self.diagnose(data.get("daemon") if isinstance(data, dict) else None)
        elif op == "set_device_preset":
            preset = str(data.get("preset", "auto"))
            if preset not in DEVICE_PRESETS:
                raise ValueError("不支持的设备预设：" + preset)
            dev_key = str(data.get("deviceKey") or self._active_device_key or "").strip()
            if dev_key:
                patch = {"devicePresets": {dev_key: None if preset == "auto" else preset}}
                if self.store.config.get("devicePreset", "auto") != "auto":
                    patch["devicePreset"] = "auto"
            else:
                patch = {"devicePreset": preset}
            self.store.update(patch)
            self.stop()
            return {"ok": True, "deviceKey": dev_key, "preset": preset}
        elif op == "betop_quick_preset":
            name = str(data.get("preset", "balanced"))
            if name not in BETOP_QUICK_PRESETS:
                raise ValueError("未知的北通快捷预设：" + name)
            betop_patch = dict(BETOP_QUICK_PRESETS[name], preset=name, noiseFloor=betop_tuning_defaults()["noiseFloor"])
            self.store.update({"betop": betop_patch})
            self.stop()
            return {"ok": True, "betop": self.store.config["betop"]}
        elif op == "calibrate":
            if data.get("stop"):
                self._calibration = None
                self.stop()
                return {"ok": True, "stopped": True}
            cfg = self.store.config
            reader = self.latest[1]
            if self.inhibit:
                raise ValueError("已紧急停止，请先恢复")
            if not self.worker.is_alive() or reader is None or not _reader_ready(reader):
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
            if not cfg["grips"] or not cfg["outputs"][side]["enabled"]:
                raise ValueError("请先开启握把震动及对应左右握把开关")
            if len(self.commands) >= self.commands.maxlen:
                raise ValueError("测试队列已满")
            self.commands.append((time.perf_counter(), self.epoch, "calibrate", {
                "side": side, "level": level, "duration": duration,
            }))
            return {"ok": True}
        elif op == "pxn_stop":
            self._pxn_envelope = None
            self.stop()
            return {"ok": True}
        elif op in ("pxn_test", "pxn_fade"):
            cfg = self.store.config
            reader = self.latest[1]
            if self.inhibit:
                raise ValueError("已紧急停止，请先恢复")
            if not self.worker.is_alive() or reader is None or not _reader_ready(reader):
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
                self._pxn_envelope = None
                self.stop()
                return {"ok": True}
            if len(self.commands) >= self.commands.maxlen:
                raise ValueError("测试队列已满")
            self.commands.append((time.perf_counter(), self.epoch, "pxn_test", {
                "left": left, "right": right, "duration": duration,
                "fadeIn": fade_in, "fadeOut": fade_out,
                "label": str(preset_key or ("fade" if op == "pxn_fade" else "custom")),
            }))
            return {"ok": True}
        elif op == "betop_preview":
            cfg = self.store.config
            reader = self.latest[1]
            if self.inhibit:
                raise ValueError("已紧急停止，请先恢复")
            if not self.worker.is_alive() or reader is None or not _reader_ready(reader):
                raise ValueError("请先连接支持震动的手柄（如北通鲲鹏 50 PC/XInput 模式）")
            if not cfg["gain"] or not (output_gain(cfg, "left") or output_gain(cfg, "right")):
                raise ValueError("请先启用握把震动并确认强度大于 0")
            action_key = str(data.get("action", ""))
            # Validate action_key synchronously so invalid inputs return 400 immediately.
            betop_preview_effect(action_key, cfg)
            if len(self.commands) >= self.commands.maxlen:
                raise ValueError("测试队列已满")
            self.commands.append((time.perf_counter(), self.epoch, "betop_preview", {"action": action_key}))
            return {"ok": True}
        elif op in ("save", "reset"):
            self.store.update(data.get("config", {}), reset=op == "reset")
            self.stop()
        elif op == "import":
            return {"wav": self.store.upload(data["data"])}
        elif op == "wave":
            from .feedback_audio import DLL
            signal = Signal(c.CDLL(str(DLL)))
            mixer = Mixer(signal)
            cfg = self.store.config
            effect = cfg["effects"][data["id"]]
            mixer.play(cfg, effect, 0, self.store.samples, manual=True)
            left, right = [], []
            stride = max(1, effect["ms"] * 48 // 960)
            for i in range(0, effect["ms"], 10):
                mixer.render(cfg, i / 1000, True, False)
                left.extend(signal.block[::stride * 2])
                right.extend(signal.block[1::stride * 2])
            return dict(left=left, right=right)
        elif op == "verify":
            key = self.status.get("endpoint", {}).get("key")
            if not key or not all((key, side) in self.tests for side in ("ch3", "ch4")):
                raise ValueError("请先分别完成声道 3 和 4 的试播")
            self.store.verify(key)
        elif op == "label":
            self.dataset.label(self.clip, data["event"], data["positive"])
        elif op == "remove":
            self.dataset.remove(data["key"])
        elif op == "export":
            return {"path": self.dataset.export(list(self.detector.log))}
        elif op in MOTOR_TESTS or op in ("preview", "rumble", "l2", "r2", "ch3", "ch4", "record"):
            cfg = self.store.config
            reader = self.latest[1]
            if self.inhibit:
                raise ValueError("已紧急停止，请先恢复")
            if not self.worker.is_alive() or reader is None or (
                _reader_kind(reader) in GRIP_DEVICES and not _reader_ready(reader)
            ):
                caps = describe_device_capabilities(self._connected_device, None)
                if self._connected_device is not None and caps.hint:
                    raise ValueError(caps.hint)
                raise ValueError(
                    "请连接支持震动的手柄（DualSense USB/蓝牙 / DualShock 4 / XInput / Switch Pro / Switch 2 Pro USB）并启用手柄映射"
                )
            if op == "preview" and data.get("id") not in cfg["effects"]:
                raise ValueError("请选择触觉素材")
            if op in ("l2", "r2"):
                if not _reader_triggers(reader):
                    raise ValueError("当前手柄不支持自适应扳机（仅 DualSense / DualSense Edge 可用）")
                if not (cfg["gain"] and output_gain(cfg, op)):
                    raise ValueError("请先启用对应扳机和预设，确认强度大于 0")
            if op in MOTOR_TESTS or op in ("ch3", "ch4", "rumble"):
                if op in MOTOR_TESTS and _reader_kind(reader) not in (*GRIP_DEVICES, "dualsense_bt"):
                    raise ValueError("单侧测试需要 XInput、Switch Pro、Switch 2 Pro、DualShock 4 或蓝牙 DualSense 手柄")
                if op in ("ch3", "ch4") and not _reader_hd(reader):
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
                if not cfg["enabled"] or not self.latest[2]:
                    raise ValueError("需先启用反馈并启动星布谷地")
                self.record_at = time.perf_counter() + 6
                self.clip = None
                return {"ok": True}
            if op in ("ch3", "ch4") and not self.status.get("endpoint"):
                raise ValueError("没有匹配的四声道端点")
            if len(self.commands) >= self.commands.maxlen:
                raise ValueError("测试队列已满")
            self.commands.append((time.perf_counter(), self.epoch, op, data))
        else:
            raise ValueError("未知操作")
        return {"ok": True}

    def _error(self, text):
        if not self.errors or self.errors[-1] != text:
            self.errors.append(text)

    def _interrupt(self, reason, detail=""):
        now = time.time()
        if self.interrupts:
            last = self.interrupts[-1]
            if last["reason"] == reason and last["detail"] == detail and now - last["time"] < .5:
                return
        self.interrupts.append(dict(time=now, reason=reason, detail=detail))

    def _record_action(self, effect_id: str, source: str) -> None:
        self.last_action = effect_id
        self.last_action_source = source
        self.last_action_at = time.time()

    def _run(self):
        self.audio = None
        if sys.platform == "win32":
            try:
                k32 = c.WinDLL("kernel32", use_last_error=True)
                k32.GetCurrentThread.restype = c.c_void_p
                k32.SetThreadPriority.argtypes = [c.c_void_p, c.c_int]
                k32.SetThreadPriority(k32.GetCurrentThread(), 1)  # THREAD_PRIORITY_ABOVE_NORMAL
            except OSError:
                pass
        try:
            try:
                self.audio = self.audio_factory()
                signal = Signal(self.audio.lib)
                self.dll_loaded = True
                self.dll_error = ""
            except (AttributeError, OSError) as exc:
                self.dll_loaded = False
                self.dll_error = str(exc)
                self._error("原生音频不可用 " + str(exc))
                if self.audio:
                    self.audio.close()
                self.audio = signal = None
            self.mixer = Mixer(signal)
            self.reader = self.key = None
            self.hd = self.capturing = False
            self.endpoint = {}
            self.capture_status = self.endpoint_status = ""
            self.retry_cap = self.retry_hd = self.next_probe = 0
            self.recording = None
            self.unverified = ""
            self.delay = None
            self.full = 0
            self.audio_clock = None
            deadline = time.perf_counter()
            while not self.done.is_set():
                now = time.perf_counter()
                try:
                    self._tick(now)
                except Exception as exc:
                    self._error(type(exc).__name__ + " " + str(exc))
                    self._interrupt("worker_error", f"{type(exc).__name__}: {exc}")
                    self.stop(True)
                    self._reset()
                    self.done.wait(.1)
                deadline += .01 if self.reader else .05
                after = time.perf_counter()
                if deadline < after - .02:
                    deadline = after
                if self.reader:
                    time.sleep(max(0, deadline - after))
                else:
                    self.done.wait(max(0, deadline - after))
        except Exception as exc:
            self._error("反馈线程停止 " + str(exc))
        finally:
            self.writer.set()
            if self.audio:
                self.audio.close()

    def _reset(self, *, clear_frames=True):
        if self.audio:
            self.audio.stop_render()
            self.audio.stop_capture()
        self.writer.set()
        self.capturing = self.hd = False
        self.audio_clock = None
        self.unverified = ""
        self.recording = None
        self.mixer.clear()
        self.detector.reset()
        self.fallback.reset()
        self.arbiter.reset()
        self.driver.reset()
        self.betop_shaper.reset()
        self._betop_bite = None
        self._calibration = None
        self._pxn_envelope = None
        if clear_frames:
            self.frames.clear()
        self.retry_cap = self.retry_hd = 0

    def _probe(self, now):
        self.next_probe = now + 4
        self.endpoint = {}
        if self.audio:
            try:
                self.endpoint = self.audio.endpoint(self.reader.path)
                self.endpoint_status = self.endpoint["format"]
            except OSError as exc:
                self.endpoint_status = str(exc)
                self._error(self.endpoint_status)
        else:
            self.endpoint_status = "缺少原生音频模块"

    def _play_arbitrated(self, cfg, effect, now, source, *, source_label="audio", gait: int = 0):
        event_id = effect["id"]
        allowed, preempt = self.arbiter.accept(now, event_id, source, active_voices=self.mixer.voices)
        if not allowed:
            return False
        if preempt:
            self.mixer.preempt(preempt)
        betop_on = (
            self._active_device_preset == BETOP_KUNPENG50_ID
            and _reader_kind(self.reader) == "xinput"
        )
        play_eff = effect
        if betop_on:
            variant = ""
            if event_id == "Footstep":
                variant = "FootstepSlow" if gait == 1 else ("FootstepSprint" if gait == 3 else "Footstep")
            play_eff = betop_effect_for(effect, variant=variant)
            if event_id == "FishingBite":
                if not action_gain(cfg, play_eff):
                    return False
                # Schedule exact 150ms hit + 70ms pause + 160ms hit dual-hit envelope!
                self._betop_bite = (now, float(play_eff.get("gain", 1.0)))
            elif event_id == "FishingPull":
                # Smoothly transition remaining FishingBite pulses into FishingPull.
                self._betop_bite = None
        played = self.mixer.play(cfg, play_eff, now, self.store.samples)
        if played:
            self._record_action(event_id, source_label)
        return played

    def _capture(self, pid, now, cfg):
        audio = self.audio
        if not audio:
            self.capture_status = "原生音频不可用"
            return
        if not self.capturing and now < self.retry_cap:
            return
        try:
            if not self.capturing:
                audio.capture(pid)
                self.capturing = True
            pcm = audio.read()
            stats = getattr(audio, "stats", None)
            if stats is not None and stats[0] >= 960:
                blocks = [PCM.from_buffer_copy(pcm)]
                for _ in range(3):
                    if stats[0] < 480:
                        break
                    blocks.append(PCM.from_buffer_copy(audio.read()))
                self.capture_catchups += len(blocks) - 1
            else:
                blocks = (pcm,)
        except OSError as exc:
            unsupported = is_loopback_unsupported_error(exc)
            self.capture_status = (
                "当前 Windows 版本不支持进程回环采音" if unsupported else "进程采集失败 " + str(exc)
            )
            self._error(self.capture_status)
            self._interrupt("loopback_unsupported" if unsupported else "capture_error", str(exc))
            self.retry_cap = self.driver.note_capture_error(now, str(exc), unsupported=unsupported)
            self.capturing = False
            self.audio_clock = None
            self.recording = None
            audio.stop_capture()
            if self.mixer.signal:
                self.mixer.signal.clear()
            self.detector.reset()
            return
        signal = self.mixer.signal
        gait = self.detector.gait
        if self.latest[3]:
            from .sink import USER32
            if USER32 is not None:
                if USER32.GetAsyncKeyState(0x11) & 0x8000:
                    gait = 1
                elif USER32.GetAsyncKeyState(0x02) & 0x8000:
                    gait = 3
        self.capture_status = "正在采集游戏音频"
        effects = cfg["effects"]
        detector, mixer = self.detector, self.mixer
        total = len(blocks)
        remaining_s = min(.12, max(0., stats[0] / 48000.)) if (stats is not None and stats[0] > 0) else 0.
        raw_first = now - remaining_s - (total - 1) * .01
        bt_start = raw_first if self.audio_clock is None else max(self.audio_clock + .01, raw_first)
        max_rms = 0.0
        detect_mode = "audio" if cfg["mode"] == "smart" else cfg["mode"]
        for idx, block_pcm in enumerate(blocks):
            bt = bt_start + idx * .01
            signal.process(block_pcm, cfg["dsp"], gait)
            metrics = signal.metrics
            max_rms = max(max_rms, float(metrics[0]))
            self.impulses += int(metrics[70])
            if self.recording is not None:
                frames, spectrum, peak = self.recording
                frames.extend(block_pcm)
                if metrics[2] > peak:
                    spectrum, peak = metrics[3:67], metrics[2]
                self.recording = (frames, spectrum, peak)
                if len(frames) >= 384000:
                    self.clip = self.recording
                    self.recording = None
            # Recognition must continue for muted actions. Otherwise the raw
            # audio can leak through and a muted takeoff loses its landing.
            stage = {"wait_takeoff": "JumpTakeoff", "airborne": "Landing"}.get(detector.vault.phase)
            stage_effect = effects.get(stage) if stage else None
            if stage_effect is not None and not action_gain(cfg, stage_effect):
                mixer.quiet_until = max(mixer.quiet_until, now + .08)
            prev_fish_phase = detector.fishing.phase
            event = detector.detect(bt, metrics, self.dataset.templates, detect_mode, True)
            if (
                prev_fish_phase == "cast"
                and detector.fishing.phase == "wait"
                and self._active_device_preset == BETOP_KUNPENG50_ID
                and _reader_kind(self.reader) == "xinput"
            ):
                cast_base = effects.get("FishingPull")
                if cast_base is not None and action_gain(cfg, cast_base) > 0:
                    cast_eff = betop_effect_for(dict(cast_base, id="FishingCast"), variant="FishingCast")
                    self._play_arbitrated(cfg, cast_eff, now, SOURCE_AUDIO_CONFIRMED, source_label="audio")
            for key, tool in (("TreeChop", detector.chop), ("MiningHit", detector.mining)):
                if bt < tool.quiet_until:
                    tool_effect = effects.get(key)
                    if tool_effect is not None and action_gain(cfg, tool_effect):
                        mixer.duck = max(mixer.duck, tool.quiet_until)
                    else:
                        mixer.quiet_until = max(mixer.quiet_until, tool.quiet_until)
            if event:
                effect = effects.get(event)
                if effect is None:
                    self._error("缺少触觉素材 " + str(event))
                elif not action_gain(cfg, effect):
                    mixer.quiet_until = max(mixer.quiet_until, now + min(.55, max(.16, effect["ms"] / 1000)))
                else:
                    src = SOURCE_AUDIO_CONFIRMED if event in _AUDIO_CONFIRMED_EVENTS else SOURCE_AUDIO_TEMPLATE
                    self._play_arbitrated(cfg, effect, now, src, source_label="audio")
                if self.on_game_event is not None:
                    try:
                        self.on_game_event(event, self.detector.log[-1]["confidence"])
                    except Exception:
                        pass
        self.audio_clock = bt_start + (total - 1) * .01
        self.driver.note_capture_ok(now, max_rms, float(cfg["dsp"]["gate"]))
        if self.driver.is_audio_silent(now, True):
            self.capture_status = "游戏音频暂时静音"

    def _manual(self, now, cfg):
        while self.commands:
            try:
                created, epoch, op, data = self.commands.popleft()
            except IndexError:
                return
            if epoch != self.epoch or now - created > .25:
                self.dropped += 1
                continue
            if op == "calibrate":
                self.mixer.voices.clear()
                self._betop_bite = None
                self.betop_shaper.reset()
                self._calibration = (
                    data["side"],
                    float(data["level"]),
                    now + float(data.get("duration", 0.30)),
                )
                self._record_action(f"calibrate-{data['side']}-{round(data['level'] * 100)}%", "manual")
                continue
            if op == "pxn_test":
                self._calibration = None
                self._betop_bite = None
                self.mixer.voices.clear()
                dur = max(0.05, min(3.0, float(data["duration"])))
                fi = max(0.0, min(dur, float(data.get("fadeIn", 0.0))))
                fo = max(0.0, min(dur - fi, float(data.get("fadeOut", 0.0)))) if (fi + float(data.get("fadeOut", 0.0)) > dur) else max(0.0, float(data.get("fadeOut", 0.0)))
                self._pxn_envelope = _TimedEnvelope(
                    left=float(data["left"]),
                    right=float(data["right"]),
                    started_at=now,
                    duration=dur,
                    fade_in=fi,
                    fade_out=fo,
                )
                self._record_action("pxn-" + str(data.get("label", "test")), "manual")
                continue
            if op == "betop_preview":
                self._calibration = None
                self.mixer.voices.clear()
                action_key = data["action"]
                effect = betop_preview_effect(action_key, cfg)
                if action_key == "FishingBite":
                    self._betop_bite = (now, float(effect.get("gain", 1.0)))
                else:
                    self._betop_bite = None
                if self.mixer.play(cfg, effect, now, self.store.samples, manual=True):
                    self._record_action(action_key, "manual")
                continue
            self._calibration = None
            effect = cfg["effects"][data["id"]] if op == "preview" else cfg["effects"]["UIConfirm"]
            if op != "preview":
                default_strength, default_duration = (.32, .5) if op in MOTOR_TESTS else (.5, .4)
                strength = max(0., min(.55, float(data.get("strength", default_strength))))
                duration = float(data.get("duration", default_duration))
                ms = int(max(50, min(3000, duration * 1000)))
                effect = dict(effect, id="test-" + op, wave="sine", wav="", hz=100, ms=ms,
                              left=strength, right=strength, attack=5, sustain=1, release=15,
                              trigger="none", repeats=1, gain=1.)
                if op in MOTOR_TESTS or (op == "rumble" and _reader_kind(self.reader) in (*GRIP_DEVICES, "dualsense_bt")):
                    # 快速切换左右测试时取消前一个脉冲，保留混音器的连续输出限时。
                    self.mixer.voices.clear()
                    if op in MOTOR_TESTS:
                        effect["right" if MOTOR_TESTS[op] == "left" else "left"] = 0
                elif op in ("ch3", "ch4"):
                    self.mixer.clear()
                    self.unverified = op
                    effect.update(left=.5 if op == "ch3" else 0, right=.5 if op == "ch4" else 0)
                elif op in ("l2", "r2"):
                    effect.update(trigger=op, left=0, right=0, ms=2000)
            if self.mixer.play(cfg, effect, now, self.store.samples, manual=True):
                self._record_action(effect["id"], "manual")

    def _route(self, want, now):
        if self.hd and not want:
            self.audio.stop_render()
            self.hd = False
        if want and not self.hd and now >= self.retry_hd:
            try:
                actual = self.audio.endpoint(self.reader.path, True)
                if actual != self.endpoint:
                    self.audio.stop_render()
                    raise OSError("音频端点变化，请重新检测")
                self.hd = True
            except OSError as exc:
                self._failed_render(now, exc)

    def _failed_render(self, now, exc):
        self.audio.stop_render()
        self.hd = False
        self.retry_hd = now + 4
        self.endpoint_status = "已降级至传统震动 " + str(exc)
        self._error(self.endpoint_status)
        self._interrupt("render_error", str(exc))
        self.endpoint = {}
        self.next_probe = self.retry_hd

    def _classify_status(self, *, reader, cfg, game_running, pid, fg, decision, motor_error, active):
        """Return (status_code, status_label) distinguishing all 12 required states cleanly."""
        if self.inhibit:
            return "emergency_stopped", "用户已紧急停止"
        if reader is None:
            if self._connected_device is not None and getattr(self._connected_device, "connected", False):
                return "input_only_controller", "仅输入模式（不支持震动）"
            return "no_controller", "等待支持震动的手柄"
        if motor_error:
            return "output_error", "震动输出失败"
        if not cfg["enabled"]:
            return "auto_disabled", "自动反馈已关闭"
        if not game_running:
            return "waiting_game", "等待游戏启动"
        if cfg["pause"] and not fg:
            return "waiting_foreground", "等待游戏进入前台"
        if decision is not None:
            if decision.using_fallback:
                return "using_fallback", "正在使用备用震动"
            if decision.active_driver == "controller":
                return "using_fallback", "手柄动作驱动运行中"
            if decision.active_driver == "unavailable":
                if decision.loopback_unsupported:
                    return "loopback_unsupported", "系统不支持进程采音"
                return "capture_failed", "音频采集失败"
            if self.capturing:
                if decision.audio_silent:
                    return "audio_silent", "游戏音频暂时静音"
                return "capturing_audio", "正在采集游戏音频"
            if decision.loopback_unsupported:
                return "loopback_unsupported", "系统不支持进程采音"
            if not pid:
                return "capture_failed", "游戏进程 PID 未验证"
            if self.capture_status.startswith("进程采集失败"):
                return "capture_failed", "音频采集失败"
        if active:
            return "channel_ready", "震动通道已就绪"
        return "device_connected", "手柄已连接"

    def _tick(self, now):
        stamp, raw_reader, pid, fg = self.latest
        usb_ready = _reader_ready(raw_reader)
        input_age = max(0., now - stamp) if (usb_ready and stamp > 0) else 0.
        timed_out = bool(usb_ready and stamp > 0 and input_age > self.STALE_ABORT_S)
        if usb_ready and not timed_out:
            reader = raw_reader
            lag_ms = round(input_age * 1000, 1)
            if lag_ms > self.max_input_lag_ms:
                self.max_input_lag_ms = lag_ms
            if input_age > self.STALE_WARN_S:
                if not self._stalled:
                    self._stalled = True
                    self.stalls += 1
                    self._interrupt("mapping_stall", f"映射线程延迟 {round(input_age * 1000)} ms（保持连接）")
            else:
                self._stalled = False
        else:
            reader = None
            self._stalled = False
            if timed_out and self.reader is not None:
                self._interrupt("mapping_timeout", f"映射线程超时 {round(input_age * 1000)} ms")
            elif self.reader is not None:
                self._interrupt("reader_lost", "手柄反馈通道已断开或未就绪")

        cfg = self.store.config
        game_running = bool(pid or self._game_running)

        # Brief foreground micro-flicker debounce: only applies when ALREADY live,
        # reader/game/enabled/inhibit are unchanged, and only fg dipped briefly.
        effective_fg = fg
        if fg:
            self._fg_lost_at = None
        elif self._was_live and cfg["pause"] and reader is not None and game_running and cfg["enabled"] and not self.inhibit:
            if self._fg_lost_at is None:
                self._fg_lost_at = now
            if (now - self._fg_lost_at) < self.FG_BLIP_GRACE_S:
                effective_fg = True

        # Determine if gameplay feedback should be live (decoupled from audio PID so
        # controller-action fallback works even when Windows < 20348 or PID is unavailable).
        base_live = bool(reader and cfg["enabled"] and game_running and not self.inhibit and (effective_fg or not cfg["pause"]))
        decision = self.driver.evaluate(
            now=now,
            requested_mode=cfg["mode"],
            allow_fallback=bool(cfg.get("allowFallback", True)),
            auto_recover=bool(cfg.get("autoRecover", True)),
            dll_available=self.audio is not None,
            pid=pid,
            capturing=self.capturing,
        ) if base_live else None
        self._driver_decision = decision

        # In pure audio/event modes without fallback, keep exact historic behavior: require pid.
        if base_live and decision is not None and not decision.want_fallback and not pid:
            live = False
        else:
            live = base_live
        self._was_live = live

        key = (reader, pid if (decision is None or decision.want_audio) else 0, live, self.epoch)
        if key != self.key:
            old_key = self.key
            preserve_frames = bool(live and (old_key is None or old_key[0] in (None, reader)))
            if old_key is not None:
                old_reader, old_pid, old_live, old_epoch = old_key
                if self.epoch != old_epoch:
                    self._interrupt("config_reset", "配置更新或手动复位")
                elif old_live and not live and reader is not None:
                    if not game_running and old_pid:
                        self._interrupt("pid_lost", "游戏进程已退出")
                    elif not fg and cfg["pause"]:
                        self._interrupt("focus_pause", "游戏失去前台暂停")
                    elif not cfg["enabled"]:
                        self._interrupt("disabled", "自动触觉已关闭")
                    elif self.inhibit:
                        self._interrupt("emergency_stop", "已紧急停止")
            self._reset(clear_frames=not preserve_frames)
            if self.reader is not reader:
                self.endpoint = {}
                self.endpoint_status = ""
                self.next_probe = 0
                self.tests.clear()
            self.reader, self.key = reader, key
            if reader and self.connected is not reader and not self.inhibit:
                self.writer.set(reader)
            self.connected = reader

        if not reader:
            caps = describe_device_capabilities(self._connected_device, None)
            code, label = self._classify_status(
                reader=None, cfg=cfg, game_running=game_running, pid=pid, fg=fg,
                decision=None, motor_error="", active=False,
            )
            self.status = dict(
                usb=False, pid=pid, gameRunning=game_running, pidReason=self._pid_reason,
                foreground=fg, capture=label, output="已停止",
                statusCode=code, statusLabel=label,
                activeDriver="unavailable", usingFallback=False, fallbackReason=caps.hint,
                audioSilent=False,
                deviceKind=caps.device_kind, deviceName=caps.name if self._connected_device else "",
                capabilities=caps.as_dict(),
                supportsHd=False, supportsTriggers=False,
            )
            return

        supports_hd = _reader_hd(reader)
        supports_triggers = _reader_triggers(reader)
        device_kind = _reader_kind(reader)
        device_name = _reader_name(reader)
        caps = describe_reader_capabilities(reader, custom_ids=(cfg.get("pxn") or {}).get("customIds", ()))
        dev_key = device_profile_key(self._connected_device, reader)
        active_preset, preset_source = resolve_device_preset(cfg, device=self._connected_device, reader=reader)
        self._active_device_key = dev_key
        self._active_device_preset = active_preset
        self._device_preset_source = preset_source
        betop_active = (device_kind == "xinput" and active_preset == BETOP_KUNPENG50_ID)
        pxn_active = (device_kind == "xinput" and active_preset == PXN_P50S_ID)
        curve = cfg["xinputCurve"]
        boost = device_kind == "xinput" and not betop_active and not pxn_active and (
            curve == "boost" or (curve == "auto" and bool(getattr(reader, "auto_boost", False)))
        )
        if supports_hd:
            if not self.hd and now >= self.next_probe:
                self._probe(now)
        else:
            self.endpoint = {}
            self.endpoint_status = {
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

        # Drain incoming controller frames and feed detector + fallback driver.
        last_frame_state = None
        fresh_frames = []
        fallback_ran = False
        while self.frames:
            try:
                frame = self.frames.popleft()
            except IndexError:
                break
            move_mag = 0.0
            if len(frame) == 7:
                ts, frame_epoch, actions, moving, building, menu, move_mag = frame
                if frame_epoch != self.epoch:
                    continue
            elif len(frame) == 6:
                ts, frame_epoch, actions, moving, building, menu = frame
                if frame_epoch != self.epoch:
                    continue
            else:
                ts, actions, moving, building, menu = frame
            if not live:
                continue
            if now - ts <= self.FRAME_MAX_AGE_S:
                self.detector.context(ts, actions, moving, building, menu)
                last_frame_state = (ts, actions, moving, move_mag, building, menu)
                fresh_frames.append(last_frame_state)
                if decision is not None and decision.want_fallback:
                    fallback_ran = True
                    assist_only = (decision.active_driver == "mixed" and self.capturing)
                    fb_effects = self.fallback.step(
                        now, actions, moving, move_mag, building, menu, cfg, action_gain,
                        assist_only=assist_only,
                    )
                    for eff in fb_effects:
                        self._play_arbitrated(
                            cfg, eff, now, SOURCE_FALLBACK,
                            source_label="controller", gait=self.detector.gait,
                        )
            else:
                self.expired_frames += 1
                self._interrupt("frame_expired", f"动作帧过期 {round((now - ts) * 1000)} ms")

        # Continuous fallback cadence tick (footsteps / held tool) when stick stays held
        # between sparse frames, only while live and frame is fresh.
        if (
            live and last_frame_state is None and decision is not None
            and decision.want_fallback and not self._stalled
            and self.fallback._was_moving
        ):
            # Keep cadence smooth if moving state was active in the immediately preceding tick,
            # but stop immediately if movement window expired (> 180 ms since last moving frame).
            if now > self.detector.until.get("moving", 0):
                self.fallback.step(now, frozenset(), False, 0.0, False, False, cfg, action_gain)

        if self.record_at and now >= self.record_at:
            self.record_at = 0
            if live and pid:
                self.recording = (bytearray(), [], 0)
            else:
                self._error("录制取消，游戏未处于可采集状态")

        # Execute audio capture only when smart driver wants verified game-process audio.
        if live and decision is not None and decision.want_audio and pid:
            self._capture(pid, now, cfg)
            # Re-evaluate decision immediately if capture just failed or recovered on this tick!
            decision = self.driver.evaluate(
                now=now,
                requested_mode=cfg["mode"],
                allow_fallback=bool(cfg.get("allowFallback", True)),
                auto_recover=bool(cfg.get("autoRecover", True)),
                dll_available=self.audio is not None,
                pid=pid,
                capturing=self.capturing,
            )
            self._driver_decision = decision
            # If capture failed on this tick and switched to fallback, replay this tick's
            # fresh controller frames immediately so the user's first action is never missed.
            if not fallback_ran and decision.want_fallback and fresh_frames:
                assist_only = (decision.active_driver == "mixed" and self.capturing)
                for _ts, actions, moving, move_mag, building, menu in fresh_frames:
                    fb_effects = self.fallback.step(
                        now, actions, moving, move_mag, building, menu, cfg, action_gain,
                        assist_only=assist_only,
                    )
                    for eff in fb_effects:
                        self._play_arbitrated(
                            cfg, eff, now, SOURCE_FALLBACK,
                            source_label="controller", gait=self.detector.gait,
                        )
        else:
            if self.capturing and self.audio:
                self.audio.stop_capture()
                self.capturing = False
                self.audio_clock = None
            if not live:
                self.capture_status = (
                    "已紧急停止" if self.inhibit
                    else "自动反馈已关闭" if not cfg["enabled"]
                    else "等待游戏进入前台" if game_running
                    else "等待游戏启动"
                )
            elif decision is not None and decision.using_fallback:
                self.capture_status = decision.fallback_reason or "正在使用手柄动作备用震动"
            elif decision is not None and decision.active_driver == "controller":
                self.capture_status = "手柄动作驱动（未开启进程采音）"
            elif decision is not None and decision.loopback_unsupported:
                self.capture_status = "当前 Windows 版本不支持进程回环采音"
            elif not pid:
                self.capture_status = "游戏进程 PID 未验证"

        fresh_stamp, fresh_reader = self.latest[0], self.latest[1]
        if (self.epoch != key[-1] or fresh_reader is not reader
                or (fresh_stamp > 0 and now - fresh_stamp > self.STALE_ABORT_S)):
            return
        if not self.inhibit:
            self._manual(now, cfg)

        verified = bool(supports_hd and self.endpoint and self.endpoint["key"] == self.store.verified)
        if not self.mixer.voices:
            self.unverified = ""
        want = bool(supports_hd and self.endpoint and (self.unverified or (verified and (live or self.mixer.voices))))
        self._route(want, now)
        if self.unverified and not self.hd:
            self.mixer.clear()
            self.unverified = ""

        audio_bed_live = bool(
            live and not self.unverified and self.capturing
            and (decision is None or decision.active_driver in ("audio", "mixed"))
        )
        out = self.mixer.render(
            cfg, now, self.hd, audio_bed_live,
            pulling=self.detector.fishing.phase == "pull",
            moving=now <= self.detector.until.get("moving", 0),
        )
        # Handle active motor startup calibration pulse (raw duty cycle, zero shaper interference).
        calibrating = False
        if self._calibration is not None:
            cal_side, cal_level, cal_until = self._calibration
            if now >= cal_until or self.inhibit:
                self._calibration = None
            else:
                calibrating = True
                dl = cal_level if cal_side == "left" else 0.0
                dr = cal_level if cal_side == "right" else 0.0
                out = Output(dl * 0.45, dr * 0.45, direct_motors=(dl, dr))

        # Handle active PXN-P50S timed/faded rumble test pulse (single-writer, zero extra threads).
        pxn_testing = False
        if not calibrating and self._pxn_envelope is not None:
            if self.inhibit:
                self._pxn_envelope = None
            else:
                pxn_levels = self._pxn_envelope.evaluate(now)
                if pxn_levels is None:
                    self._pxn_envelope = None
                else:
                    pxn_testing = True
                    pxn_cfg = cfg.get("pxn") or {}
                    p_int = float(pxn_cfg.get("intensity", 1.0))
                    pl = max(0.0, min(1.0, pxn_levels[0] * p_int * float(pxn_cfg.get("leftGain", 1.0)) * (1.0 if output_gain(cfg, "left") > 0 else 0.0)))
                    pr = max(0.0, min(1.0, pxn_levels[1] * p_int * float(pxn_cfg.get("rightGain", 1.0)) * (1.0 if output_gain(cfg, "right") > 0 else 0.0)))
                    out = Output(pl * 0.45, pr * 0.45, direct_motors=(pl, pr))

        if not calibrating and not pxn_testing and device_kind in (*GRIP_DEVICES, "dualsense_bt"):
            test = next((v.effect["id"] for v in self.mixer.voices if v.manual), "")
            left = 0 if test == "test-motorRight" else out.left
            right = 0 if test == "test-motorLeft" else out.right
            if betop_active:
                betop_cfg = cfg["betop"]
                # Check dedicated BETOP Kunpeng 50 dual-hit FishingBite (150ms hit + 70ms pause + 160ms hit)
                bite_direct = None
                if self._betop_bite is not None:
                    b_start, b_gain = self._betop_bite
                    b_elapsed = now - b_start
                    if b_elapsed >= 0.380 or self.inhibit:
                        self._betop_bite = None
                    else:
                        b_env = shape_fishing_bite_dual_hit(b_elapsed)
                        if b_env <= 0.0:
                            # Crisp 70ms silent gap between heavy hit 1 and heavy hit 2!
                            self.betop_shaper.reset()
                            bite_direct = (0.0, 0.0)
                        else:
                            max_o = float(betop_cfg.get("maxOutput", 1.0))
                            g_scale = float(betop_cfg.get("globalGain", 0.80)) * min(1.0, float(cfg["gain"]) / 0.48) * b_gain
                            lg = output_gain(cfg, "left") * float(betop_cfg.get("leftGain", 1.0))
                            rg = output_gain(cfg, "right") * float(betop_cfg.get("rightGain", 1.0))
                            bite_direct = (
                                min(max_o, max(0.0, b_env * g_scale * lg)),
                                min(max_o, max(0.0, b_env * g_scale * rg)),
                            )
                if bite_direct is not None:
                    shaped_l, shaped_r = bite_direct
                else:
                    # Single-stage BETOP ERM shaping (no double compensation with xinputStart/xinputBoost).
                    shaped_l, shaped_r = self.betop_shaper.shape(
                        left, right, now, betop_cfg,
                        allow_hold=not self.inhibit and (live or bool(self.mixer.voices)),
                    )
                if test == "test-motorRight":
                    shaped_l = 0.0
                elif test == "test-motorLeft":
                    shaped_r = 0.0
                out = Output(left, right, direct_motors=(shaped_l, shaped_r))
            elif pxn_active:
                pxn_cfg = cfg.get("pxn") or {}
                p_int = float(pxn_cfg.get("intensity", 1.0))
                p_lg = float(pxn_cfg.get("leftGain", 1.0))
                p_rg = float(pxn_cfg.get("rightGain", 1.0))
                dl = 0.0 if left < 0.015 else min(1.0, (left / 0.45) * p_int * p_lg)
                dr = 0.0 if right < 0.015 else min(1.0, (right / 0.45) * p_int * p_rg)
                if test == "test-motorRight":
                    dl = 0.0
                elif test == "test-motorLeft":
                    dr = 0.0
                out = Output(left, right, direct_motors=(dl, dr))
            elif device_kind == "xinput" and (left or right):
                out = Output(left, right, xinput_start=cfg["xinputStart"], xinput_boost=boost)
            elif device_kind == "dualsense_bt":
                out = Output(left, right, l2=out.l2, r2=out.r2, audio=False)
            else:
                out = Output(left, right)
        elif not calibrating and not pxn_testing and not supports_triggers and (out.l2 != OFF or out.r2 != OFF):
            out = Output(out.left, out.right, audio=out.audio)

        if self.mixer.bg_limit_hits > self._seen_bg_limits:
            self._seen_bg_limits = self.mixer.bg_limit_hits
            self._interrupt("bg_limit", "连续背景达 6 秒，背景冷却 1 秒（独立动作继续触发）")
        if self.mixer.voice_limit_hits > self._seen_voice_limits:
            self._seen_voice_limits = self.mixer.voice_limit_hits
            self._interrupt("voice_limit", "连续动作震动异常达 6 秒，已保护性冷却 1 秒")

        if self.epoch != key[-1] or self.inhibit:
            self.writer.set()
        elif live or self.mixer.voices or self.hd or calibrating or pxn_testing or self._betop_bite is not None:
            self.writer.set(reader, out)
        else:
            if self.writer.desired[0] is not None and self.writer.applied[0] is reader:
                self.writer.set()

        signal = self.mixer.signal
        if self.hd and self.writer.applied[0] is reader and self.writer.applied[1].audio:
            try:
                if not self.audio.write(signal.block):
                    self.full += 1
                elif self.unverified and cfg["gain"] > 0 and max(signal.peak) > .01:
                    self.tests.add((self.endpoint["key"], self.unverified))
            except OSError as exc:
                self._failed_render(now, exc)

        active = live or bool(self.mixer.voices) or calibrating or pxn_testing or self._betop_bite is not None
        self.delay = round((time.perf_counter() - now) * 1000, 3) if active else None
        clip = self.clip
        motor_error = str(getattr(reader, "motor_error", "") or "")
        status_code, status_label = self._classify_status(
            reader=reader, cfg=cfg, game_running=game_running, pid=pid, fg=effective_fg,
            decision=decision, motor_error=motor_error, active=active,
        )
        if self.hd:
            output_label = "音频触觉"
        elif active:
            output_label = (
                "北通鲲鹏 50 · 双马达" if betop_active
                else "莱仕达 PXN-P50S · XInput 双马达" if pxn_active
                else "HD Rumble 2" if device_kind == "switch2_pro"
                else "HD Rumble" if device_kind == "switch_pro"
                else "双马达震动" if device_kind in ("xinput", "ds4")
                else "蓝牙震动与扳机" if device_kind == "dualsense_bt"
                else "传统震动"
            )
        else:
            output_label = "就绪"

        target_motors = (
            [round(out.direct_motors[0], 4), round(out.direct_motors[1], 4)]
            if out.direct_motors is not None
            else [round(float(getattr(reader, "target_left", out.left)), 4), round(float(getattr(reader, "target_right", out.right)), 4)]
        )
        written_motors = [
            round(float(getattr(reader, "written_left", 0.0)), 4),
            round(float(getattr(reader, "written_right", 0.0)), 4),
        ]
        vid_val = int(getattr(reader, "vid", 0) or getattr(self._connected_device, "vid", 0) or 0)
        pid_val = int(getattr(reader, "pid", 0) or getattr(self._connected_device, "pid", 0) or 0)
        xinput_slot = getattr(reader, "index", None) if device_kind == "xinput" else None
        activity_val = int(getattr(reader, "activity", getattr(self._connected_device, "activity", 0)) or 0)

        self.status = dict(
            usb=True,
            pid=pid,
            gameRunning=game_running,
            pidReason=self._pid_reason,
            foreground=effective_fg,
            endpoint=self.endpoint,
            deviceKind=device_kind,
            deviceName=device_name,
            deviceKey=dev_key,
            activeDevicePreset=active_preset,
            devicePresetSource=preset_source,
            betopActive=betop_active,
            pxnActive=pxn_active,
            calibrating=calibrating,
            vid=f"0x{vid_val:04X}" if vid_val else "",
            pidHex=f"0x{pid_val:04X}" if pid_val else "",
            xinputSlot=xinput_slot,
            targetMotors=target_motors,
            writtenMotors=written_motors,
            xinputSetCode=getattr(reader, "last_xinput_code", None),
            writeErrors=int(getattr(reader, "write_error_count", 0) or 0),
            suspectedVirtual=bool(device_kind == "xinput" and activity_val == 0),
            capabilities=caps.as_dict(),
            motorError=motor_error,
            xinputBoost=boost,
            supportsHd=supports_hd,
            supportsTriggers=supports_triggers,
            format=self.endpoint_status,
            verified=verified,
            capturing=self.capturing,
            capture=self.capture_status,
            output=output_label,
            statusCode=status_code,
            statusLabel=status_label,
            activeDriver=decision.active_driver if decision is not None else (
                "paused" if not cfg["enabled"] or self.inhibit else cfg["mode"]
            ),
            usingFallback=bool(decision and decision.using_fallback),
            fallbackReason=decision.fallback_reason if decision is not None else "",
            audioSilent=bool(decision and decision.audio_silent),
            voices=[v.effect["id"] for v in self.mixer.voices],
            fishing=self.detector.fishing.phase,
            vault=self.detector.vault.phase,
            gait=int(signal.metrics[68]) if signal and self.capturing else 0,
            impulses=self.impulses,
            period=round(signal.metrics[69]) if signal and self.capturing else 0,
            stats=list(self.audio.stats) if self.audio and self.capturing else [],
            full=self.full,
            processingMs=self.delay,
            recording=bool(self.record_at) or self.recording is not None,
            clip=bool(clip),
            rms=signal.metrics[0] if signal and audio_bed_live else None,
            spectrum=signal.metrics[3:67] if signal and self.capturing else [],
            left=signal.block[::8] if signal and active else [],
            right=signal.block[1::8] if signal and active else [],
            clipWave=list(memoryview(clip[0]).cast("h")[::1200]) if clip else [],
            clipSpectrum=clip[1] if clip else [],
        )
