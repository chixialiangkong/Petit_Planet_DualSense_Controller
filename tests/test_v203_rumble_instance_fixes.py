"""PetitPad V2.0.3 regression tests: DualSense continuous rumble, stop reliability,
protocol verification, background instance false positives, diagnostics telemetry,
and B/O key compatibility."""
from __future__ import annotations

from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock
import zlib

from gamepad.bindings import (
    DEFAULT_BINDINGS,
    LONG_PRESS_SECONDS,
    ChordResolver,
)
from gamepad.daemon import Daemon, Hub
from gamepad.feedback_audio import Block, F
from gamepad.feedback_config import Presets, defaults
from gamepad.feedback_device import OFF, RESET, Output, Writer
from gamepad.feedback_diag import classify_petitpad_instances, run_diagnostics
from gamepad.feedback_mixer import Mixer
from gamepad.feedback_service import FeedbackService
from gamepad.feedback_tuning import (
    DUALSENSE_BT_MOTOR_PROFILE,
    DUALSENSE_USB_MOTOR_PROFILE,
    DeviceTuningContext,
    DualSenseMotorShaper,
    shape_device_output,
)
from gamepad.haptics import BT_CRC_SEED, OUTPUT_BT_REPORT_ID, TRIGGER_OFF
from gamepad.hid_native import (
    KEEPALIVE_INTERVAL,
    REPORT_MODE_USB_FULL,
    SONY_VID,
    NativeHidReader,
)
from gamepad.model import Button
from gamepad import sink as sm


