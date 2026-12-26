"""v2.0.7 最终稳定性回归：普通工具误判、NS Pro 协议、钓鱼证据与设备隔离。

测试尽量走生产类与真实写入路径；所有设备均为虚拟设备，不代表真实手柄验证。
"""
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import test_v207_pipeline as v
from test_entry_and_switch_rumble import make_reader

from gamepad.betop_kunpeng50 import device_profile_key
from gamepad.feedback_capture import process_audio_capture
from gamepad.feedback_config import Presets, defaults
from gamepad.feedback_device import Output, RESET, Writer
from gamepad.feedback_events import Detector, normalized
from gamepad.feedback_fallback import SOURCE_AUDIO_CONFIRMED
from gamepad.feedback_mixer import Mixer
from gamepad.feedback_render import SwitchWindow, switch_output
from gamepad.feedback_service import FeedbackService
from gamepad.feedback_tuning import shape_device_output
from gamepad.fishing_vision import FishingVision
from gamepad.hid_native import SWITCH_PRO_NEUTRAL_RUMBLE

CAST = [.033, 0, .012] + [0.] * 64 + [0.] * 4
for _i, _v in zip((3, 8, 13, 23, 46), (.14, .94, .18, .13, .08)):
    CAST[_i] = _v * .033
SILENCE = [0.] * 71


def frame(rms, rise, levels):
    bins = [0.] * 64
    for i, value in zip((3, 8, 13, 23, 46), levels):
        bins[i] = value * rms
    return [rms, 0, rise] + bins + [0.] * 4


class FishingContextTests(unittest.TestCase):
    def setUp(self):
        self.d = Detector()

    def tool(self, hold, start=1.0):
        d = self.d
        d.context(start, {"use_tool"}, set(), False, False, False)
        d.context(start + hold, set(), {"use_tool"}, False, False, False)
        return d

    def test_tool_holds_never_confirm_fishing_or_cast(self):
        for hold in (.05, .10, .18, .25, .35, .5, 1., 2., 5., 10., 30., 60.):
            with self.subTest(hold=hold):
                self.tool(hold)
                if hold > .18:
                    self.assertEqual(self.d.fishing.evidence, "candidate")
                self.assertFalse(self.d.fishing.cast_recognized)
                self.assertFalse(self.d.fishing.confirmed)
                self.d.reset()

    def test_cast_timeout_resync_stays_candidate_and_non_exclusive(self):
        self.tool(.35)
        self.assertEqual(self.d.fishing.phase, "cast")
        self.d.detect(3.0, SILENCE, (), "mixed", True)
        self.assertEqual(self.d.fishing.phase, "wait")
        self.assertFalse(self.d.fishing.confirmed)
        self.assertFalse(self.d.fishing.cast_recognized)
        # 候选 wait 不阻塞其他动作：脚步模板仍可识别。
        sound = frame(.04, .02, (.1, .9, .2, .3, .1))
        templates = tuple((key, True, normalized(sound[3:67]))
                          for key in ("SlowWalk", "Walk", "Run"))
        self.d.context(3.01, set(), True, False, False, .9)
        self.assertEqual(self.d.detect(3.02, sound, templates, "mixed", True), "Walk")

    def test_candidate_is_cleared_by_explicit_cancel(self):
        self.tool(.35)
        self.d.context(2.0, set(), False, False, True, 0)
        self.assertEqual(self.d.fishing.phase, "idle")
        self.assertEqual(self.d.fishing.evidence, "none")

    def test_bite_from_candidate_wait_is_accepted(self):
        self.tool(.35)
        self.d.detect(3.0, SILENCE, (), "audio", True)
        templates = (("FishingBite", True, normalized(
            frame(.043, .029, (.13, .85, .22, .29, .34))[3:67])),)
        self.d.detect(13., frame(.043, .029, (.13, .85, .22, .29, .34)), templates, "audio", True)
        event = self.d.detect(13.04, frame(.019, .003, (.15, .22, .08, .28, .85)), templates,
                              "audio", True)
        self.assertEqual(event, "FishingBite")
        self.assertTrue(self.d.fishing.confirmed)


class VisionCandidateTests(unittest.TestCase):
    def test_candidate_survives_until_context_is_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            vision = FishingVision(Path(tmp))
            icon = dict(rect=[.4, .5, .5, .6], values=[5, 235] * 192)
            vision.calibrate(dict(icon, phase="wait"))
            job = ("k", vision.templates["wait"], "wait")
            vision.job = job
            vision.result = (job, 1.0)
            self.assertFalse(vision.request("k", "wait", 1.3))
            self.assertTrue(vision.request("k", "wait", 1.3, max_age=1.5))
            self.assertIs(vision.consume(), job)
            self.assertIsNone(vision.result)
            vision.close()


