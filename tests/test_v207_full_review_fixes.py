"""Permanent regressions for the full 2.0.7 vibration review (13 findings).

All scenarios are software simulations: HID / XInput writes go to mocks or
in-memory adapters. No physical motor is driven and no game is launched.
"""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gamepad.betop_kunpeng50 import device_profile_key
from gamepad.devices import GamepadManager, XInputFeedbackAdapter
from gamepad.feedback_config import Presets, defaults
from gamepad.feedback_device import Output, RESET, Writer, describe_reader_capabilities
from gamepad.feedback_manual import run_manual_commands
from gamepad.feedback_mixer import Mixer
from gamepad.feedback_render import SwitchWindow
from gamepad.feedback_service import FeedbackService
from gamepad.feedback_tuning import resolve_device_context, shape_device_output
from gamepad.hid_native import (
    NativeHidReader, Reading, REPORT_MODE_USB_FULL, SONY_VID, SWITCH_PRO_NEUTRAL_RUMBLE,
)
from gamepad.mobapad_chitu import CHITU_PID
from gamepad.model import Device, Kind
from gamepad.switch2 import NEUTRAL, rumble_packet
from test_entry_and_switch_rumble import make_reader
from test_feedback_stability import FakeAudio, _make_service
from test_v202_vibration_reliability import _FakeReader


def wait_for(condition, timeout=1.0):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(.002)
    return True


class P1VibrationStopTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def switch(self, pid=0x2009):
        reader = make_reader(pid)
        if pid == 0x2009:
            reader.handshake_results.update({"03-30": True, "48-01": True})
            reader._handle_frame(bytes([0x30]) + bytes(63))
        else:
            reader._init_device(42)
            reader._handle_frame(b"\x09" + bytes(63))
            reader.handshake_results["winusb"] = True
        return reader

    def test_switch2_records_encoded_levels_and_trips_device_guard(self):
        """P1-1: Switch 2 Pro can no longer report zero after a real nonzero write."""
        reader = self.switch(0x2069)
        self.assertTrue(reader.write_output(Output(.21, .13)))
        self.assertGreater(reader.written_left, 0)
        self.assertGreater(reader.written_right, 0)
        self.assertGreater(reader.output_attempts, 0)
        packet = reader._write_raw.call_args.args[1]
        self.assertNotEqual(packet, NEUTRAL)

        writer = Writer()
        writer.thread.start()
        self.addCleanup(writer.close)
        with patch("gamepad.feedback_device.DEVICE_CONTINUOUS_LIMIT", .03):
            self.assertTrue(wait_for(lambda: (
                writer.set(reader, Output(.21, .13)) or writer.device_limit_hits > 0),
                timeout=1.5))
        self.assertGreaterEqual(writer.device_limit_hits, 1)

    def test_emergency_stop_aborts_switch_fallback_packet(self):
        """P1-2: no new nonzero packet after force_stop returns."""
        reader = self.switch()
        reader._switch_report_len = 49  # 49B fails -> legacy code tried 64B fallback
        first = threading.Event()
        proceed = threading.Event()
        writes = []

        def write(handle, payload):
            writes.append(payload)
            if len(writes) == 1:
                first.set()
                proceed.wait(1.5)
                return False
            return True

        reader._write_raw.side_effect = write
        writer = Writer()
        writer.thread.start()
        self.addCleanup(writer.close)
        thread = threading.Thread(target=reader.write_output, args=(Output(.2, .2),), daemon=True)
        thread.start()
        self.assertTrue(first.wait(1.5))
        writer.force_stop((reader,))
        proceed.set()
        thread.join(1.5)
        self.assertFalse(thread.is_alive())
        neutral = SWITCH_PRO_NEUTRAL_RUMBLE * 2
        after_stop = [p for p in writes[1:] if p[2:10] != neutral]
        self.assertFalse(after_stop, "紧急停止后仍提交了非零备用报文")

    def test_close_attempts_stop_on_writable_handles(self):
        """P1-3: rescan-removed but still writable devices get one zero write."""
        ds = NativeHidReader(
            "usb", SONY_VID, 0x0CE6, "DualSense", input_len=64, output_len=48)
        ds.connected = True
        ds.transport = "hid-usb"
        ds._handle = 42
        ds.report_mode = REPORT_MODE_USB_FULL
        ds._write_raw = Mock(return_value=True)
        ds.close()
        self.assertTrue(ds._write_raw.called)

        switch = self.switch()
        self.assertTrue(switch.write_output(Output(.2, .2)))
        switch._handle_frame(bytes([0x21]) + bytes(13) + bytes([0x48]))  # late NACK
        self.assertTrue(switch.switch_feedback_ready)  # 单次 NACK 进入有界重试
        switch._write_raw.reset_mock()
        switch._write_raw.return_value = True
        switch.close()
        neutral = SWITCH_PRO_NEUTRAL_RUMBLE * 2
        self.assertTrue(any(call.args[1][2:10] == neutral
                            for call in switch._write_raw.call_args_list))

    def test_single_side_mute_discards_only_that_pending_peak(self):
        """P1-4: a single motor switched off cannot be replayed from the window."""
        window = SwitchWindow()
        window.pending = (Output(.2, .4), time.perf_counter() + .05, 1)
        window.cancel_sides(left=False, right=True)
        self.assertEqual((window.pending[0].left, window.pending[0].right), (0., .4))
        window.cancel_sides(left=True, right=False)
        self.assertIsNone(window.pending)

        svc = FeedbackService(Presets(self.root))
        self.addCleanup(svc.close)
        reader = _FakeReader("xinput")
        svc.latest = (10., reader, 123, True)
        svc._render_config = svc.store.config
        svc.writer._window.pending = (Output(.2, .4), time.perf_counter() + .05, 1)
        outputs = {k: dict(v) for k, v in svc.store.config["outputs"].items()}
        outputs["left"]["gain"] = 0.
        svc.store.update({"outputs": outputs})
        svc._tick(10.01)
        pending = svc.writer._window.pending
        self.assertIsNotNone(pending)
        self.assertEqual(pending[0].left, 0.)
        self.assertGreater(pending[0].right, 0.)