def _wait_until(predicate, timeout: float = 2.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


class _ConstSignal:
    """Deterministic mixer signal stub.

    `level` simulates a constant ambient bed (game background music / low rumble);
    it is only applied when the mixer keeps the background bed enabled (bed > 0).
    With `voice=True`, manual voices are synthesized into the block like the DLL.
    """

    def __init__(self, level: float = 0.0, *, voice: bool = True) -> None:
        self.block = Block()
        self.background = Block()
        self.metrics = (F * 71)()
        self.peak = (F * 2)()
        self.lib = self
        self.split = True
        self.ambient = self.background
        self.step = Block()
        self.level = float(level)
        self.voice = voice
        self.cleared = 0

    def process(self, _pcm, _dsp, _gait=0):
        self.metrics[0] = 0.0

    def clear(self):
        self.cleared += 1
        self.metrics[0] = 0.0

    def pp_voice(self, block, params, _pcm=None, _history=None):
        if not self.voice:
            return
        al, ar = params[9], params[10]
        for i in range(0, len(block), 2):
            block[i] = max(-0.45, min(0.45, block[i] + al))
            block[i + 1] = max(-0.45, min(0.45, block[i + 1] + ar))

    def pp_mix_channels_split(self, block, ambient, step, gain, bed, step_gain, peak, lg, rg):
        self.pp_mix_channels(block, ambient, gain, bed, peak, lg, rg)

    def pp_mix_channels(self, block, _background, gain, bed, peak, lg, rg):
        l_val = max((abs(v) for v in block[0::2]), default=0.0) * gain * lg
        r_val = max((abs(v) for v in block[1::2]), default=0.0) * gain * rg
        # Inject a persistent post-mix fault independently of retired music routing.
        if bed > 0 or getattr(self, "fault", False):
            l_val = max(l_val, self.level * lg)
            r_val = max(r_val, self.level * rg)
        peak[0] = min(0.45, l_val)
        peak[1] = min(0.45, r_val)


class _FakeKernel32:
    def __init__(self) -> None:
        self.writes: list[bytes] = []

    def CreateEventW(self, *_args):
        return 1

    def CloseHandle(self, _handle):
        return 1

    def WriteFile(self, _handle, buf, length, _written, _ov):
        self.writes.append(bytes(buf.raw[:length]))
        _written._obj.value = length
        return 1


class _FakeReader:
    def __init__(self, kind: str = "xinput", name: str = "Xbox 无线控制器") -> None:
        self.feedback_kind = kind
        self.feedback_name = name
        self.name = name
        self.path = f"fake://{kind}"
        self.transport = "hid-usb" if kind == "dualsense" else ("hid-bt" if kind == "dualsense_bt" else kind)
        self.supports_hd_audio = False
        self.supports_triggers = False
        self.feedback_ready = True
        self.usb_feedback_ready = kind == "dualsense"
        self.connection_generation = 1
        self.motor_error = ""
        self.outputs: list[Output] = []
        self.times: list[float] = []
        self.last_xinput_code = 0

    def write_output(self, state: Output) -> bool:
        self.outputs.append(state)
        self.times.append(time.monotonic())
        return True


class _Recorder:
    """Generic device reader that records every Output written by Writer."""

    def __init__(self, name: str = "device") -> None:
        self.name = name
        self.states: list[Output] = []
        self.connection_generation = 1

    def write_output(self, state: Output) -> bool:
        self.states.append(state)
        return True


class _FaultSignal(_ConstSignal):
    fault = True


class DualSenseContinuousProtectionTests(unittest.TestCase):
    def test_60s_continuous_low_level_ambient_is_cut_by_6s_protection(self) -> None:
        cfg = defaults()
        cfg['ambient'] = True
        # 0.006 is below the old 0.012 gate that caused the infinite weak-rumble blind spot.
        self.assertLess(0.006, 0.012)
        sig = _FaultSignal(level=0.006, voice=False)
        mixer = Mixer(sig)

        first_hit_at = None
        zero_outputs = 0
        nonzero_max = 0.0
        for i in range(0, 1201):  # 0.00 .. 60.00 s every 50 ms
            now = round(i * 0.05, 6)
            out = mixer.render(cfg, now, False, True, pulling=True, moving=False)
            hits = mixer.bg_limit_hits
            if hits and first_hit_at is None:
                first_hit_at = now
                # The triggering frame must immediately output silence.
                self.assertEqual((out.left, out.right), (0.0, 0.0))
            if out.left == 0.0 and out.right == 0.0:
                zero_outputs += 1
            else:
                nonzero_max = max(nonzero_max, out.left, out.right)
                self.assertLessEqual(nonzero_max, 0.006 + 1e-6)

        self.assertIsNotNone(first_hit_at)
        self.assertAlmostEqual(first_hit_at, 6.0, places=3)
        # v2.0.7 深度修复：保护触发后不再周期性自动恢复同一异常背景信号。
        # 必须重新获得有效动作、可信音频事件或明确状态变化才能恢复对应反馈。
        self.assertEqual(mixer.bg_limit_hits, 1)
        self.assertGreater(zero_outputs, 1000)
        mixer.rearm("测试：有效动作")
        self.assertGreater(mixer.render(cfg, 60.05, False, True).left, 0)

    def test_discrete_action_still_fires_during_ambient_cooldown(self) -> None:
        cfg = defaults()
        cfg['ambient'] = True
        sig = _FaultSignal(level=0.006)
        mixer = Mixer(sig)
        t = 0.0
        while mixer.bg_limit_hits == 0 and t < 8.0:
            t = round(t + 0.05, 6)
            mixer.render(cfg, t, False, True)
        self.assertGreaterEqual(mixer.bg_limit_hits, 1)
        cooldown_t = t + 0.05
        self.assertTrue(mixer.play(cfg, cfg["effects"]["TreeChop"], cooldown_t, {}, manual=True))
        # Silence the ambient bed to observe only the discrete action.
        sig.level = 0.0
        out = mixer.render(cfg, cooldown_t, False, True)
        self.assertGreater(max(out.left, out.right), 0.02)

    def test_silence_and_idle_emit_zero_and_reset_continuous_timer(self) -> None:
        cfg = defaults()
        cfg['ambient'] = True
        sig = _FaultSignal(level=0.0, voice=False)
        mixer = Mixer(sig)
        for i in range(0, 1201):
            now = round(i * 0.05, 6)
            out = mixer.render(cfg, now, False, True)
            self.assertEqual((out.left, out.right), (0.0, 0.0))
        self.assertEqual(mixer.bg_limit_hits, 0)
        self.assertEqual(mixer.voice_limit_hits, 0)
        self.assertEqual(mixer.continuous_seconds(60.0), 0.0)

        # 2 s of low-level activity reports elapsed continuous seconds...
        active = Mixer(_FaultSignal(level=0.006, voice=False))
        active.render(cfg, 10.0, False, True)
        active.render(cfg, 12.0, False, True)
        self.assertAlmostEqual(active.continuous_seconds(12.0), 2.0, places=2)
        # ...and goes back to 0 after > 0.25 s of complete silence.
        active.signal.level = 0.0
        silent_out = active.render(cfg, 12.5, False, True)
        self.assertEqual((silent_out.left, silent_out.right), (0.0, 0.0))
        self.assertEqual(active.continuous_seconds(12.5), 0.0)

    def test_weak_continuous_vibration_below_012_is_protected(self) -> None:
        cfg = defaults()
        cfg['ambient'] = True
        mixer = Mixer(_FaultSignal(level=0.008, voice=False))
        hits_before_6 = 0
        for i in range(0, 121):
            now = round(i * 0.05, 6)
            mixer.render(cfg, now, False, True)
            if now < 6.0:
                hits_before_6 = mixer.bg_limit_hits
        self.assertEqual(hits_before_6, 0)
        self.assertEqual(mixer.bg_limit_hits, 1)


class DualSenseMotorShaperTests(unittest.TestCase):
    def test_usb_noise_floor_start_stop_hysteresis_and_idle_reset(self) -> None:
        self.assertEqual(DUALSENSE_USB_MOTOR_PROFILE["start_threshold"], 0.032)
        shaper = DualSenseMotorShaper()
        t = 1.0
        # Below start threshold (even above old noise floor): never starts.
        self.assertEqual(shaper.shape(0.02, 0.02, t), (0.0, 0.0))
        # Above start threshold: passes through unchanged.
        self.assertEqual(shaper.shape(0.04, 0.04, t), (0.04, 0.04))
        # While ON, values above stop_threshold stay on (hysteresis band).
        self.assertEqual(shaper.shape(0.02, 0.02, t + 0.02), (0.02, 0.02))
        # Dropping to/below stop threshold switches OFF.
        self.assertEqual(shaper.shape(0.016, 0.016, t + 0.04), (0.0, 0.0))
        # Must cross start_threshold again to restart.
        self.assertEqual(shaper.shape(0.02, 0.02, t + 0.06), (0.0, 0.0))
        self.assertEqual(shaper.shape(0.045, 0.045, t + 0.08), (0.045, 0.045))
        # Idle reset: after idle_reset seconds of inactivity the ON latch clears.
        self.assertEqual(
            shaper.shape(0.02, 0.02, t + 0.08 + DUALSENSE_USB_MOTOR_PROFILE["idle_reset"] + 0.02),
            (0.0, 0.0),
        )
        # Strong actions (chop/mine/vault) pass untouched.
        self.assertEqual(shaper.shape(0.28, 0.22, t + 1.0), (0.28, 0.22))
        self.assertGreaterEqual(shaper.filtered_samples, 3)

    def test_bt_profile_is_stricter_and_independent(self) -> None:
        self.assertGreater(DUALSENSE_BT_MOTOR_PROFILE["start_threshold"], DUALSENSE_USB_MOTOR_PROFILE["start_threshold"])
        bt = DualSenseMotorShaper()
        usb = DualSenseMotorShaper()
        # 0.035 starts on USB HID but must stay silent on Bluetooth HID.
        self.assertEqual(usb.shape(0.035, 0.0, 1.0, "dualsense"), (0.035, 0.0))
        self.assertEqual(bt.shape(0.035, 0.0, 1.0, "dualsense_bt"), (0.0, 0.0))
        # 0.045 starts BT; 0.022 (<= BT stop 0.022) stops it.
        self.assertEqual(bt.shape(0.0, 0.045, 1.0, "dualsense_bt"), (0.0, 0.045))
        self.assertEqual(bt.shape(0.0, 0.022, 1.05, "dualsense_bt"), (0.0, 0.0))

    def test_shape_paths_split_usb_hid_hd_audio_bt_and_xinput(self) -> None:
        cfg = defaults()
        shaper = DualSenseMotorShaper()
        svc = SimpleNamespace(
            inhibit=False,
            _calibration=None,
            _pxn_envelope=None,
            _betop_bite=None,
            dualsense_shaper=shaper,
            mixer=SimpleNamespace(voices=[]),
            betop_shaper=SimpleNamespace(reset=lambda: None),
        )
        usb_ctx = DeviceTuningContext(
            supports_hd=False, supports_triggers=True, device_kind="dualsense",
            device_name="USB DualSense", caps=None, dev_key="", active_preset="",
            preset_source="", betop_active=False, pxn_active=False, boost=False,
        )
        # USB HID traditional motors: weak noise is filtered, triggers preserved.
        out, _, _ = shape_device_output(svc, out=Output(0.02, 0.02), now=1.0, cfg=cfg, ctx=usb_ctx, live=True)
        self.assertEqual((out.left, out.right), (0.0, 0.0))
        self.assertEqual((out.l2, out.r2), (OFF, OFF))
        out, _, _ = shape_device_output(svc, out=Output(0.12, 0.12), now=1.05, cfg=cfg, ctx=usb_ctx, live=True)
        self.assertEqual((out.left, out.right), (0.12, 0.12))
        self.assertEqual((out.l2, out.r2), (OFF, OFF))

        # USB HD audio haptics path bypasses the traditional motor shaper completely.
        hd_out = Output(0.02, 0.02, audio=True)
        out_hd, _, _ = shape_device_output(svc, out=hd_out, now=1.10, cfg=cfg, ctx=usb_ctx, live=True)
        self.assertTrue(out_hd.audio)
        self.assertEqual((out_hd.left, out_hd.right), (0.02, 0.02))

        # Bluetooth HID uses its own stricter profile.
        shaper.reset()
        bt_ctx = DeviceTuningContext(
            supports_hd=False, supports_triggers=True, device_kind="dualsense_bt",
            device_name="蓝牙 DualSense", caps=None, dev_key="", active_preset="",
            preset_source="", betop_active=False, pxn_active=False, boost=False,
        )
        out_bt, _, _ = shape_device_output(
            svc, out=Output(0.035, 0.035), now=1.20, cfg=cfg, ctx=bt_ctx, live=True,
        )
        self.assertEqual((out_bt.left, out_bt.right), (0.0, 0.0))
        self.assertEqual((out_bt.l2, out_bt.r2), (OFF, OFF))
        out_bt2, _, _ = shape_device_output(
            svc, out=Output(0.12, 0.12), now=1.25, cfg=cfg, ctx=bt_ctx, live=True,
        )
        self.assertEqual((out_bt2.left, out_bt2.right), (0.12, 0.12))

        # XInput path is not shaped by the DualSense shaper.
        xi_ctx = DeviceTuningContext(
            supports_hd=False, supports_triggers=False, device_kind="xinput",
            device_name="Xbox", caps=None, dev_key="", active_preset="",
            preset_source="", betop_active=False, pxn_active=False, boost=False,
        )
        xi_out, _, _ = shape_device_output(
            svc, out=Output(0.02, 0.02), now=1.30, cfg=cfg, ctx=xi_ctx, live=True,
        )
        self.assertEqual((xi_out.left, xi_out.right), (0.02, 0.02))


class StopReliabilityTests(unittest.TestCase):
    def test_writer_retries_multiple_stop_failures_and_recovers_while_new_device_runs(self) -> None:
        class FlakyStopReader(_Recorder):
            def __init__(self) -> None:
                super().__init__("flaky")
                self.fail_resets = 3
                self.failed = 0

            def write_output(self, state: Output) -> bool:
                # Fail only RESET writes issued after this device was already driven
                # (the writer's initial RESET before the first non-zero state is skipped).
                if state == RESET and self.states and self.fail_resets > 0:
                    self.fail_resets -= 1
                    self.failed += 1
                    self.motor_error = "simulated stop failure"
                    return False
                self.states.append(state)
                return True

        old = FlakyStopReader()
        new = _Recorder("new")
        writer = Writer()
        writer.thread.start()
        try:
            writer.set(old, Output(0.3, 0.3))
            self.assertTrue(_wait_until(lambda: any(s != RESET for s in old.states)))
            # Switch to a new device while old device's RESET write keeps failing.
            writer.set(new, Output(0.4, 0.25))
            self.assertTrue(_wait_until(lambda: any(s.left > 0.3 for s in new.states)))
            # New device must not be blocked by old device retries.
            self.assertEqual(writer.written_motors(new), (0.4, 0.25))
            # Old device stays pending with backoff and finally receives RESET.
            self.assertTrue(_wait_until(lambda: writer.pending_stop_count() == 0, 3.0))
            self.assertEqual(old.states[-1], RESET)
            self.assertGreaterEqual(old.failed, 3)
            self.assertGreaterEqual(writer.stop_failures, 3)
            self.assertIsNotNone(writer.last_stop)
            self.assertTrue(writer.last_stop["ok"])
            self.assertGreaterEqual(writer.stop_attempts, 4)
            # New device still driving normally after old retries finished.
            self.assertEqual(writer.written_motors(new), (0.4, 0.25))

            writer.set()
            self.assertTrue(_wait_until(lambda: new.states[-1] == RESET))
            self.assertEqual(writer.written_motors(new), (0.0, 0.0))
        finally:
            writer.close()

    def test_force_stop_writes_reset_even_when_internal_state_already_stopped(self) -> None:
        reader = _Recorder("usb")
        writer = Writer()
        # No worker thread: force_stop performs an immediate direct stop per device.
        writer.force_stop([reader])
        self.assertEqual(reader.states, [RESET])
        self.assertTrue(writer.last_stop["ok"])
        writer.force_stop([reader, reader])
        self.assertEqual(reader.states, [RESET, RESET])  # explicit stop-all again
        writer.force_stop([None])
        self.assertEqual(len(reader.states), 2)
        self.assertEqual(writer.pending_stop_count(), 0)

    def test_emergency_stop_repeated_clicks_and_all_entrypoints_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = FeedbackService(Presets(Path(tmp)), audio_factory=mock.Mock(side_effect=OSError("no dll")))
            reader = _FakeReader()
            cfg = defaults()
            svc.mixer = Mixer(_ConstSignal(0.0))
            svc.mixer.play(cfg, cfg["effects"]["TreeChop"], 1.0, {}, manual=True)
            self.assertTrue(svc.mixer.voices)
            svc.reader = reader
            svc.latest = (time.perf_counter(), reader, 1, True)
            svc.writer.set(reader, Output(0.3, 0.3))

            svc.stop(True)
            self.assertTrue(svc.inhibit)
            self.assertEqual(svc.mixer.voices, [])
            self.assertEqual(len(reader.outputs), 1)
            self.assertEqual(reader.outputs[-1], RESET)
            # Repeated clicks on "Stop All" must still force a RESET write each time.
            svc.stop(True)
            svc.stop(True)
            self.assertEqual(reader.outputs, [RESET, RESET, RESET])
            self.assertTrue(svc.writer.last_stop["ok"])
            self.assertEqual(svc.writer.stop_failures, 0)
            self.assertGreaterEqual(svc.writer.stop_attempts, 3)

            # Manual tests are rejected while emergency-stopped.
            for op in ("rumble", "motorLeft", "motorRight", "preview"):
                with self.assertRaisesRegex(ValueError, "紧急停止"):
                    svc.command(op, {"id": "UIConfirm", "strength": 0.3, "duration": 0.22})
            # No phantom voice injected through the queue either.
            self.assertEqual(svc.mixer.voices, [])

            # Browser fallback cannot bypass emergency stop.
            js = (Path(__file__).resolve().parent.parent / "ui" / "workbench.js").read_text(encoding="utf8")
            self.assertIn("__petitpadFeedbackPaused", js)
            self.assertIn("petitpad_feedback_paused", js)
            state_js = (Path(__file__).resolve().parent.parent / "ui" / "feedback.js").read_text(encoding="utf8")
            self.assertIn("window.__petitpadFeedbackPaused = !!s.paused", state_js)

    def test_220ms_manual_rumble_pulse_stops_and_resets_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = FeedbackService(Presets(Path(tmp)), audio_factory=mock.Mock(side_effect=OSError("no dll")))
            reader = _FakeReader()
            svc.store.update({"mode": "controller", "enabled": True, "grips": True})
            svc.start()
            try:
                svc.publish(
                    reader,
                    {"game_running": True, "game_pid": 999, "foreground": True},
                    frozenset(), False, False, False,
                )
                res = svc.command("rumble", {"strength": 0.5, "duration": 0.22})
                self.assertTrue(res["ok"])
                self.assertTrue(_wait_until(lambda: any(max(o.left, o.right) > 0.05 for o in list(reader.outputs)), 1.5))
                self.assertTrue(_wait_until(lambda: bool(reader.outputs) and reader.outputs[-1] == RESET, 1.5))
                self.assertTrue(svc.writer.last_stop["ok"])
                self.assertEqual(svc.writer.stop_failures, 0)
                # Non-zero phase lasts roughly the requested 220 ms pulse, then stops.
                times = reader.times
                first_on = next(i for i, o in enumerate(reader.outputs) if max(o.left, o.right) > 0.05)
                after_on = next(i for i in range(first_on + 1, len(reader.outputs)) if reader.outputs[i] == RESET)
                elapsed = times[after_on] - times[first_on]
                self.assertGreaterEqual(elapsed, 0.15)
                self.assertLessEqual(elapsed, 0.8)
            finally:
                svc.close()

    def test_dualsense_bt_direct_feedback_220ms_sends_stop_packet(self) -> None:
        k32 = _FakeKernel32()
        reader = NativeHidReader(
            "bth-ds", SONY_VID, 0x0CE6, "DualSense Wireless Controller",
            input_len=78, output_len=78, kernel32=k32,
        )
        reader.connected = True
        reader.transport = "hid-bt"
        reader.frames_received = 1
        reader._handle = 11
        self.assertTrue(reader.feedback(rumble=0.4, high=0.4, low=0.2, duration=0.22))
        self.assertEqual(len(k32.writes), 1)
        first = k32.writes[0]
        self.assertEqual(first[0], OUTPUT_BT_REPORT_ID)
        self.assertGreater(first[5], 0)   # right/high motor (payload byte 3)
        self.assertGreater(first[6], 0)   # left/low motor (payload byte 4)
        self.assertTrue(_wait_until(lambda: len(k32.writes) >= 2, 1.0))
        stop = k32.writes[-1]
        self.assertEqual(stop[0], OUTPUT_BT_REPORT_ID)
        self.assertEqual(stop[3], 0x0F)
        self.assertEqual((stop[5], stop[6]), (0, 0))
        self.assertEqual(stop[13], TRIGGER_OFF)
        self.assertEqual(stop[24], TRIGGER_OFF)
        self.assertEqual(_bt_crc_ok(stop), True)

    def test_writer_switches_usb_bt_xinput_and_stops_previous_device(self) -> None:
        usb = _Recorder("dualsense_usb")
        bt = _Recorder("dualsense_bt")
        xinput = _Recorder("xinput")
        writer = Writer()
        writer.thread.start()
        try:
            writer.set(usb, Output(0.3, 0.2))
            self.assertTrue(_wait_until(lambda: any(s.left == 0.3 for s in usb.states)))
            writer.set(bt, Output(0.25, 0.25))
            self.assertTrue(_wait_until(lambda: any(s.left == 0.25 for s in bt.states)))
            self.assertEqual(usb.states[-1], RESET)
            writer.set(xinput, Output(0.4, 0.3))
            self.assertTrue(_wait_until(lambda: any(s.left == 0.4 for s in xinput.states)))
            self.assertEqual(bt.states[-1], RESET)
            writer.set()
            self.assertTrue(_wait_until(lambda: xinput.states[-1] == RESET))
            self.assertEqual(writer.written_motors(usb), (0.0, 0.0))
            self.assertEqual(writer.written_motors(None), (None, None))
        finally:
            writer.close()

    def test_focus_loss_pause_and_exit_stop_active_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = FeedbackService(Presets(Path(tmp)), audio_factory=mock.Mock(side_effect=OSError("no dll")))
            svc.store.update({"mode": "controller", "enabled": True, "pause": True})
            reader = _FakeReader()
            svc.start()
            closed = False
            try:
                svc.publish(
                    reader,
                    {"game_running": True, "game_pid": 999, "foreground": True},
                    frozenset(), False, False, False,
                )
                svc.command("rumble", {"strength": 0.5, "duration": 1.5})
                self.assertTrue(_wait_until(lambda: any(o.left > 0.05 for o in list(reader.outputs)), 1.5))

                # Sustained game focus loss -> pause and explicit RESET output.
                svc.publish(
                    reader,
                    {"game_running": True, "game_pid": 999, "foreground": False},
                    frozenset(), False, False, False,
                )
                self.assertTrue(_wait_until(
                    lambda: bool(reader.outputs) and reader.outputs[-1] == RESET
                    and svc.status.get("statusCode") == "waiting_foreground",
                    2.0,
                ))

                # Return to foreground and trigger output again before exit cleanup.
                svc.publish(
                    reader,
                    {"game_running": True, "game_pid": 999, "foreground": True},
                    frozenset(), False, False, False,
                )
                time.sleep(0.08)
                svc.command("rumble", {"strength": 0.5, "duration": 2.0})
                self.assertTrue(_wait_until(lambda: any(o.left > 0.05 for o in list(reader.outputs[-3:])), 1.5))

                svc.close()
                closed = True
                self.assertTrue(svc.inhibit)
                self.assertFalse(svc.worker.is_alive())
                self.assertFalse(svc.writer.thread.is_alive())
                self.assertEqual(reader.outputs[-1], RESET)
            finally:
                if not closed:
                    svc.close()

    def test_pause_mapping_invalidates_feedback_without_emergency_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = FeedbackService(Presets(Path(tmp)), audio_factory=mock.Mock(side_effect=OSError("no dll")))
            reader = _FakeReader()
            cfg = defaults()
            svc.mixer = Mixer(_ConstSignal(0.0))
            svc.mixer.play(cfg, cfg["effects"]["TreeChop"], time.perf_counter(), {}, manual=True)
            svc.reader = reader
            svc.latest = (time.perf_counter(), reader, 1, True)
            hub = Hub()
            daemon = Daemon(hub)
            daemon.feedback = svc
            daemon.set_enabled(False)
            self.assertFalse(svc.inhibit)  # Pause mapping is not an emergency stop.
            self.assertIsNone(svc.latest[1])
            self.assertEqual(svc.mixer.voices, [])
            self.assertEqual(reader.outputs[-1], RESET)


class DualSenseProtocolTests(unittest.TestCase):
    def test_stop_packet_flags_distinguish_classic_motor_stop_from_audio_haptics(self) -> None:
        classic = RESET.encode()
        self.assertEqual(classic[0], 0x02)
        self.assertEqual(classic[1], 0x0F)  # 0x0c trigger blocks | 0x03 motor update/classic
        self.assertEqual((classic[3], classic[4]), (0, 0))
        self.assertEqual(classic[11], TRIGGER_OFF)
        self.assertEqual(classic[22], TRIGGER_OFF)
        # HD audio haptics output path must NOT force classic motor update bits.
        audio = Output(0.3, 0.2, audio=True).encode()
        self.assertEqual(audio[1], 0x0C)
        self.assertEqual((audio[3], audio[4]), (0, 0))

    def test_clear_feedback_usb_dualsense_returns_true_and_sends_explicit_zero(self) -> None:
        k32 = _FakeKernel32()
        reader = NativeHidReader(
            "usb-ds", SONY_VID, 0x0CE6, "DualSense Wireless Controller",
            input_len=64, output_len=48, kernel32=k32,
        )
        reader.connected = True
        reader.transport = "hid-usb"
        reader.report_mode = REPORT_MODE_USB_FULL
        reader._handle = 10
        self.assertTrue(reader.usb_feedback_ready)
        self.assertTrue(reader.clear_feedback())
        pkt = k32.writes[-1]
        self.assertEqual(len(pkt), 48)
        self.assertEqual(pkt[0], 0x02)
        self.assertEqual(pkt[1], 0x0F)
        self.assertEqual((pkt[3], pkt[4]), (0, 0))
        self.assertEqual((pkt[11], pkt[22]), (TRIGGER_OFF, TRIGGER_OFF))
        self.assertGreater(reader._last_feedback_write_at, 0.0)
        self.assertEqual(reader.motor_error, "")

    def test_clear_feedback_bt_dualsense_uses_0x31_sequence_and_crc32(self) -> None:
        k32 = _FakeKernel32()
        reader = NativeHidReader(
            "bth-ds", SONY_VID, 0x0CE6, "DualSense Wireless Controller",
            input_len=78, output_len=78, kernel32=k32,
        )
        reader.connected = True
        reader.transport = "hid-bt"
        reader.frames_received = 5
        reader._handle = 11
        self.assertTrue(reader.clear_feedback())
        self.assertTrue(reader.clear_feedback())
        self.assertEqual(len(k32.writes), 2)
        for seq, pkt in enumerate(k32.writes):
            self.assertEqual(len(pkt), 78)
            self.assertEqual(pkt[0], OUTPUT_BT_REPORT_ID)
            self.assertEqual((pkt[1] >> 4) & 0x0F, seq)
            self.assertEqual(pkt[1] & 0x0F, 0)
            self.assertEqual(pkt[2], 0x10)
            self.assertEqual(pkt[3], 0x0F)          # flags
            self.assertEqual((pkt[5], pkt[6]), (0, 0))
            self.assertEqual((pkt[13], pkt[24]), (TRIGGER_OFF, TRIGGER_OFF))
            self.assertEqual(_bt_crc_ok(pkt), True)

    def test_bt_write_output_encodes_0x31_with_crc_and_released_triggers(self) -> None:
        k32 = _FakeKernel32()
        reader = NativeHidReader(
            "bth-ds", SONY_VID, 0x0CE6, "DualSense Wireless Controller",
            input_len=78, output_len=78, kernel32=k32,
        )
        reader.connected = True
        reader.transport = "hid-bt"
        reader.frames_received = 5
        reader._handle = 11
        self.assertTrue(reader.write_output(Output(0.3, 0.2)))
        pkt = k32.writes[-1]
        self.assertEqual(pkt[0], OUTPUT_BT_REPORT_ID)
        self.assertEqual(pkt[3], 0x0F)
        self.assertGreater(pkt[5], 0)
        self.assertGreater(pkt[6], 0)
        self.assertEqual(_bt_crc_ok(pkt), True)

    def test_keepalive_skips_recent_feedback_and_shares_sequence_with_writes(self) -> None:
        k32 = _FakeKernel32()
        reader = NativeHidReader(
            "bth-ds", SONY_VID, 0x0CE6, "DualSense Wireless Controller",
            input_len=78, output_len=78, kernel32=k32,
        )
        reader.connected = True
        reader.transport = "hid-bt"
        reader.frames_received = 5
        reader._handle = 11
        reader._maybe_keepalive()
        self.assertEqual(reader.keepalives_sent, 1)
        self.assertEqual(len(k32.writes), 1)
        first = k32.writes[0]
        self.assertEqual(((first[1] >> 4) & 0x0F), 0)
        self.assertEqual(first[3], 0x00)  # keepalive flags: classic rumble off
        self.assertEqual(set(first[3:50]), {0, TRIGGER_OFF})
        self.assertTrue(_bt_crc_ok(first))

        # Interval elapsed but recent real feedback write exists -> keepalive skipped.
        reader._last_feedback_write_at = time.monotonic()
        reader._last_keepalive_at = time.monotonic() - KEEPALIVE_INTERVAL - 1.0
        reader._maybe_keepalive()
        self.assertEqual(reader.keepalives_sent, 1)
        self.assertEqual(len(k32.writes), 1)

        # Once feedback write is stale too, keepalive sends next sequence.
        reader._last_feedback_write_at = time.monotonic() - KEEPALIVE_INTERVAL - 1.0
        reader._last_keepalive_at = time.monotonic() - KEEPALIVE_INTERVAL - 1.0
        reader._maybe_keepalive()
        self.assertEqual(reader.keepalives_sent, 2)
        self.assertEqual(((k32.writes[-1][1] >> 4) & 0x0F), 1)
        self.assertTrue(_bt_crc_ok(k32.writes[-1]))

    def test_concurrent_bt_writes_and_keepalive_never_corrupt_sequence_or_crc(self) -> None:
        import threading

        k32 = _FakeKernel32()
        reader = NativeHidReader(
            "bth-ds", SONY_VID, 0x0CE6, "DualSense Wireless Controller",
            input_len=78, output_len=78, kernel32=k32,
        )
        reader.connected = True
        reader.transport = "hid-bt"
        reader.frames_received = 5
        reader._handle = 11
        errors: list[BaseException] = []

        def writer_loop() -> None:
            try:
                for _ in range(5):
                    reader.write_output(Output(0.25, 0.15))
                    time.sleep(0.002)
            except BaseException as exc:  # pragma: no cover - surfaced by assertion
                errors.append(exc)

        def keepalive_loop() -> None:
            try:
                for _ in range(5):
                    reader._last_keepalive_at = 0.0
                    reader._last_feedback_write_at = 0.0
                    reader._maybe_keepalive()
                    time.sleep(0.002)
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=writer_loop), threading.Thread(target=keepalive_loop)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(2.0)
        self.assertEqual(errors, [])
        self.assertGreaterEqual(len(k32.writes), 2)
        seqs = []
        for pkt in k32.writes:
            self.assertEqual(len(pkt), 78)
            self.assertEqual(pkt[0], OUTPUT_BT_REPORT_ID)
            self.assertTrue(_bt_crc_ok(pkt))
            seqs.append((pkt[1] >> 4) & 0x0F)
        self.assertEqual(seqs, list(range(len(seqs))))


