"""Regression coverage for the 2.0.7 post-review fixes."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from gamepad.betop_kunpeng50 import resolve_input_profile
from gamepad.feedback_audio import DLL
from gamepad.feedback_config import Presets, defaults
from gamepad.feedback_device import MAX_STOP_TOTAL_ATTEMPTS, Output, RESET, Writer
from gamepad.feedback_mixer import Mixer
from gamepad.feedback_service import FeedbackService
from gamepad.model import Device, Kind
from test_entry_and_switch_rumble import make_reader
from test_v207_pipeline import Pipeline, SILENCE, SOUNDS


class ReviewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def switch(self):
        r = make_reader(0x2009)
        r.handshake_results.update({"03-30": True, "48-01": True})
        r._handle_frame(bytes([0x30]) + bytes(63))
        return r

    def test_nack_between_lengths_only_allows_neutral(self):
        r = self.switch()

        def reject(handle, packet):
            r._handle_frame(bytes([0x21]) + bytes(13) + bytes([0x48]))
            return False

        r._write_raw.side_effect = reject
        self.assertFalse(r.write_output(Output(.2, .2)))
        self.assertEqual(r._write_raw.call_count, 1)
        # 单次 NACK 进入有界重试，不再永久关闭震动；但同一批次不补发非零包。
        self.assertTrue(r.switch_feedback_ready)
        r._write_raw.side_effect = None
        self.assertTrue(r.force_zero(RESET))
        self.assertEqual(r._write_raw.call_args.args[1][2:10], bytes.fromhex("00014040") * 2)

    def test_normal_stop_clears_uncertainty(self):
        for success in (False, True):
            r = self.switch()
            r._write_raw.return_value = success
            self.assertEqual(r.write_output(Output(.2, .2)), success)
            self.assertTrue(r.hardware_may_be_active)
            r._write_raw.return_value = True
            self.assertTrue(r.force_zero(RESET))
            self.assertFalse(r.hardware_may_be_active)
            self.assertFalse(r.nonzero_write_uncertain)
            self.assertEqual(r.last_stop_success_generation, r.connection_generation)
            self.assertEqual((r.written_left, r.written_right), (0, 0))

    def test_independent_stops_do_not_share_recovery_budget(self):
        r = Mock(switch_paced=True, connected=True, connection_generation=1)
        r.switch_delay.return_value = 0
        r.write_output.return_value = True
        w = Writer()
        w.thread.start()
        self.addCleanup(w.close)

        def wait_for(condition):
            deadline = time.monotonic() + 1
            while not condition():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.002)

        for i in range(MAX_STOP_TOTAL_ATTEMPTS + 1):
            w.set(r, Output(.1, .1))
            wait_for(lambda: w.applied[1] != RESET)
            if i == MAX_STOP_TOTAL_ATTEMPTS:
                r.write_output.side_effect = [True, False, True, True]
            w.set(r)
            wait_for(lambda: w.neutral_repeat_attempts > i)
        wait_for(lambda: w.neutral_repeat_attempts > MAX_STOP_TOTAL_ATTEMPTS + 1)
        self.assertEqual(w.neutral_repeat_failed, 1)
        self.assertTrue(w.last_stop["ok"])
        self.assertEqual(w.pending_stop_count(), 0)
        r.write_output.side_effect = None

    def test_real_voice_limit_allows_confirmed_bite(self):
        cfg = defaults()
        m = Mixer(None)
        for i in range(605):
            now = 100 + i / 100
            if i % 100 == 0:
                key = "TreeChop" if i % 200 == 0 else "MiningHit"
                self.assertTrue(m.play(cfg, dict(cfg["effects"][key], ms=1100), now, {}))
            m.render(cfg, now, False, False)
        self.assertEqual((m.voice_limit_hits, m.bg_limit_hits), (1, 0))
        self.assertFalse(m.play(cfg, cfg["effects"]["Walk"], 106.1, {}))
        m.confirm_new_event("FishingBite", 106.1)
        self.assertTrue(m.play(cfg, cfg["effects"]["FishingBite"], 106.1, {}))
        self.assertGreater(m.render(cfg, 106.1, False, False).left, 0)

    @unittest.skipUnless(DLL.exists(), "build PetitAudio first")
    def test_bite_continues_without_repeating_attack(self):
        def play(length):
            p = Pipeline(self.root, "audio", {"FishingBite"})
            self.addCleanup(p.svc.close)
            levels = []
            for i in range(245):
                menu = 159 <= i < 159 + length
                p.svc._menu_state = menu
                peak = p.frame(SOUNDS.get(i, SILENCE), ("use_tool",) if 5 <= i < 40 else (), menu=menu)
                if menu:
                    self.assertEqual(peak, 0)
                elif peak:
                    levels.append(peak)
            return levels

        normal = play(0)
        self.assertGreater(len(normal), 10)
        for length in (1, 10, 19):
            self.assertEqual(play(length), normal)
        self.assertEqual(play(25), normal[:1])

    def test_auto_restores_chitu_after_generic_and_restart(self):
        svc = FeedbackService(Presets(self.root))
        self.addCleanup(svc.close)
        dev = Device(0, Kind.XBOX, "MOBAPAD Chitu", path="hid-test")
        svc.set_connected_device(dev)
        svc.command("set_device_preset", {"preset": "generic_xinput"})
        self.assertEqual(resolve_input_profile(svc.store.config, device=dev), ("generic", "manual"))
        svc.command("set_device_preset", {"preset": "auto"})
        for store in (svc.store, Presets(self.root)):
            self.assertEqual(resolve_input_profile(store.config, device=dev), ("mobapad_chitu", "auto"))

    def test_volatile_profiles_and_legacy_overflow(self):
        svc = FeedbackService(Presets(self.root))
        self.addCleanup(svc.close)
        for i in range(129):
            svc.set_connected_device(Device(0, Kind.XBOX, "Xbox", session_key=str(i)))
            svc.command("set_device_preset", {"preset": "mobapad_chitu"})
        svc.store.update({"gain": .31})
        path = svc.store.file
        raw = json.loads(path.read_bytes())
        self.assertFalse(raw["inputProfiles"])
        raw["inputProfiles"] = svc.store.config["inputProfiles"]
        path.write_text(json.dumps(raw), encoding="utf-8")
        loaded = Presets(self.root)
        self.assertFalse(loaded.error)
        self.assertEqual(loaded.config["gain"], .31)
        self.assertFalse(loaded.config["inputProfiles"])
        loaded.update({"inputProfiles": {f"chitu:{i}": "generic" for i in range(128)}})
        with self.assertRaises(ValueError):
            loaded.update({"inputProfiles": {"chitu:more": "generic"}})
        self.assertFalse(Presets(self.root).error)