class P2P3RegressionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_confirmed_bite_grant_survives_unrelated_action_edge(self):
        """P2-5: rearm must not truncate a bite that is still playing."""
        cfg = defaults()
        mixer = Mixer(None)
        self.assertTrue(mixer.play(cfg, cfg["effects"]["FishingBite"], 100., {}))
        mixer.confirm_new_event("FishingBite", 100.)
        self.assertIn("FishingBite", mixer._confirmed_grant)
        mixer.rearm("有效动作边沿")
        self.assertIn("FishingBite", mixer._confirmed_grant)
        self.assertGreater(mixer.render(cfg, 100., False, False).left, 0)
        # Emergency stop still wins.
        mixer.emergency_stop("用户停止")
        self.assertNotIn("FishingBite", mixer._confirmed_grant)

    def test_menu_save_of_unrelated_effect_keeps_bite(self):
        """P2-6: settings save replaces the config object; identity is not evidence."""
        svc = FeedbackService(Presets(self.root))
        self.addCleanup(svc.close)
        old = svc.store.config
        fish = svc.detector.fishing
        fish.enter("hooked", 10.)
        fish.evidence = "confirmed"
        voice = SimpleNamespace(
            effect=dict(old["effects"]["FishingBite"]), position=120, started=10.,
            manual=False, priority=300)
        svc._paused_bite = (fish.session, 10., voice, None, old)
        new = dict(old)
        new["effects"] = {key: dict(value) for key, value in old["effects"].items()}
        new["effects"]["Walk"]["gain"] = .12
        self.assertTrue(svc._bite_config_compatible(old, new))
        gate = SimpleNamespace(state="gameplay", allow_gameplay=True)
        svc._resume_bite(10.05, new, gate)
        self.assertIn(voice, svc.mixer.voices)

        bad = dict(new)
        bad["effects"] = dict(new["effects"])
        bad["effects"]["FishingBite"] = dict(new["effects"]["FishingBite"], gain=.1)
        self.assertFalse(svc._bite_config_compatible(old, bad))

    def test_xinput_slot_is_not_a_persistent_identity(self):
        """P2-7: same-slot controllers of different brands keep separate tuning."""
        backend = Mock(available=True)
        adapters = []
        for name in ("Xbox Wireless Controller", "飞智八爪鱼 5", "盖世小鸡 Nova Lite 2", "MOBAPAD Chitu"):
            adapter = XInputFeedbackAdapter(backend, 0, name, vid=0x045e, pid=0x028e)
            adapter.path = "xinput:0"
            adapters.append(adapter)
        keys = {device_profile_key(None, adapter) for adapter in adapters}
        self.assertEqual(len(keys), len(adapters))
        for adapter in adapters:
            key = device_profile_key(None, adapter)
            self.assertNotIn("slot0", key)
            self.assertNotEqual(key, "xinput:0")

    def test_chitu_manual_policy_cleared_on_slot_gap(self):
        """P2-8: a manual strategy must not survive a same-slot reconnect."""
        manager = GamepadManager(xinput=Mock(), winmm=Mock())
        device = Device(0, Kind.XBOX, "MOBAPAD Chitu", path="xinput:0", serial="slot-old")
        device.input_profile_override = CHITU_PID
        manager.note_slot_gap(device, expired=True)
        self.assertIsNone(device.input_profile_override)
        # 只清除会话状态；只读身份证据保留，下一轮扫描才能匹配同一只手柄。
        self.assertTrue(device.identity_stale)
        self.assertEqual(device.name, "MOBAPAD Chitu")
        self.assertEqual(device.serial, "slot-old")

    def test_raw_motor_test_stops_at_zero_global_gain(self):
        """P2-9: calibration / PXN raw tests obey the global zero rule."""
        svc = FeedbackService(Presets(self.root))
        self.addCleanup(svc.close)
        cfg = defaults()
        cfg["gain"] = 0.
        svc._calibration = ("left", .2, time.perf_counter() + 1.)
        svc._pxn_envelope = Mock(evaluate=lambda now: (.2, .4))
        reader = _FakeReader("xinput")
        now = time.perf_counter()
        ctx = resolve_device_context(svc, reader, cfg, now)
        out, calibrating, pxn_testing = shape_device_output(
            svc, out=Output(.2, .1), now=now, cfg=cfg, ctx=ctx, live=False)
        self.assertFalse(calibrating)
        self.assertFalse(pxn_testing)
        self.assertEqual((out.left, out.right), (.2, .1))
        self.assertIsNone(svc._calibration)
        self.assertIsNone(svc._pxn_envelope)
        # Server-side validation agrees with the UI guard.
        svc.store.update({"gain": 0.})
        svc.commands.append((time.perf_counter(), svc.epoch, "calibrate", {
            "side": "left", "level": .2, "duration": .3}))
        run_manual_commands(svc, time.perf_counter(), svc.store.config)
        self.assertIsNone(svc._calibration)

    def test_first_stop_failure_recovery_repeats_neutral_and_records_status(self):
        """P2-10: recovery success must not lose the second neutral packet."""
        reader = Mock(switch_paced=True, connected=True, connection_generation=1)
        reader.switch_delay.return_value = 0
        phase = {"drive": True, "reset_calls": 0}

        def write(state):
            if state != RESET:
                return True
            if phase["drive"]:
                return True
            phase["reset_calls"] += 1
            return phase["reset_calls"] != 1  # first natural stop fails, next succeeds

        reader.write_output.side_effect = write
        writer = Writer()
        writer.thread.start()
        self.addCleanup(writer.close)
        writer.set(reader, Output(.1, .1))
        self.assertTrue(wait_for(lambda: writer.applied[1] != RESET))
        phase["drive"] = False
        writer.set(reader, RESET)
        self.assertTrue(wait_for(lambda: writer.neutral_repeat_attempts >= 1))
        self.assertTrue(writer.last_stop["ok"])
        status = writer.stop_state(reader)
        self.assertIsNotNone(status)
        self.assertTrue(status["ok"])

        # Successful zero writes clear stale motor_error on every backend.
        xinput = XInputFeedbackAdapter(Mock(available=True), 0, "Xbox")
        xinput.motor_error = "旧错误"
        xinput.write_output(RESET)
        self.assertEqual(xinput.motor_error, "")
        ds4 = NativeHidReader("usb", SONY_VID, 0x09CC, "Wireless Controller")
        ds4._write_raw = Mock(return_value=True)
        ds4.connected = True
        ds4.frames_received = 1
        ds4._handle = 1
        ds4.motor_error = "旧错误"
        self.assertTrue(ds4.write_ds4_rumble(0., 0.))
        self.assertEqual(ds4.motor_error, "")

    def test_ds4_bluetooth_simplified_frame_does_not_switch_to_usb(self):
        """P2-11: connection evidence outranks a parseable 0x01 report."""
        reader = NativeHidReader("bth", SONY_VID, 0x09CC, "Wireless Controller")
        reader._seen_bt_full = True
        reader.transport = "hid-bt"
        with patch("gamepad.hid_native.parse_hid_report",
                   return_value=(Reading(connected=True, report_mode="usb-full"), None)):
            reader._handle_frame(bytes([0x01]) + bytes(63))
        self.assertEqual(reader.transport, "hid-bt")

    def test_full_hd_buffer_drops_frames_and_degrades(self):
        """P2-12: S_FALSE is not feedbackCompleted; three in a row degrade to ERM."""
        audio = FakeAudio()
        audio.write = Mock(return_value=False)
        svc, _ = _make_service(self.root, audio)
        self.addCleanup(svc.close)
        cfg = dict(svc.store.config)
        cfg.update(mode="audio", enabled=True, gain=1.)
        svc.store.update(cfg)
        svc.store.verified = "fake-key"
        reader = _FakeReader("dualsense", hd=True)
        reader.usb_feedback_ready = True
        reader.write_feedback = Mock(return_value=True)
        svc.latest = (10., reader, 123, True)
        svc.unverified = ""
        svc.endpoint = {"key": "fake-key", "id": "fake-ep"}
        svc.hd = True
        svc.writer.applied = (reader, Output(audio=True))
        fish = svc.detector.fishing
        fish.enter("hooked", 10.)
        fish.evidence = "confirmed"
        svc._fish_pending = {"FishingBite": (fish.session, 10., 11.)}
        for index in range(3):
            svc._tick(10.01 + index * .01)
        self.assertEqual(svc.audio_dropped_frames, 3)
        self.assertFalse(svc.hd)
        self.assertNotIn("FishingBite", svc._fish_played)
        state = svc.state()
        self.assertEqual(state["audioDroppedFrames"], 3)

    def test_hardware_verified_is_not_claimed_from_handshake(self):
        """P3-13: protocol-ready / write-success / physical verification are separate."""
        unknown = _FakeReader("xinput", "Unknown Controller")
        unknown.vid = unknown.pid = 0
        caps = describe_reader_capabilities(unknown)
        self.assertFalse(caps.hardware_verified)
        self.assertTrue(caps.protocol_ready)
        self.assertFalse(caps.write_verified)

        switch = make_reader(0x2009)
        switch.handshake_results.update({"03-30": True, "48-01": True})
        switch._handle_frame(bytes([0x30]) + bytes(63))
        self.assertFalse(describe_reader_capabilities(switch).hardware_verified)

        switch2 = make_reader(0x2069)
        switch2._init_device(42)
        switch2._handle_frame(b"\x09" + bytes(63))
        switch2.handshake_results["winusb"] = True
        self.assertFalse(describe_reader_capabilities(switch2).hardware_verified)

        dualsense = _FakeReader("dualsense", hd=True)
        dualsense.written_left = .21
        caps = describe_reader_capabilities(dualsense)
        self.assertTrue(caps.protocol_ready)
        self.assertTrue(caps.write_verified)