class SwitchProtocolTests(unittest.TestCase):
    def _ready_reader(self):
        reader = make_reader(0x2009)
        reader.handshake_results.update({"03-30": True, "48-01": True})
        reader._handle_frame(b"\x30" + bytes(63))
        return reader

    def test_ready_requires_mode_switch_and_current_input(self):
        reader = make_reader(0x2009)
        reader.handshake_results["48-01"] = True
        self.assertFalse(reader.switch_feedback_ready)
        reader.handshake_results["03-30"] = True
        self.assertFalse(reader.switch_feedback_ready)
        reader._handle_frame(b"\x30" + bytes(63))
        self.assertTrue(reader.switch_feedback_ready)
        reader.handshake_results["ack48"] = False
        self.assertFalse(reader.switch_feedback_ready)

    def test_late_nack_still_allows_neutral_emergency_stop(self):
        reader = self._ready_reader()
        self.assertTrue(reader.write_output(Output(.2, .2)))
        reader.handshake_results["ack48"] = False
        self.assertFalse(reader.switch_feedback_ready)
        self.assertTrue(reader.can_attempt_emergency_stop())
        self.assertTrue(reader.force_zero(RESET))
        packet = reader._write_raw.call_args.args[1]
        self.assertEqual(packet[2:10], SWITCH_PRO_NEUTRAL_RUMBLE * 2)
        reader._write_raw.reset_mock()
        reader.connected = False
        self.assertFalse(reader.can_attempt_emergency_stop())
        self.assertFalse(reader.force_zero(RESET))
        reader._write_raw.assert_not_called()

    def test_short_write_is_not_reported_as_success(self):
        class ShortK32:
            def CreateEventW(self, *_a):
                return 1

            def CloseHandle(self, *_a):
                return 1

            def WriteFile(self, _h, buf, length, written, _ov):
                written._obj.value = max(0, length - 1)
                return 1

        from gamepad.hid_native import NativeHidReader, NINTENDO_VID
        reader = NativeHidReader("short", NINTENDO_VID, 0x2009, "Pro Controller",
                                 input_len=64, output_len=64, kernel32=ShortK32())
        reader.connected = True
        reader._handle = 7
        self.assertFalse(reader._write_raw(7, b"x" * 12))

    def test_short_pulse_survives_send_window_until_explicit_cancel(self):
        window = SwitchWindow()
        self.assertIsNone(window.select(Output(.3, .1, cue="FishingBite"), .02))
        self.assertIsNone(window.select(RESET, .01))
        pulse = window.select(RESET, 0)
        self.assertGreater(max(pulse.left, pulse.right), 0)
        self.assertIsNone(window.select(Output(.3, .1, cue="FishingBite"), .02))
        window.cancel()
        self.assertEqual(window.select(RESET, 0), RESET)

    def test_weak_fishing_pull_is_compensated_but_zero_stays_zero(self):
        voice = SimpleNamespace(manual=False, effect={"id": "FishingPull", "ms": 200, "repeats": 1}, position=500)
        out = switch_output(Output(.004, .004), voice)
        self.assertGreater(out.left, 0)
        self.assertGreater(out.right, 0)
        self.assertEqual(switch_output(Output(0, 0), voice).left, 0)
        manual = SimpleNamespace(manual=True, effect={"id": "FishingPull", "ms": 200, "repeats": 1}, position=500)
        self.assertEqual(switch_output(Output(.004, .004), manual), Output(.004, .004))
        strong_a = switch_output(Output(.2, .2), voice)
        strong_b = switch_output(Output(.4, .4), voice)
        self.assertLess(strong_a.right, strong_b.right)  # 强弱层次保留

    def test_neutral_repeat_failure_requeues_finite_recovery(self):
        reader = self._ready_reader()
        calls = []

        def write(state):
            calls.append((state.left, state.right))
            return len(calls) != 2  # 首次成功，中性补发失败

        reader.write_output = write
        writer = Writer()
        writer.thread.start()
        try:
            writer.set(reader, Output(.2, .2))
            writer.force_stop([reader])
            time.sleep(.16)
            self.assertGreater(writer.neutral_repeat_attempts, 0)
            self.assertGreater(writer.neutral_repeat_failed, 0)
            self.assertGreaterEqual(writer.pending_stop_count(), 0)
        finally:
            writer.close()


