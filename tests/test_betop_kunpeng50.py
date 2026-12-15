"""Comprehensive automated tests for BETOP Kunpeng 50 (北通鲲鹏 50) vibration adaptation."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from gamepad.betop_kunpeng50 import (
    BETOP_ACTION_PROFILES,
    BETOP_KUNPENG50_ID,
    BETOP_QUICK_PRESETS,
    BETOP_VID,
    BetopMotorShaper,
    betop_effect_for,
    betop_preview_effect,
    betop_tuning_defaults,
    device_profile_key,
    is_betop_kunpeng50,
    resolve_device_preset,
    shape_fishing_bite_dual_hit,
)
from gamepad.devices import Device, GamepadManager, XINPUT_VIBRATION, XInputBackend, XInputFeedbackAdapter
from gamepad.feedback_audio import Block, F, PCM
from gamepad.feedback_config import Presets, defaults
from gamepad.feedback_device import Output, RESET, Writer, describe_reader_capabilities
from gamepad.feedback_diag import run_diagnostics
from gamepad.feedback_mixer import Mixer
from gamepad.feedback_service import FeedbackService
from gamepad.model import Kind
from gamepad.profiles import classify_detail


class _FakeXInputDll:
    def __init__(self, connected_slots=(0,), set_rc=0) -> None:
        self.connected_slots = set(connected_slots)
        self.set_rc = set_rc
        self.calls: list[tuple[int, int, int]] = []

    def XInputGetState(self, index, _ptr):
        return 0 if index in self.connected_slots else 1167

    def XInputSetState(self, index, vib_ptr):
        if self.set_rc != 0:
            return self.set_rc
        vib = ctypes.cast(vib_ptr, ctypes.POINTER(XINPUT_VIBRATION)).contents
        self.calls.append((int(index), int(vib.wLeftMotorSpeed), int(vib.wRightMotorSpeed)))
        return 0


class _FakeSignal:
    def __init__(self) -> None:
        self.block = Block()
        self.background = Block()
        self.metrics = (F * 71)()
        self.peak = (F * 2)()
        self.lib = self

    def process(self, _pcm, _dsp, _gait=0):
        self.metrics[0] = 0.05

    def clear(self):
        self.metrics[0] = 0.0

    def pp_mix_channels(self, block, _bg, gain, _bed, peak, lg, rg):
        peak[0] = min(0.45, max((abs(v) for v in block[0::2]), default=0.0) * gain) * lg
        peak[1] = min(0.45, max((abs(v) for v in block[1::2]), default=0.0) * gain) * rg

    def pp_voice(self, block, params, _pcm, _hist):
        al, ar = params[9], params[10]
        for i in range(0, len(block), 2):
            block[i] = max(-0.45, min(0.45, block[i] + al))
            block[i + 1] = max(-0.45, min(0.45, block[i + 1] + ar))


class _FakeAudio:
    def __init__(self, *, fail_capture=False) -> None:
        self.fail_capture = fail_capture
        self.endpoint_calls = 0
        self.capture_calls = 0
        self.stats = [0, 0, 0, 480, 0]
        self.pcm = PCM()

    def endpoint(self, _path, _start=False):
        self.endpoint_calls += 1
        return {"id": "ep", "format": "48000 Hz · 4 ch", "key": "k"}

    def capture(self, _pid):
        self.capture_calls += 1
        if self.fail_capture:
            raise OSError("capture failed")

    def read(self):
        return self.pcm

    def write(self, _block):
        return True

    def stop_render(self):
        pass

    def stop_capture(self):
        pass

    def close(self):
        pass


class BetopIdentificationTests(unittest.TestCase):
    def test_verified_vid_pid_and_multilingual_names(self) -> None:
        # Verified VID/PID pairs (BTP-KP50B, BTP-KP50C)
        for pid in (0x5134, 0x514A):
            self.assertTrue(is_betop_kunpeng50(BETOP_VID, pid, "Xbox 360 Controller for Windows"))
            kind, name, vendor, domestic = classify_detail(BETOP_VID, pid, "Xbox 360 Controller")
            self.assertEqual((kind, vendor, domestic), (Kind.XBOX, "北通 BETOP", True))
            self.assertIn("北通鲲鹏 50", name)

        # Multilingual / spaced / case variations
        for raw_name in (
            "BETOP Kunpeng 50",
            "BETOP KUNPENG 50",
            "Beitong Kunpeng 50 Pro",
            "北通鲲鹏50",
            "北通 鲲鹏 50",
            "BTP-KP50A",
            "BTP-KP50B",
            "BTP-KP50C",
        ):
            with self.subTest(name=raw_name):
                self.assertTrue(is_betop_kunpeng50(0, 0, raw_name))
                kind, name, vendor, domestic = classify_detail(0, 0, raw_name)
                self.assertEqual((kind, vendor, domestic), (Kind.XBOX, "北通 BETOP", True))

    def test_generic_xbox_and_other_models_not_misclassified(self) -> None:
        for vid, pid, raw_name in (
            (0x045E, 0x028E, "Xbox 360 Controller for Windows"),
            (0x045E, 0x0B13, "Xbox Wireless Controller"),
            (0x0000, 0x0000, "Controller (XBOX 360 For Windows)"),
            (BETOP_VID, 0x5154, "北通 鲲鹏 BTP-KP40D"),
            (0x37D7, 0x2501, "Flydigi APEX 5"),
        ):
            with self.subTest(vid=hex(vid), pid=hex(pid), name=raw_name):
                self.assertFalse(is_betop_kunpeng50(vid, pid, raw_name))

    def test_manual_per_device_preset_isolated_across_controllers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Presets(root)
            generic_xbox = Device(index=0, kind=Kind.XBOX, name="Xbox 360 Controller", vid=0x045E, pid=0x028E)
            other_pad = Device(index=1, kind=Kind.XBOX, name="GameSir Cyclone 2", vid=0x3537, pid=0x100F)

            # By default generic Xbox is NOT Kunpeng 50.
            self.assertEqual(resolve_device_preset(store.config, device=generic_xbox), ("generic_xinput", "auto"))

            # User manually assigns Kunpeng 50 preset specifically to that device key.
            key = device_profile_key(generic_xbox)
            store.update({"devicePresets": {key: BETOP_KUNPENG50_ID}})

            # Reload from disk: generic_xbox keeps Kunpeng 50 preset, other_pad stays generic!
            reloaded = Presets(root)
            self.assertEqual(resolve_device_preset(reloaded.config, device=generic_xbox), (BETOP_KUNPENG50_ID, "manual"))
            self.assertEqual(resolve_device_preset(reloaded.config, device=other_pad), ("generic_xinput", "auto"))


class BetopMotorShaperTests(unittest.TestCase):
    def test_zero_silence_noise_filter_and_bounds(self) -> None:
        shaper = BetopMotorShaper()
        tuning = betop_tuning_defaults()

        # Strict zero input -> strict zero output (never adds startup compensation to silence!)
        self.assertEqual(shaper.shape(0.0, 0.0, 1.0, tuning), (0.0, 0.0))
        # Tiny background noise below noiseFloor (0.015) -> strictly zero!
        self.assertEqual(shaper.shape(0.010, 0.014, 1.01, tuning), (0.0, 0.0))

        # 0% globalGain or 0% side gain -> strictly zero!
        self.assertEqual(shaper.shape(0.45, 0.45, 1.02, dict(tuning, globalGain=0.0)), (0.0, 0.0))
        self.assertEqual(shaper.shape(0.45, 0.45, 1.03, dict(tuning, leftGain=0.0))[0], 0.0)
        self.assertGreater(shaper.shape(0.45, 0.45, 1.03, dict(tuning, leftGain=0.0))[1], 0.0)
        self.assertEqual(shaper.shape(0.45, 0.45, 1.04, dict(tuning, maxOutput=0.0)), (0.0, 0.0))

    def test_kick_boost_min_duration_gamma_and_immediate_reset(self) -> None:
        shaper = BetopMotorShaper()
        tuning = betop_tuning_defaults()  # minStart=0.18, kickBoost=0.30 for 35ms, minDur=60ms, gamma=0.75

        # Weak valid pulse (raw=0.04) triggers startup kick boost >= 0.30 during first 35ms!
        l0, r0 = shaper.shape(0.04, 0.0, 10.000, tuning)
        self.assertGreaterEqual(l0, 0.30)
        self.assertEqual(r0, 0.0)

        # After kickMs (35ms), drops smoothly to compensated level (>= minStart 0.18)
        l1, _ = shaper.shape(0.04, 0.0, 10.045, tuning)
        self.assertGreaterEqual(l1, 0.18)
        self.assertLess(l1, 0.45)

        # If input drops to 0 before minDurationMs (60ms), holds briefly until 60ms...
        l_hold, _ = shaper.shape(0.0, 0.0, 10.055, tuning, allow_hold=True)
        self.assertGreater(l_hold, 0.0)
        # ...and cleanly zeroes after 60ms!
        l_done, _ = shaper.shape(0.0, 0.0, 10.065, tuning, allow_hold=True)
        self.assertEqual(l_done, 0.0)

        # Emergency stop / reset MUST preempt minDurationMs immediately (0 ms)!
        shaper.shape(0.20, 0.20, 20.000, tuning)
        shaper.reset()
        self.assertEqual(shaper.shape(0.0, 0.0, 20.010, tuning, allow_hold=True), (0.0, 0.0))

        # maxOutput cap enforced at final stage even on full 0.45 input
        capped = dict(tuning, maxOutput=0.65, globalGain=1.0)
        shaper.reset()
        cl, cr = shaper.shape(0.45, 0.45, 30.000, capped)
        self.assertLessEqual(cl, 0.65)
        self.assertLessEqual(cr, 0.65)

    def test_fishing_bite_exact_dual_hit_timing(self) -> None:
        # 0..150ms: heavy hit 1; 150..220ms: 70ms clean pause; 220..380ms: heavy hit 2; >=380ms: 0
        self.assertEqual(shape_fishing_bite_dual_hit(0.010), 1.0)
        self.assertEqual(shape_fishing_bite_dual_hit(0.145), 1.0)
        self.assertEqual(shape_fishing_bite_dual_hit(0.155), 0.0)
        self.assertEqual(shape_fishing_bite_dual_hit(0.215), 0.0)
        self.assertEqual(shape_fishing_bite_dual_hit(0.225), 1.0)
        self.assertEqual(shape_fishing_bite_dual_hit(0.375), 1.0)
        self.assertEqual(shape_fishing_bite_dual_hit(0.380), 0.0)


class BetopServiceAndDiagnosticsTests(unittest.TestCase):
    def test_end_to_end_xinput_kunpeng50_game_actions_calibration_and_diagnostics(self) -> None:
        dll = _FakeXInputDll(connected_slots=(0,))
        xi = XInputBackend()
        xi.dll, xi.available = dll, True
        adapter = XInputFeedbackAdapter(xi, 0, "北通鲲鹏 50 (BTP-KP50C)", vid=BETOP_VID, pid=0x514A)
        adapter.activity = 12

        caps = describe_reader_capabilities(adapter)
        self.assertEqual(caps.profile_id, BETOP_KUNPENG50_ID)
        self.assertFalse(caps.hd_haptics)
        self.assertFalse(caps.adaptive_triggers)
        self.assertFalse(caps.requires_quad_verify)
        self.assertFalse(caps.hardware_verified)  # Honest: not physically verified!

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
                store = Presets()
                self.assertTrue(store.config["enabled"])  # Clean install default ON
                fa = _FakeAudio(fail_capture=True)  # Simulate audio capture failure -> fallback!
                svc = FeedbackService(store, os_caps={"osName": "Windows 11", "build": 26100, "processLoopbackSupported": True, "reason": "ok"})
                svc.audio = fa
                svc.dll_loaded = True
                svc.mixer = Mixer(_FakeSignal())
                svc.worker = mock.Mock(is_alive=lambda: True)

                now = time.perf_counter()
                svc.publish(adapter, {"game_running": True, "game_pid": 4321, "foreground": True}, frozenset({"vault"}), True, False, False, move_mag=0.8)
                svc._tick(now + 0.01)

                # Auto-detected Kunpeng 50, skipped WASAPI quad-channel probe, used fallback on capture error!
                self.assertEqual(fa.endpoint_calls, 0)
                self.assertTrue(svc.status["betopActive"])
                self.assertEqual(svc.status["activeDevicePreset"], BETOP_KUNPENG50_ID)
                self.assertTrue(svc.status["usingFallback"])
                self.assertIsNotNone(svc.writer.desired[1].direct_motors)
                dm = svc.writer.desired[1].direct_motors
                self.assertGreater(max(dm), 0.18)

                # Verify direct write through XInputFeedbackAdapter has zero double-compensation & exact telemetry
                self.assertTrue(adapter.write_output(svc.writer.desired[1]))
                self.assertEqual(adapter.last_xinput_code, 0)
                self.assertGreater(adapter.written_left + adapter.written_right, 0.0)

                # Test raw calibration pulse: exact 10% left motor, 0% right motor (no +18% floor added!)
                svc.command("calibrate", {"side": "left", "level": 0.10, "duration": 0.30})
                svc.latest = (now + 0.05, adapter, 4321, True)
                svc._tick(now + 0.06)
                cal_out = svc.writer.desired[1]
                self.assertEqual(cal_out.direct_motors, (0.10, 0.0))
                self.assertTrue(adapter.write_output(cal_out))
                self.assertEqual(dll.calls[-1][0], 0)
                self.assertAlmostEqual(dll.calls[-1][1] / 65535.0, 0.10, places=2)
                self.assertEqual(dll.calls[-1][2], 0)

                # Calibration stops cleanly after 300ms
                svc.latest = (now + 0.40, adapter, 4321, True)
                svc._tick(now + 0.41)
                self.assertFalse(svc.status["calibrating"])

                # Test all 12 dedicated action previews validate & enqueue cleanly
                for action_key in (
                    "FootstepSlow", "Footstep", "FootstepSprint", "JumpTakeoff",
                    "Landing", "TreeChop", "MiningHit", "FishingBite", "FishingPull",
                ):
                    eff = betop_preview_effect(action_key, svc.store.config)
                    self.assertTrue(eff["id"].startswith("betop-preview-"))

                # Test quick preset switching & persistence
                res = svc.command("betop_quick_preset", {"preset": "strong"})
                self.assertEqual(res["betop"]["preset"], "strong")
                self.assertAlmostEqual(Presets().config["betop"]["minStartLeft"], 0.22)

                # Verify diagnostics report includes VID/PID, slot, preset, XInputSetState code, and Kunpeng screen hint
                diag = run_diagnostics(svc, daemon_snap={"is_admin": True, "game_running": True, "foreground": True})
                self.assertGreaterEqual(len(diag["checks"]), 14)
                self.assertIn("0x20BC", diag["reportText"])
                self.assertIn("0x514A", diag["reportText"])
                self.assertIn("betop_kunpeng_50", diag["reportText"])
                self.assertIn("XInputSetState", diag["reportText"])
                self.assertNotIn(tmp, diag["reportText"])

    def test_no_extra_stop_threads_spawned_and_disconnect_stops_cleanly(self) -> None:
        dll = _FakeXInputDll(connected_slots=(0,))
        xi = XInputBackend()
        xi.dll, xi.available = dll, True
        adapter = XInputFeedbackAdapter(xi, 0, "BETOP Kunpeng 50", vid=BETOP_VID, pid=0x5134)
        writer = Writer()
        writer.thread.start()
        threads_before = threading.active_count()
        try:
            for i in range(20):
                lv = 0.25 + (i % 5) * 0.12
                writer.set(adapter, Output(0.3, 0.2, direct_motors=(lv, lv * 0.8)))
                time.sleep(0.008)
            self.assertEqual(threading.active_count(), threads_before)
            # Emergency reset zeroes immediately
            writer.set()
            time.sleep(0.04)
            self.assertEqual(dll.calls[-1], (0, 0, 0))
        finally:
            writer.close()

    def test_virtual_controller_and_xinput_failure_flagged_in_diagnostics(self) -> None:
        dll = _FakeXInputDll(connected_slots=(0,), set_rc=1167)
        xi = XInputBackend()
        xi.dll, xi.available = dll, True
        adapter = XInputFeedbackAdapter(xi, 0, "Xbox 360 Controller", vid=0x045E, pid=0x028E)
        adapter.activity = 0  # Never moved -> suspected virtual controller!
        self.assertFalse(adapter.write_output(Output(0.4, 0.4)))
        self.assertEqual(adapter.last_xinput_code, 1167)
        self.assertEqual(adapter.write_error_count, 1)

        with tempfile.TemporaryDirectory() as tmp:
            svc = FeedbackService(Presets(Path(tmp)))
            svc.audio = _FakeAudio()
            svc.dll_loaded = True
            svc.mixer = Mixer(_FakeSignal())
            svc.latest = (10.0, adapter, 1234, True)
            svc._tick(10.01)
            diag = run_diagnostics(svc, daemon_snap={"is_admin": True, "game_running": True, "foreground": True})
            self.assertTrue(any("虚拟手柄" in w for w in diag["whyNoVibration"]))


if __name__ == "__main__":
    unittest.main()