def _bt_crc_ok(pkt: bytes) -> bool:
    if len(pkt) != 78:
        return False
    expected = zlib.crc32(bytes([BT_CRC_SEED]) + pkt[:-4]) & 0xFFFFFFFF
    return expected == int.from_bytes(pkt[-4:], "little")


class ProcessInstanceClassificationTests(unittest.TestCase):
    def test_single_frozen_onefile_parent_child_is_zero_other_instances(self) -> None:
        procs = [
            {"pid": 100, "ppid": 1, "exe": "petitpad.exe", "path": r"C:\Apps\PetitPad.exe"},
            {"pid": 200, "ppid": 100, "exe": "petitpad.exe", "path": r"C:\Apps\PetitPad.exe"},
            {"pid": 300, "ppid": 1, "exe": "explorer.exe", "path": r"C:\Windows\explorer.exe"},
        ]
        result = classify_petitpad_instances(
            procs, current_pid=200, current_exe_path=r"C:\Apps\PetitPad.exe",
            instance_info={"pid": 200},
        )
        self.assertEqual(result["other_instances"], 0)
        self.assertEqual(result["same_instance_pids"], [100, 200])
        self.assertTrue(result["instance_info_current"])
        self.assertEqual(result["other_roots"], [])

    def test_other_onefile_instance_parent_child_counts_once(self) -> None:
        procs = [
            {"pid": 100, "ppid": 1, "exe": "petitpad.exe", "path": r"C:\Apps\PetitPad.exe"},
            {"pid": 200, "ppid": 100, "exe": "petitpad.exe", "path": r"C:\Apps\PetitPad.exe"},
            # Another independent old PetitPad instance: bootloader parent + child.
            {"pid": 400, "ppid": 1, "exe": "petitpad.exe", "path": r"D:\Old\PetitPad.exe"},
            {"pid": 401, "ppid": 400, "exe": "petitpad.exe", "path": r"D:\Old\PetitPad.exe"},
        ]
        result = classify_petitpad_instances(
            procs, current_pid=200, current_exe_path=r"C:\Apps\PetitPad.exe",
            instance_info={"pid": 200},
        )
        self.assertEqual(result["other_instances"], 1)
        self.assertEqual([r["pid"] for r in result["other_roots"]], [400])

    def test_two_independent_other_instances_are_both_reported(self) -> None:
        procs = [
            {"pid": 100, "ppid": 1, "exe": "petitpad.exe", "path": r"C:\Apps\PetitPad.exe"},
            {"pid": 200, "ppid": 100, "exe": "petitpad.exe", "path": r"C:\Apps\PetitPad.exe"},
            {"pid": 400, "ppid": 1, "exe": "petitpad.exe", "path": r"D:\Old\PetitPad.exe"},
            {"pid": 500, "ppid": 1, "exe": "petitpad.exe", "path": r"D:\EvenOlder\PetitPad.exe"},
        ]
        result = classify_petitpad_instances(
            procs, current_pid=200, current_exe_path=r"C:\Apps\PetitPad.exe",
            instance_info={"pid": 500},
        )
        self.assertEqual(result["other_instances"], 2)
        self.assertEqual(sorted(r["pid"] for r in result["other_roots"]), [400, 500])
        self.assertFalse(result["instance_info_current"])

    def test_count_other_petitpad_processes_uses_classification(self) -> None:
        from gamepad import feedback_diag as diag

        procs = [
            {"pid": 100, "ppid": 1, "exe": "petitpad.exe", "path": r"C:\Apps\PetitPad.exe"},
            {"pid": 200, "ppid": 100, "exe": "petitpad.exe", "path": r"C:\Apps\PetitPad.exe"},
            {"pid": 400, "ppid": 1, "exe": "petitpad.exe", "path": r"D:\Old\PetitPad.exe"},
            {"pid": 401, "ppid": 400, "exe": "petitpad.exe", "path": r"D:\Old\PetitPad.exe"},
        ]
        with mock.patch.object(diag, "_enumerate_processes", return_value=procs), \
                mock.patch.object(diag, "_read_instance_info_safe", return_value={"pid": 200}), \
                mock.patch.object(diag.sys, "frozen", True, create=True), \
                mock.patch.object(diag.sys, "executable", r"C:\Apps\PetitPad.exe"), \
                mock.patch.object(diag.os, "getpid", return_value=200):
            self.assertEqual(diag.count_other_petitpad_processes(), 1)

        current_only = procs[:2]
        with mock.patch.object(diag, "_enumerate_processes", return_value=current_only), \
                mock.patch.object(diag, "_read_instance_info_safe", return_value={"pid": 200}), \
                mock.patch.object(diag.sys, "frozen", True, create=True), \
                mock.patch.object(diag.sys, "executable", r"C:\Apps\PetitPad.exe"), \
                mock.patch.object(diag.os, "getpid", return_value=200):
            self.assertEqual(diag.count_other_petitpad_processes(), 0)

    def test_non_petitpad_and_bare_python_processes_are_ignored(self) -> None:
        procs = [
            {"pid": 200, "ppid": 1, "exe": "petitpad.exe", "path": r"C:\Apps\PetitPad.exe"},
            {"pid": 300, "ppid": 1, "exe": "python.exe", "path": r"C:\Python\python.exe"},
            {"pid": 400, "ppid": 1, "exe": "other.exe", "path": r"C:\Other\other.exe"},
        ]
        result = classify_petitpad_instances(
            procs, current_pid=200, current_exe_path=r"C:\Apps\PetitPad.exe",
        )
        self.assertEqual(result["other_instances"], 0)


