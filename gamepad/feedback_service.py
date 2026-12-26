"""Application boundary for Petit Planet feedback. No hardware calls from HTTP or input."""
from collections import deque
import ctypes as c
import sys
import threading
import time

from .betop_kunpeng50 import BetopMotorShaper
from .feedback_audio import Audio, CAPTURE_RING_FRAMES, windows_audio_capabilities
from .feedback_capture import (
    process_audio_capture,
    stop_inactive_capture,
    update_recording_lifecycle,
)
from .feedback_config import Presets, action_gain
from .feedback_device import Writer
from .feedback_diag import run_diagnostics
from .feedback_driver_state import (
    GRIP_DEVICES,
    MOTOR_TESTS,
    build_connected_status,
    build_disconnected_status,
    classify_status,
    reader_hd as _reader_hd,
    reader_kind as _reader_kind,
    reader_name as _reader_name,
    reader_ready as _reader_ready,
    reader_triggers as _reader_triggers,
    resolve_active_reader,
    resolve_live_and_decision,
    sync_session_state,
)
from .fishing_vision import FishingVision, NEXT
from .feedback_events import Dataset, Detector
from .feedback_fallback import (
    ActionEventArbiter,
    ControllerActionFallback,
    SOURCE_FALLBACK, SOURCE_AUDIO_CONFIRMED,
    SmartDriverController,
)
from .feedback_manual import dispatch_command, run_manual_commands
from .feedback_mixer import Mixer, Signal
from .feedback_state import resolve_gate
from .feedback_tuning import (
    DualSenseMotorShaper,
    prepare_arbitrated_effect,
    resolve_device_context,
    shape_device_output,
)