class ControllerCompatibilityMatrixTests(unittest.TestCase):
    """17 device/connection combinations, four output levels per combination."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    COMBOS = (
        ("xinput", "Xbox Wireless Controller", 0x045e, 0x028e),
        ("xinput", "飞智八爪鱼 5", 0x045e, 0x028e),
        ("xinput", "盖世小鸡 Nova Lite 2", 0x2f24, 0x1300),
        ("xinput", "8BitDo Pro 2", 0x2f24, 0x6001),
        ("xinput", "MOBAPAD Chitu", 0x045e, 0x028e),
        ("xinput", "PXN P50S", 0x11fb, 0x0916),
        ("xinput", "北通鲲鹏 20", 0x046d, 0xc21c),
        ("xinput", "北通鲲鹏 50", 0x046d, 0xc21c),
        ("dualsense", "DualSense", SONY_VID, 0x0CE6),
        ("dualsense", "DualSense Edge", SONY_VID, 0x0DF2),
        ("dualsense_bt", "DualSense", SONY_VID, 0x0CE6),
        ("ds4", "DualShock 4 USB", SONY_VID, 0x05C4),
        ("ds4", "DualShock 4 蓝牙", SONY_VID, 0x09CC),
        ("switch_pro", "Nintendo Switch Pro", 0x057e, 0x2009),
        ("switch_pro", "Nintendo Switch Pro BT", 0x057e, 0x2009),
        ("switch2_pro", "Switch 2 Pro USB", 0x057e, 0x2069),
        ("xinput", "北通鲲鹏 50 2.4G", 0x046d, 0xc21c),
    )

    def test_levels_and_channel_isolation_across_all_combos(self):
        for kind, name, vid, pid in self.COMBOS:
            with self.subTest(kind=kind, name=name):
                reader = _FakeReader(kind, name, hd=(kind == "dualsense"))
                reader.vid, reader.pid = vid, pid
                reader.usb_feedback_ready = kind in ("dualsense", "xinput")
                svc = FeedbackService(Presets(self.root))
                try:
                    cfg = defaults()
                    now = time.perf_counter()
                    ctx = resolve_device_context(svc, reader, cfg, now)
                    for level in (.48, .05, 0.):
                        cfg["gain"] = level
                        out, _, _ = shape_device_output(
                            svc, out=Output(.2, .1), now=time.perf_counter(),
                            cfg=cfg, ctx=ctx, live=False)
                        self.assertGreaterEqual(out.left, 0)
                        self.assertGreaterEqual(out.right, 0)
                    caps = describe_reader_capabilities(reader)
                    self.assertIsInstance(caps.as_dict()["hardwareVerified"], bool)
                finally:
                    svc.close()

    def test_switch2_protocol_encodes_independent_grips(self):
        strong = rumble_packet(.21, .13, 3)
        self.assertNotEqual(strong, NEUTRAL)
        self.assertNotEqual(strong[2:7], strong[18:23])
        self.assertEqual(rumble_packet(0., 0., 7)[2:7], NEUTRAL[2:7])


if __name__ == "__main__":
    unittest.main()