class DiagnosticsTelemetryTests(unittest.TestCase):
    def _make_service(self, root: Path) -> FeedbackService:
        svc = FeedbackService(Presets(root), os_caps={
            "osName": "Windows 11 (Build 26100)", "build": 26100,
            "processLoopbackSupported": True, "reason": "ok",
        })
        svc.audio = None
        svc.mixer = Mixer(_ConstSignal(0.0))
        svc.store.update({"enabled": True, "mode": "controller", "pause": True, "grips": True})
        return svc

    def test_diagnostics_distinguish_unknown_telemetry_from_real_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = self._make_service(Path(tmp))
            reader = _FakeReader("xinput", "Xbox 无线控制器")
            now = time.perf_counter()
            svc.publish(
                reader,
                {"game_running": True, "game_pid": 999, "foreground": True},
                frozenset({"use_tool"}), False, False, False,
            )
            svc._tick(now + 0.01)
            snap = {"is_admin": False, "device": {"connected": True, "name": reader.name}}

            diag_unknown = run_diagnostics(svc, snap, os_caps=svc.os_audio, other_instances=0)
            tel = diag_unknown["telemetry"]
            # No write telemetry yet -> unknown (None), NOT a fake 0%.
            self.assertFalse(tel["writtenMotorsKnown"])
            self.assertEqual(tel["writtenMotors"], [None, None])
            self.assertEqual(tel["targetMotors"][0] is not None, True)
            self.assertIn("无遥测", diag_unknown["reportText"])
            self.assertIn("实际输出路径", diag_unknown["reportText"])
            self.assertIn("最近停震", diag_unknown["reportText"])
            self.assertIn("震动来源", diag_unknown["reportText"])
            self.assertIn("连续震动时间", diag_unknown["reportText"])
            self.assertEqual(tel["driverMode"], "controller")
            self.assertEqual(tel["outputPath"], "xinput")
            self.assertIn("vibrationSource", tel)
            self.assertIn("triggerAction", tel)
            self.assertIn("stopFailures", tel)
            self.assertIn("stopRetrying", tel)
            self.assertIn("protectionHits", tel)
            self.assertEqual(tel["otherInstances"], 0)
            dup = next(c for c in diag_unknown["checks"] if c["id"] == "duplicates")
            self.assertEqual(dup["status"], "ok")
            self.assertIn("仅运行当前单个实例", dup["detail"])
            stop_check = next(c for c in diag_unknown["checks"] if c["id"] == "stop_telemetry")
            self.assertIn("最近停震", stop_check["detail"])

            # Record a successful write -> written telemetry becomes 20%/10%.
            self.assertTrue(svc.writer._send(reader, Output(0.2, 0.1)))
            now2 = time.perf_counter()
            svc.publish(
                reader,
                {"game_running": True, "game_pid": 999, "foreground": True},
                frozenset(), False, False, False,
            )
            svc._tick(now2 + 0.01)
            diag_known = run_diagnostics(svc, snap, os_caps=svc.os_audio, other_instances=1)
            tel2 = diag_known["telemetry"]
            self.assertTrue(tel2["writtenMotorsKnown"])
            self.assertEqual(tel2["writtenMotors"], [0.2, 0.1])
            self.assertIn("20%/10%", diag_known["reportText"])
            self.assertEqual(tel2["otherInstances"], 1)
            dup2 = next(c for c in diag_known["checks"] if c["id"] == "duplicates")
            self.assertEqual(dup2["status"], "warn")
            self.assertIn("1 个 PetitPad 实例", dup2["detail"])

            # Explicit zero write -> known 0%/0% (must differ from unknown "无遥测").
            self.assertTrue(svc.writer._send(reader, RESET))
            now3 = time.perf_counter()
            svc.publish(
                reader,
                {"game_running": True, "game_pid": 999, "foreground": True},
                frozenset(), False, False, False,
            )
            svc._tick(now3 + 0.01)
            diag_zero = run_diagnostics(svc, snap, os_caps=svc.os_audio, other_instances=0)
            tel3 = diag_zero["telemetry"]
            self.assertTrue(tel3["writtenMotorsKnown"])
            self.assertEqual(tel3["writtenMotors"], [0.0, 0.0])
            self.assertIn("最近成功写入 L/R=0%/0%", diag_zero["reportText"])
            self.assertNotIn("最近成功写入 L/R=无遥测/无遥测", diag_zero["reportText"])

    def test_state_exposes_stop_and_protection_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = self._make_service(Path(tmp))
            reader = _FakeReader("dualsense_bt", "蓝牙 DualSense")
            reader.supports_triggers = True
            now = time.perf_counter()
            svc.publish(
                reader,
                {"game_running": True, "game_pid": 999, "foreground": True},
                frozenset(), False, False, False,
            )
            svc._tick(now + 0.01)
            state = svc.state()
            for key in (
                "outputPath", "outputProtocol", "driverMode", "stopFailures",
                "stopRetrying", "pendingStops", "lastStopOk", "lastStopAt",
                "continuousVibrationSeconds", "protectionHits",
            ):
                self.assertIn(key, state)
            self.assertEqual(state["outputPath"], "dualsense_bt_hid")
            self.assertEqual(state["driverMode"], "controller")
            status = svc.status
            self.assertEqual(status["outputPath"], "dualsense_bt_hid")
            self.assertEqual(status["writtenMotors"], [None, None])
            self.assertFalse(status["writtenMotorsKnown"])