class FeedbackService:
    # Keep USB haptics connected across brief mapping-thread stalls; only drop
    # on true reader disconnect or an actual mapping-thread hang (>= 2.5 s).
    STALE_WARN_S = .20
    STALE_ABORT_S = 2.50
    FRAME_MAX_AGE_S = .45
    # Stop gameplay output at menu entry. Brief overlays must not clear
    # the pending cast, reel, jump or landing before the next audio cue.
    MENU_CANCEL_SECONDS = .45
    # Absorb brief Windows focus micro-flickers (toast / overlay / Alt-Tab edge)
    # without tearing down capture or losing active fishing/jump detector state.
    FG_BLIP_GRACE_S = .22

    def __init__(self, store=None, audio_factory=Audio, on_game_event=None, os_caps=None):
        self.store = store or Presets()
        self.dataset = Dataset(self.store.root)
        self.detector = Detector()
        self.vision = FishingVision(self.store.root)
        self._fish_played = {}
        self._paused_bite = None
        self._fish_pending = {}  # 已识别但尚未能够输出的有效钓鱼事件
        self._gate_allowed = True
        self.last_decision = {}
        self._render_config = self.store.config
        self.input_diagnostics = {}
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
        self.dualsense_shaper = DualSenseMotorShaper()
        self._betop_bite = None      # (started_at, effect_gain)
        self._calibration = None     # (side, level, until)
        self._pxn_envelope = None    # _TimedEnvelope for PXN-P50S duration/fade tests
        self._active_device_preset = "generic_xinput"
        self._device_preset_source = "auto"
        self._active_device_key = ""
        self._frame_reader = None
        self.frames = deque(maxlen=128)
        self.commands = deque(maxlen=16)
        self.errors = deque(maxlen=12)
        self.interrupts = deque(maxlen=24)
        self.writer = Writer()
        self.done = threading.Event()
        self.worker = threading.Thread(target=self._run, name="petitpad-feedback", daemon=True)
        self.status = {}
        self.record_at = 0
        self._recording_started_at = 0.0
        self.clip = None
        self.epoch = 0
        self.inhibit = False
        self.latest = (0, None, 0, False)
        self._game_running = False
        self._pid_reason = "no_window"
        self._menu_state = False
        self._ui_screen = False
        self._recent_action_at = 0.0
        self._last_gate_key = None
        self._last_actions = frozenset()
        self._game_state = "gameplay"
        self._gate_reason = ""
        self._halt_reason = ""
        self._menu_debounce_since = None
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
        self._continuous_seconds = 0.0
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
        self.audio_dropped_frames = 0
        self._audio_full_streak = 0
        # 实时归一化震动强度（0.0..1.0），供右摇杆动态轴向噪声抑制器无锁读取。
        self.active_rumble_level = 0.0

    def start(self):
        self.writer.thread.start()
        self.worker.start()

    def set_connected_device(self, device, game=None):
        """Record connected device metadata even when no feedback writer is ready (e.g. WinMM)."""
        self._connected_device = device
        if isinstance(game, dict):
            self._game_running = bool(game.get("game_running", False) or game.get("game_pid", 0))
            self._pid_reason = str(game.get("game_pid_reason", "") or ("ok" if game.get("game_pid") else "no_window"))

    def publish(self, reader, game, actions, moving, building, menu, *, move_mag=0.0, device=None, physical_tool=None, tool_timing=None):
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
        if reader is not self._frame_reader:
            self.frames.clear()
            self._frame_reader = reader
        self.latest = (now, reader, pid, fg)
        self._menu_state = bool(menu)
        self._ui_screen = bool(building)
        # 明确动作输入证据：用于智能模式长期静默时的安全降级，绝不凭空产生震动。
        if actions or moving:
            self._recent_action_at = now
        if self.store.config["enabled"] and reader and not self.inhibit:
            self.frames.append((now, self.epoch, actions, bool(moving), bool(building), bool(menu), float(move_mag), physical_tool, tool_timing))

    def invalidate(self):
        self.active_rumble_level = 0.0
        self._frame_reader = None
        self._menu_debounce_since = None
        self._menu_state = False
        self._active_device_key = ""
        self._active_device_preset = self.store.config.get("devicePreset", "auto")
        self._device_preset_source = "manual" if self._active_device_preset != "auto" else "auto"
        if self.latest[1] is not None:
            previous = self.latest[1]
            self.latest = (0, None, 0, False)
            self.stop(previous=previous)

    def stop(self, emergency=False, *, previous=None):
        self.active_rumble_level = 0.0
        self._menu_debounce_since = None
        self.vision.cancel()
        self.record_at = 0
        self._recording_started_at = 0.0
        if emergency:
            self.inhibit = True
        self._fg_lost_at = None
        self._was_live = False
        self._betop_bite = None
        self._calibration = None
        self._pxn_envelope = None
        self.betop_shaper.reset()
        self.dualsense_shaper.reset()
        self.continuous_reset()
        self._paused_bite = None
        self.epoch += 1
        self.commands.clear()
        self.frames.clear()
        # Stop synthesized output immediately and clear voices so neither the
        # HID writer nor the HD audio renderer can replay a stale pulse.
        # Native buffers are cleared by the worker thread on the next tick.
        try:
            self.mixer.clear(clear_buffers=False)
        except TypeError:
            self.mixer.clear()
        except Exception:
            pass
        targets = []
        for candidate in (
            previous, self.reader, self.latest[1], self.connected,
            self.writer.desired[0], self.writer.applied[0],
        ):
            if candidate is not None and all(candidate is not existing for existing in targets):
                targets.append(candidate)
        if emergency or targets:
            # force_stop also works when internal state already shows RESET:
            # explicit stop-all must still write RESET to every reachable device.
            self.writer.force_stop(targets)
        else:
            self.writer.set()

    def continuous_reset(self):
        self._continuous_seconds = 0.0

    def _manual_active(self) -> bool:
        return (any(v.manual for v in self.mixer.voices)
                or self._calibration is not None or self._pxn_envelope is not None)

    def _halt_gameplay(self, reason: str, reader=None) -> None:
        """Immediate, reliable cleanup when gameplay feedback must stop."""
        self.active_rumble_level = 0.0
        self.vision.cancel()
        self._paused_bite = None
        self._betop_bite = None
        self.mixer.halt_gameplay()
        # 明确停止/稳定菜单时，等待输出的事件也必须失效，不能稍后补震。
        self._fish_pending.clear()
        # 状态清理原因进入诊断快照，不新增 interrupt 以免打乱既有中断诊断顺序。
        self._halt_reason = reason
        targets = []
        for candidate in (reader, self.reader, self.writer.applied[0], self.latest[1]):
            if candidate is not None and all(candidate is not t for t in targets):
                targets.append(candidate)
        if targets:
            self.writer.force_stop(targets)

    def close(self):
        self.stop(True)
        self.done.set()
        if self.worker.is_alive():
            self.worker.join(2.5)
        self.vision.close()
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
            protectionHits=self._seen_bg_limits + self._seen_voice_limits,
            continuousVibrationSeconds=round(float(self._continuous_seconds), 3),
            driverMode=self.store.config.get("mode", "smart"),
            outputProtocol=str((self.status.get("capabilities") or {}).get("outputProtocol") or self.status.get("outputProtocol") or ""),
            outputPath=str(self.status.get("outputPath") or ""),
            stopFailures=self.writer.stop_failures,
            stopAttempts=self.writer.stop_attempts,
            stopRetrying=self.writer.retrying_stops,
            pendingStops=self.writer.pending_stop_count(),
            lastStop=dict(self.writer.last_stop) if self.writer.last_stop else None,
            lastStopOk=(self.writer.last_stop or {}).get("ok"),
            lastStopAt=(self.writer.last_stop or {}).get("at", 0.0),
            lastStopError=(self.writer.last_stop or {}).get("error", ""),
            interrupts=list(self.interrupts)[-12:],
            # —— v2.0.7 深度修复：诊断必须区分软件内部状态与实际写入状态 ——
            gameState=self._game_state,
            gateReason=self._gate_reason,
            haltReason=self._halt_reason,
            unresolvedStops=self.writer.unresolved_stops,
            stopPhase=(self.writer.stop_state(self.reader) or {}).get("phase", ""),
            encodedMotors=[self.writer.last_encoded[0], self.writer.last_encoded[1]],
            deviceGeneration=(getattr(self.reader, "connection_generation", 0)
                              if isinstance(getattr(self.reader, "connection_generation", 0), (int, float))
                              else 0),
            deviceLimitHits=self.writer.device_limit_hits,
            protectionLatched=bool(self.mixer.bg_latch or self.mixer.voice_latch),
            rearmReason=self.mixer.rearm_reason,
            fishingPhase=self.detector.fishing.phase,
            fishingVision=self.vision.state(),
            fishingSession=self.detector.fishing.session,
            lastDecision=self.last_decision,
            renderer=_reader_kind(self.reader) if self.reader else "",
            switchInit=getattr(self.reader, "switch_status", ""),
            forcedWrites=self.writer.forced_writes,
            neutralRepeatAttempts=self.writer.neutral_repeat_attempts,
            neutralRepeatFailed=self.writer.neutral_repeat_failed,
            switchStopAttempts=getattr(self.reader, "switch_stop_attempts", 0),
            switchStopSuccesses=getattr(self.reader, "switch_stop_successes", 0),
            outputAttempts=getattr(self.reader, "output_attempts", None),
            reportHz=sum(t > time.monotonic()-1 for t in getattr(self.reader, "_output_times", ())),
            minReportMs=getattr(self.reader, "output_min_gap_ms", None),
            fishingResetReason=self.detector.fishing.reset_reason,
            fishingCastRecognized=self.detector.fishing.cast_recognized,
            fishingBiteRecognized=self.detector.fishing.bite_recognized,
            fishingPullRecognized=self.detector.fishing.pull_recognized,
            fishingEvidence=self.detector.fishing.evidence,
            fishingCastSource=self.detector.fishing.cast_source,
            fishingEvidenceReason=self.detector.fishing.evidence_reason,
            fishingPendingEvents=list(self._fish_pending),
            # —— 本轮兼容性最终修复诊断 ——
            stopTotalBudget=getattr(self.writer, "_stop_total", {}).get(
                id(self.reader), (0, 0))[1] if self.reader else 0,
            hardwareMayBeActive=bool(getattr(self.reader, "hardware_may_be_active", False)),
            nonzeroWriteUncertain=bool(getattr(self.reader, "nonzero_write_uncertain", False)),
            switchInitMode=getattr(self.reader, "switch_init_mode", ""),
            emergencyHold=bool(self.mixer.emergency_hold),
            confirmedGrants=list(self.mixer._confirmed_grant),
            xinputProfileSource=getattr(self, "_xinput_profile_source", ""),
            # 调度完成 ≠ 实际提交：四声道写满时不得继续标记钓鱼阶段已反馈。
            audioDroppedFrames=self.audio_dropped_frames,
            audioFullStreak=self._audio_full_streak,
            feedbackCompleted=dict(self._fish_played),
            audioDegradeReason=str(
                (self._driver_decision.fallback_reason if self._driver_decision else "") or ""),
            lastException=str(self.writer.last_error or (self.errors[-1] if self.errors else "")),
        )
        if self.input_diagnostics:
            result["inputDiagnostics"] = self.input_diagnostics
        if full:
            cfg = dict(self.store.config)
            cfg.pop("ambient", None)
            cfg["tracks"] = {k:v for k,v in cfg["tracks"].items() if k != "Environment"}
            cfg["dsp"] = {k:v for k,v in cfg["dsp"].items() if k != "background"}
            result.update(config=cfg, samples=self.dataset.items)
        return result

    def diagnose(self, daemon_snap=None):
        return run_diagnostics(self, daemon_snap=daemon_snap, os_caps=self.os_audio)

    def command(self, op, data):
        return dispatch_command(self, op, data)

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
            self._recording_started_at = 0.0
            self.unverified = ""
            self.delay = None
            self.full = 0
            self.audio_dropped_frames = 0
            self._audio_full_streak = 0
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

    def _reset(self, *, clear_frames=True, reset_driver=True):
        self.active_rumble_level = 0.0
        self._menu_debounce_since = None
        if self.audio:
            self.audio.stop_render()
            self.audio.stop_capture()
        self.writer.set()
        self.capturing = self.hd = False
        self.audio_clock = None
        self.unverified = ""
        self.recording = None
        self._recording_started_at = 0.0
        self.mixer.clear()
        self.dualsense_shaper.reset()
        self.continuous_reset()
        self.detector.reset()
        self.vision.cancel()
        self._fish_played.clear()
        self._fish_pending.clear()
        self._paused_bite = None
        self.fallback.reset()
        self.arbiter.reset()
        if reset_driver:
            self.driver.reset()
            self.retry_cap = 0
        self.betop_shaper.reset()
        self._betop_bite = None
        self._calibration = None
        self._pxn_envelope = None
        if clear_frames:
            self.frames.clear()
        self.retry_hd = 0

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
        self.last_decision = dict(event=event_id, source=source_label, gain=action_gain(cfg, effect),
                                  reason="开关、分组静音或零强度")
        if not action_gain(cfg, effect):
            return False
        fish = self.detector.fishing
        fishing_event = event_id in ("FishingCast", "FishingBite", "FishingPull")
        if fishing_event and not getattr(self, "_gate_allowed", True):
            # 短暂菜单 / 失焦波动期间不要提前标记"已反馈"。事件保留到状态
            # 恢复且仍在时效和阶段内时再输出，避免咬钩被永久吞掉。
            self._fish_pending[event_id] = (fish.session, now, now + .65)
            self.last_decision["reason"] = "等待输出状态恢复"
            return False
        if fishing_event and fish.session:
            if self._fish_played.get(event_id) == fish.session:
                self.last_decision["reason"] = "本次钓鱼阶段已反馈"
                return False
        allowed, preempt = self.arbiter.accept(now, event_id, source, active_voices=self.mixer.voices)
        if not allowed:
            self.last_decision["reason"] = "事件去重"
            return False
        previous_bite = self._betop_bite
        play_eff = prepare_arbitrated_effect(self, cfg, effect, now, gait=gait)
        if play_eff is None:
            return False
        if source == SOURCE_AUDIO_CONFIRMED:
            self.mixer.confirm_new_event(event_id, now)
        played = self.mixer.play(cfg, play_eff, now, self.store.samples)
        self.last_decision["reason"] = ("已调度" if played else
            "持续保护" if (self.mixer.voice_latch or
                       (event_id in self.mixer.quarantined
                        and now < self.mixer.quarantine_until.get(event_id, now))) else "冷却或优先级限制")
        if played:
            if event_id in ("FishingCast", "FishingBite", "FishingPull"):
                self._fish_played[event_id] = fish.session
            self.mixer.preempt(set(preempt) - {event_id})
            self._record_action(event_id, source_label)
        elif event_id == "FishingBite":
            self._betop_bite = previous_bite
        return played

    def _vision_tick(self, cfg, now, enabled):
        fish = self.detector.fishing
        phase = fish.phase
        age = now - fish.since
        if fish.expire(now):
            self.vision.cancel()
            return
        if not enabled or not cfg["fishingVision"] or phase not in NEXT:
            if self.vision.job:
                self.vision.cancel()
            return
        key = (self.epoch, fish.session, phase, fish.since)
        # 提前出现但仍持续显示的高置信度图标必须保留到上下文有效窗口，
        # 不能因为服务层尚未满足时间条件就被请求函数提前消费。
        if not self.vision.request(key, phase, now,
                                   max_age=1.5 if phase == "wait" else .14):
            return
        if (phase == "wait" and age < .7) or age < .06:
            return
        # 只有上下文、阶段和会话仍然有效时才消费候选结果。
        self.vision.consume()
        dest, event = NEXT[phase]
        fish.enter(dest, now)
        flag = {"cast": "cast_recognized", "wait": "bite_recognized",
                "reel": "pull_recognized"}[phase]
        setattr(fish, flag, True)
        fish.evidence = "confirmed"
        fish.evidence_reason = "画面图标确认：" + phase
        if phase == "cast":
            fish.cast_source = "vision"
        self._play_arbitrated(cfg, cfg["effects"][event], now, SOURCE_AUDIO_CONFIRMED,
                              source_label="vision")
        self.last_decision["confidence"] = self.vision.score

    # 事件允许输出的钓鱼阶段。阶段已经推进（例如咬钩等待期间玩家已收线）
    # 时，旧事件即使仍在时效内也不得补发（问题5）。
    FISHING_EVENT_PHASES = {
        "FishingCast": frozenset(("cast", "wait")),
        "FishingBite": frozenset(("wait", "hooked")),
        "FishingPull": frozenset(("reel", "pull")),
    }

    def _pause_bite(self, now, cfg):
        fish = self.detector.fishing
        if not fish.confirmed or fish.phase != "hooked":
            return None
        for voice in self.mixer.voices:
            if (not voice.manual and voice.effect["id"] == "FishingBite"
                    and voice.position < voice.effect["ms"] * 48):
                return (fish.session, now, voice, self._betop_bite, cfg)
        return None

    @staticmethod
    def _bite_config_compatible(original: dict, current: dict) -> bool:
        """Only a change to the bite itself or its output path invalidates a pause.

        Saving an unrelated effect (for example Walk.gain) must not eat the
        remaining bite frames. Configuration objects are replaced wholesale by
        the settings API, so object identity is not a valid signal.
        """
        for key in ("enabled", "gain", "grips", "outputs", "betop"):
            if original.get(key) != current.get(key):
                return False
        old_effect = original.get("effects", {}).get("FishingBite")
        new_effect = current.get("effects", {}).get("FishingBite")
        if old_effect != new_effect:
            return False
        track = (new_effect or {}).get("track")
        if track is not None:
            if original.get("tracks", {}).get(track) != current.get("tracks", {}).get(track):
                return False
        return True

    def _resume_bite(self, now, cfg, gate):
        if self._paused_bite is None:
            return
        session, paused, voice, betop, original = self._paused_bite
        fish = self.detector.fishing
        self._paused_bite = None
        if (now - paused >= .20 or not self._bite_config_compatible(original, cfg)
                or self.inhibit or fish.session != session or fish.phase != "hooked"
                or not fish.confirmed or self.mixer.emergency_hold
                or self.mixer.bg_latch or self.mixer.voice_latch):
            return
        if gate.state in ("menu", "ui"):
            self._paused_bite = (session, paused, voice, betop, original)
        elif gate.allow_gameplay and not self._menu_state:
            # Preserve DSP position/history and vendor pulse timing. Do not
            # rewind the attack or consume a second event for this session.
            voice.started += now - paused
            self.mixer.voices.append(voice)
            self.mixer.voices.sort(key=lambda v: -v.priority)
            if betop:
                self._betop_bite = (betop[0] + now - paused, betop[1])

    def _flush_pending_fishing(self, cfg, now):
        """Recover recognized fishing feedback briefly blocked by UI/focus flicker."""
        if not self._fish_pending or not getattr(self, "_gate_allowed", True):
            return
        fish = self.detector.fishing
        for event_id, pending in list(self._fish_pending.items()):
            session = pending[0]
            deadline = pending[2] if len(pending) > 2 else 0
            effect = cfg["effects"].get(event_id)
            allowed_phases = self.FISHING_EVENT_PHASES.get(event_id, frozenset())
            phase_ok = fish.phase in allowed_phases
            stale = (now > deadline or session != fish.session or fish.phase == "idle"
                     or not phase_ok or not fish.confirmed or self._menu_state)
            if stale or effect is None or not action_gain(cfg, effect):
                self._fish_pending.pop(event_id, None)
                continue
            if self._play_arbitrated(cfg, effect, now, SOURCE_AUDIO_CONFIRMED,
                                     source_label="deferred"):
                self._fish_pending.pop(event_id, None)

    def _capture(self, pid, now, cfg):
        process_audio_capture(self, pid, now, cfg)

    def _manual(self, now, cfg):
        run_manual_commands(self, now, cfg)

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
        return classify_status(
            self, reader=reader, cfg=cfg, game_running=game_running, pid=pid,
            fg=fg, decision=decision, motor_error=motor_error, active=active,
        )

    def _drain_frames(self, now, cfg, live, decision):
        last_frame_state = None
        fresh_frames = []
        fallback_ran = False
        while self.frames:
            try:
                frame = self.frames.popleft()
            except IndexError:
                break
            move_mag = None
            physical_tool = None
            tool_timing = frame[8] if len(frame) == 9 else None
            if len(frame) in (7, 8, 9):
                ts, frame_epoch, actions, moving, building, menu, move_mag = frame[:7]
                if len(frame) >= 8:
                    physical_tool = frame[7]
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
                # 真实输入帧约 120 Hz：短暂鼠标显示 / UI 波动不得被误判为
                # 退出游戏或结束钓鱼；持续菜单仍会可靠取消（状态门控另行立即归零）。
                if menu:
                    if self._menu_debounce_since is None:
                        self._menu_debounce_since = ts
                    preserve_fishing = ts - self._menu_debounce_since < self.MENU_CANCEL_SECONDS
                else:
                    self._menu_debounce_since = None
                    preserve_fishing = False
                old_phase = self.detector.fishing.phase
                self.detector.context(ts, actions, moving, building, menu, move_mag,
                                      preserve_fishing=preserve_fishing, physical_tool=physical_tool,
                                      tool_timing=tool_timing)
                if old_phase != "idle" and self.detector.fishing.phase in ("idle", "aim"):
                    self.mixer.preempt(("FishingCast", "FishingBite", "FishingPull"))
                    self._betop_bite = None
                    self._fish_pending.clear()
                # 普通工具长按只能建立候选，不能冒充确定的抛竿事件。
                # 抛竿必须由已确认的音频或画面证据触发；咬钩/拉扯同理。
                # 无法判断工具时仍可走普通工具反馈（受工具开关控制）。
                gait = self.detector.gait
                last_frame_state = (ts, actions, moving, move_mag, building, menu, gait)
                fresh_frames.append(last_frame_state)
                if decision is not None and decision.want_fallback:
                    fallback_ran = True
                    assist_only = (decision.active_driver == "mixed" and self.capturing)
                    fb_effects = self.fallback.step(
                        now, actions, moving, move_mag, building, menu, cfg, action_gain,
                        assist_only=assist_only, gait=gait,
                    )
                    for eff in fb_effects:
                        self._play_arbitrated(
                            cfg, eff, now, SOURCE_FALLBACK,
                            source_label="controller", gait=gait,
                        )
            else:
                self.expired_frames += 1
                self._interrupt("frame_expired", f"动作帧过期 {round((now - ts) * 1000)} ms")

        if (
            live and last_frame_state is None and decision is not None
            and decision.want_fallback and not self._stalled
            and self.fallback._was_moving
        ):
            if now > self.detector.until.get("moving", 0):
                self.fallback.step(now, frozenset(), False, 0.0, False, False, cfg, action_gain)
        if (not last_frame_state and now > self.detector.until.get("moving", 0)) or (cfg["pause"] and not self.latest[3]):
            self.detector.gait = 0
        return fresh_frames, fallback_ran

    def _tick(self, now):
        reader, pid, fg = resolve_active_reader(self, now)
        cfg = self.store.config
        # 本帧之前已经真正反馈过的阶段；四声道写满时只撤销本帧的新标记。
        completed_before = dict(self._fish_played)
        game_running = bool(pid or self._game_running)
        action_evidence = (now - self._recent_action_at) < .6
        effective_fg, live, decision = resolve_live_and_decision(
            self, now=now, reader=reader, pid=pid, fg=fg, game_running=game_running, cfg=cfg,
            action_evidence=action_evidence,
        )
        key = sync_session_state(
            self, reader=reader, pid=pid, fg=fg, game_running=game_running, live=live, cfg=cfg,
        )
        gate = resolve_gate(
            reader=reader, cfg=cfg, game_running=game_running,
            foreground=effective_fg, menu=self._menu_state,
            ui_screen=self._ui_screen, inhibit=self.inhibit,
            moving=bool(self.detector.gait), manual_active=self._manual_active(),
        )
        self._game_state, self._gate_reason = gate.state, gate.reason
        self._gate_allowed = bool(gate.allow_gameplay and not self._menu_state)
        gate_key = (gate.state, id(reader) if reader is not None else None)
        if gate_key != self._last_gate_key:
            # 明确状态变化既是清理残留的依据，也是解除保护闩锁的合法依据。
            previous_state = self._last_gate_key[0] if self._last_gate_key else None
            self.mixer.rearm("状态变化：" + gate.state)
            if (gate.force_zero and previous_state in
                    ("gameplay", "idle", "moving", "manual_test")):
                paused = self._pause_bite(now, cfg) if gate.state in ("menu", "ui") else None
                self._halt_gameplay(gate.reason, reader)
                self._paused_bite = paused
            self._last_gate_key = gate_key

        if not reader:
            self.active_rumble_level = 0.0
            if self.vision.job:
                self.vision.cancel()
            self.status = build_disconnected_status(
                self, cfg=cfg, game_running=game_running, pid=pid, fg=fg,
            )
            return

        if self._render_config is not cfg:
            # Reconcile on the worker. A settings save must not reset recognition,
            # discard other voices or replay the edge of a held tool.
            old = self._render_config
            changed = {k for k, effect in cfg["effects"].items()
                       if old["effects"].get(k) != effect or
                       action_gain(old, old["effects"][k]) != action_gain(cfg, effect)}
            changed.update(k for k, eff in cfg["effects"].items()
                           if k not in ("FishingBite", "FishingCast", "FishingPull")
                           and old["tracks"][eff["track"]] != cfg["tracks"][eff["track"]])
            # Cancel previews of an action switched off during playback,
            # without cutting unrelated voices or hardware diagnostics.
            muted = {k for k in changed if not action_gain(cfg, cfg["effects"][k])}
            affected = any(v.effect["id"] in changed for v in self.mixer.voices)
            self.mixer.preempt(changed)
            if muted:
                self.mixer.voices = [v for v in self.mixer.voices if v.effect["id"] not in muted]
            for action_id in changed:
                self.mixer.cooldown.pop(action_id, None)
            if "FishingBite" in changed:
                self._betop_bite = None
            if affected or any(old[k] != cfg[k] for k in ("gain", "outputs", "betop", "grips")):
                self.betop_shaper.reset()
                self.dualsense_shaper.reset()
            # 动作被关闭/静音，或某一侧握把/全局强度被关闭时，必须按侧丢弃
            # 设备写入线程中尚未发送的短脉冲峰值；否则已关闭的动作或单侧马达
            # 会在发送窗口内被补发（问题4）。另一侧仍可继续完成自己的合法峰值。
            def motor_allowed(side: str) -> bool:
                channel = cfg["outputs"][side]
                return bool(cfg.get("gain", 0) > 0 and cfg.get("grips", True)
                            and channel["enabled"] and channel["gain"] > 0)

            left_ok, right_ok = motor_allowed("left"), motor_allowed("right")
            if muted or not (left_ok and right_ok):
                self.writer.cancel_pending_pulse(left=left_ok, right=right_ok)
            self._render_config = cfg
        ctx = resolve_device_context(self, reader, cfg, now)
        fresh_frames, fallback_ran = self._drain_frames(now, cfg, live, decision)
        if fresh_frames:
            current_actions = frozenset(fresh_frames[-1][1])
            if current_actions - self._last_actions:
                self.mixer.rearm("有效动作边沿")
            self._last_actions = current_actions
        update_recording_lifecycle(self, now=now, live=live, pid=pid, decision=decision)

        # Execute audio capture only when smart driver wants verified game-process audio.
        if live and decision is not None and decision.want_audio and pid:
            self._capture(pid, now, cfg)
            decision = self.driver.evaluate(
                now=now,
                requested_mode=cfg["mode"],
                allow_fallback=bool(cfg.get("allowFallback", True)),
                auto_recover=bool(cfg.get("autoRecover", True)),
                dll_available=self.audio is not None,
                pid=pid,
                capturing=self.capturing,
                action_evidence=action_evidence,
            )
            self._driver_decision = decision
            if self.recording is not None and not decision.want_audio:
                self.recording = None
                self._recording_started_at = 0.0
                self._error("录制已中止，游戏音频采集已切换至备用驱动")
            if not fallback_ran and decision.want_fallback and fresh_frames:
                assist_only = (decision.active_driver == "mixed" and self.capturing)
                for _ts, actions, moving, move_mag, building, menu, gait in fresh_frames:
                    fb_effects = self.fallback.step(
                        now, actions, moving, move_mag, building, menu, cfg, action_gain,
                        assist_only=assist_only, gait=gait,
                    )
                    for eff in fb_effects:
                        self._play_arbitrated(
                            cfg, eff, now, SOURCE_FALLBACK,
                            source_label="controller", gait=gait,
                        )
        else:
            stop_inactive_capture(
                self, live=live, pid=pid, game_running=game_running, cfg=cfg, decision=decision,
            )

        self._vision_tick(cfg, now, live and fg and gate.allow_gameplay and not self._menu_state)
        self._resume_bite(now, cfg, gate)
        self._flush_pending_fishing(cfg, now)
        if fresh_frames and not fallback_ran and not (decision and decision.want_fallback):
            self.fallback.observe(fresh_frames[-1][1])
        fresh_stamp, fresh_reader = self.latest[0], self.latest[1]
        if (
            self.epoch != key[-1]
            or fresh_reader is not reader
            or (fresh_stamp > 0 and now - fresh_stamp > self.STALE_ABORT_S)
        ):
            return
        if not self.inhibit:
            self._manual(now, cfg)

        verified = bool(ctx.supports_hd and self.endpoint and self.endpoint["key"] == self.store.verified)
        if not self.mixer.voices:
            self.unverified = ""
        want = bool(ctx.supports_hd and self.endpoint and (self.unverified or (verified and (live or self.mixer.voices))))
        self._route(want, now)
        if self.unverified and not self.hd:
            self.mixer.clear()
            self.unverified = ""

        out = self.mixer.render(
            cfg, now, self.hd, False,
            pulling=self.detector.fishing.phase == "pull",
            moving=bool(self.detector.gait),
            gait=getattr(self.detector, "gait", 0),
            gameplay_allowed=gate.allow_gameplay,
            ambient_allowed=gate.allow_ambient,
            allow_interface=gate.state in ("menu", "ui", "mouse"),
        )
        out, calibrating, pxn_testing = shape_device_output(
            self, out=out, now=now, cfg=cfg, ctx=ctx, live=live,
        )

        if self.mixer.bg_limit_hits > self._seen_bg_limits:
            self._seen_bg_limits = self.mixer.bg_limit_hits
            self._interrupt("bg_limit", "连续输出达到 6 秒，已触发保护")
        if self.mixer.voice_limit_hits > self._seen_voice_limits:
            self._seen_voice_limits = self.mixer.voice_limit_hits
            self._interrupt("voice_limit", "连续动作震动异常达 6 秒，已保护性冷却 1 秒")

        if self.store.config is not cfg:
            return
        rumble_level = 0.0
        if self.epoch != key[-1] or self.inhibit:
            self.writer.set()
        elif live or self.mixer.voices or self.hd or calibrating or pxn_testing or self._betop_bite is not None:
            self.writer.set(reader, out)
            if out.direct_motors is not None:
                rumble_level = max(abs(float(out.direct_motors[0])), abs(float(out.direct_motors[1])))
            elif out.audio and self.hd and self.mixer.signal is not None:
                rumble_level = max(abs(float(self.mixer.signal.peak[0])), abs(float(self.mixer.signal.peak[1])))
            else:
                rumble_level = max(abs(float(out.left)), abs(float(out.right))) / 0.45
            if ((out.l2 and out.l2[0] == 0x26) or (out.r2 and out.r2[0] == 0x26)):
                rumble_level = max(rumble_level, 0.35)
            rumble_level = max(0.0, min(1.0, rumble_level))
        else:
            if self.writer.desired[0] is not None and self.writer.applied[0] is reader:
                self.writer.set()
        self.active_rumble_level = rumble_level

        signal = self.mixer.signal
        if self.hd and not self.inhibit and self.writer.applied[0] is reader and self.writer.applied[1].audio:
            try:
                if not self.audio.write(signal.block):
                    # S_FALSE = 缓冲区已满，本帧并没有真正提交给声卡。区分
                    # “已调度”和“已写入”，连续写满则有界降级到传统马达。
                    self.full += 1
                    self.audio_dropped_frames += 1
                    self._audio_full_streak += 1
                    self._fish_played = {
                        key: value for key, value in self._fish_played.items()
                        if completed_before.get(key) == value
                    }
                    if self._audio_full_streak >= 3:
                        self._failed_render(now, OSError("四声道缓冲区持续写满，已降级至传统震动"))
                        self.writer.set()
                else:
                    self._audio_full_streak = 0
                    if self.unverified and cfg["gain"] > 0 and max(signal.peak) > .01:
                        self.tests.add((self.endpoint["key"], self.unverified))
            except OSError as exc:
                self._failed_render(now, exc)

        active = live or bool(self.mixer.voices) or calibrating or pxn_testing or self._betop_bite is not None
        self._continuous_seconds = self.mixer.continuous_seconds(now)
        self.delay = round((time.perf_counter() - now) * 1000, 3) if active else None
        self.status = build_connected_status(
            self, reader=reader, cfg=cfg, game_running=game_running, pid=pid,
            effective_fg=effective_fg, decision=decision, ctx=ctx, out=out,
            active=active, verified=verified, capture_live=live and self.capturing,
            calibrating=calibrating, now=now,
        )