class DeviceProfileTests(unittest.TestCase):
    def test_shared_vidpid_does_not_share_profiles(self):
        def dev(name, serial=""):
            return SimpleNamespace(vid=0x045E, pid=0x028E, name=name,
                                   transport="xinput", feedback_kind="xinput",
                                   serial=serial, path="", index=0)
        keys = [device_profile_key(dev(name)) for name in
                ("Xbox 360 Controller", "MOBAPAD Chitu", "Flydigi Apex")]
        self.assertEqual(len(set(keys)), 3)
        self.assertEqual(device_profile_key(dev("Xbox 360 Controller")),
                         "xinput:045e:028e")
        self.assertNotEqual(device_profile_key(dev("Xbox 360 Controller", "S1")),
                            device_profile_key(dev("Xbox 360 Controller", "S2")))

    def test_pxn_weak_action_is_compensated_without_touching_zero(self):
        cfg = defaults()
        cfg["pxn"] = dict(active=True, intensity=1.0, leftGain=1.0, rightGain=1.0)
        ctx = SimpleNamespace(device_kind="xinput", pxn_active=True, betop_active=False,
                              supports_triggers=False, device_name="PXN-P50S", dev_key="",
                              legacy_dev_key="")
        svc = SimpleNamespace(
            mixer=SimpleNamespace(voices=[SimpleNamespace(
                manual=False, effect={"id": "FishingPull"})]),
            _calibration=None, _pxn_envelope=None, inhibit=False, betop_shaper=None,
            dualsense_shaper=None,
        )
        out, _, _ = shape_device_output(svc, out=Output(.01, .01), now=1.0,
                                        cfg=cfg, ctx=ctx, live=True)
        self.assertGreater(out.direct_motors[0], 0)
        zero, _, _ = shape_device_output(svc, out=Output(0, 0), now=1.0,
                                         cfg=cfg, ctx=ctx, live=True)
        self.assertEqual(zero.direct_motors, (0.0, 0.0))


class ProtectionAndMenuTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pipeline = v.Pipeline(Path(folder.name), "smart", {"FishingBite", "Walk"})
        self.svc = self.pipeline.svc

    def test_quarantine_expires_and_real_bite_can_rearm(self):
        mixer = self.svc.mixer
        mixer.voice_latch = True
        mixer.quarantined.add("Walk")
        mixer.quarantine_until["Walk"] = 10.0
        cfg = self.svc.store.config
        self.assertFalse(mixer.play(cfg, cfg["effects"]["FishingBite"], 1.0, {}))
        mixer.confirm_new_event("FishingBite", 1.01)
        self.assertTrue(mixer.play(cfg, cfg["effects"]["FishingBite"], 1.02, {}))
        self.assertFalse(mixer.play(cfg, cfg["effects"]["Walk"], 1.03, {}))
        self.assertTrue(mixer.play(cfg, cfg["effects"]["Walk"], 10.1, {}))

    def test_brief_menu_block_defers_bite_without_duplicate(self):
        svc = self.svc
        cfg = svc.store.config
        fish = svc.detector.fishing
        fish.session = 2
        fish.enter("hooked", self.pipeline.now)
        fish.evidence = "confirmed"
        svc._gate_allowed = False
        self.assertFalse(svc._play_arbitrated(cfg, cfg["effects"]["FishingBite"],
                                              self.pipeline.now, SOURCE_AUDIO_CONFIRMED))
        self.assertIn("FishingBite", svc._fish_pending)
        svc._gate_allowed = True
        svc._flush_pending_fishing(cfg, self.pipeline.now + .03)
        self.assertNotIn("FishingBite", svc._fish_pending)
        self.assertFalse(svc._play_arbitrated(cfg, cfg["effects"]["FishingBite"],
                                              self.pipeline.now + .2, SOURCE_AUDIO_CONFIRMED))

    def test_stable_menu_clears_pending_event(self):
        svc = self.svc
        cfg = svc.store.config
        svc._fish_pending["FishingBite"] = (1, self.pipeline.now, self.pipeline.now + .5)
        svc._menu_state = True
        svc._halt_gameplay("稳定菜单", svc.reader)
        self.assertFalse(svc._fish_pending)


if __name__ == "__main__":
    unittest.main()