class BKeyAndCompatibilityRegressionTests(unittest.TestCase):
    def test_short_b_esc_long_b_scene_and_lb_b_watering(self) -> None:
        self.assertEqual(DEFAULT_BINDINGS["close_ui"], "east")
        self.assertEqual(DEFAULT_BINDINGS["context_exit"], "east")
        self.assertEqual(DEFAULT_BINDINGS["phone"], "")
        self.assertAlmostEqual(LONG_PRESS_SECONDS, 0.35, places=3)

        # Short press B -> close_ui on release, no scene click.
        short = ChordResolver()
        down = short.step(frozenset({Button.EAST}), DEFAULT_BINDINGS, now=0.0)
        self.assertNotIn("close_ui", down.tapped_actions)
        self.assertNotIn("context_exit", down.held_actions)
        up = short.step(frozenset(), DEFAULT_BINDINGS, now=0.12)
        self.assertIn("close_ui", up.tapped_actions)
        self.assertNotIn("context_exit", up.held_actions)
        self.assertNotIn("context_exit", up.tapped_actions)

        # Long press B: below 0.35 s nothing; crossing 0.35 s holds context_exit; release no tap.
        long = ChordResolver()
        long.step(frozenset({Button.EAST}), DEFAULT_BINDINGS, now=1.0)
        below = long.step(frozenset({Button.EAST}), DEFAULT_BINDINGS, now=1.0 + LONG_PRESS_SECONDS - 0.02)
        self.assertNotIn("context_exit", below.held_actions)
        self.assertNotIn("close_ui", below.tapped_actions)
        above = long.step(frozenset({Button.EAST}), DEFAULT_BINDINGS, now=1.0 + LONG_PRESS_SECONDS + 0.02)
        self.assertIn("context_exit", above.held_actions)
        self.assertNotIn("close_ui", above.tapped_actions)
        rel = long.step(frozenset(), DEFAULT_BINDINGS, now=1.6)
        self.assertNotIn("close_ui", rel.tapped_actions)
        self.assertNotIn("context_exit", rel.tapped_actions)

        # LB+B continues to water crops and never leaks Esc/scene button.
        combo = ChordResolver()
        f = combo.step(frozenset({Button.L1, Button.EAST}), DEFAULT_BINDINGS, now=2.0)
        self.assertIn("water_crop", f.tapped_actions)
        self.assertNotIn("context_exit", f.held_actions)
        self.assertNotIn("close_ui", f.tapped_actions)
        hold = combo.step(frozenset({Button.L1, Button.EAST}), DEFAULT_BINDINGS, now=2.0 + LONG_PRESS_SECONDS + 0.1)
        self.assertNotIn("context_exit", hold.held_actions)
        self.assertNotIn("close_ui", hold.tapped_actions)
        release_b = combo.step(frozenset({Button.L1}), DEFAULT_BINDINGS, now=2.6)
        self.assertNotIn("close_ui", release_b.tapped_actions)
        self.assertNotIn("context_exit", release_b.tapped_actions)
        combo.step(frozenset(), DEFAULT_BINDINGS, now=2.7)

    def test_held_esc_is_sent_once_as_key_down_then_release(self) -> None:
        sink = sm.InputSink()
        events: list[tuple[int, bool]] = []
        sink._key = lambda vk, down: (events.append((vk, bool(down))), True)[1]
        sink._mouse_button = lambda _which, _down: True
        sink._move = lambda _dx, _dy: None
        esc = sm.VK["ESC"]

        def frame(held, now):
            sink.apply_actions(
                move_x=0, move_y=0, look_x=0, look_y=0,
                held_actions=frozenset(held), tapped_actions=frozenset(),
                allow_any_window=True, now=now,
            )

        frame({"close_ui"}, 1.0)
        frame({"close_ui"}, 1.1)
        frame({"close_ui"}, 1.2)
        frame(set(), 1.3)
        esc_events = [e for e in events if e[0] == esc]
        self.assertEqual(esc_events, [(esc, True), (esc, False)])


if __name__ == "__main__":
    unittest.main()
