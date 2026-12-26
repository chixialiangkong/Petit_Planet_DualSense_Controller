"""v2.0.6 mandatory regressions: vibration source independence + Mobapad Chitu trigger.

All tests use isolated temp config directories and simulated devices. No real
SendInput to a desktop, no user settings, no hardware I/O.
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from gamepad.bindings import DEFAULT_BINDINGS
from gamepad.daemon import DISCONNECT_GRACE_FRAMES, Daemon, Hub
from gamepad.engine import EngineConfig, Engine
from gamepad.feedback_audio import Block, F
from gamepad.feedback_config import (
    Presets, action_gain, defaults, movement_gain,
)
from gamepad.feedback_fallback import (
    ActionEventArbiter, ControllerActionFallback, SOURCE_AUDIO_CONFIRMED,
    SOURCE_FALLBACK,
)
from gamepad.feedback_mixer import Mixer
from gamepad.feedback_service import FeedbackService
from gamepad.hid_native import NativeHidReader
from gamepad.mobapad_chitu import (
    CHITU_TRIGGER_RELEASE_FRAMES, chitu_engine_patch, is_mobapad_chitu,
)
from gamepad.model import Button, Reading
from gamepad.profiles import classify_detail, Kind
from gamepad.sink import MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP

if __package__:
    from .test_xbox_chat_regression import _Harness
    from .test_v202_vibration_reliability import _FakeReader
else:
    from test_xbox_chat_regression import _Harness
    from test_v202_vibration_reliability import _FakeReader


class _SplitSignal:
    """Minimal split-DSP signal: captures independent ambient/step bed gains."""

    split = True

    def __init__(self) -> None:
        self.lib = self
        self.block = Block()
        self.ambient = Block()
        self.step = Block()
        self.metrics = (F * 71)()
        self.peak = (F * 2)()
        self.beds = []
        self.voice_calls = 0

    def clear(self) -> None:
        for buf in (self.block, self.ambient, self.step, self.metrics, self.peak):
            for i in range(len(buf)):
                buf[i] = 0.0

    def process(self, _pcm, _cfg, _gait=0) -> None:
        pass

    def pp_voice(self, block, params, _pcm, _history) -> None:
        self.voice_calls += 1
        for i in range(0, len(block), 2):
            block[i] = max(-.45, min(.45, block[i] + params[9]))
            block[i + 1] = max(-.45, min(.45, block[i + 1] + params[10]))

    def pp_mix_channels_split(self, dst, ambient, step, gain, ambient_bed, step_bed,
                              peak, left, right) -> None:
        self.beds.append((ambient_bed, step_bed))
        peak[0] = peak[1] = 0.0
        for i in range(len(dst)):
            value = (dst[i] + ambient[i] * ambient_bed + step[i] * step_bed) * gain
            value = max(-.45, min(.45, value)) * (left if i % 2 == 0 else right)
            dst[i] = value
            peak[i % 2] = max(peak[i % 2], abs(value))


def _cfg():
    return defaults()


def _mixer(cfg=None):
    sig = _SplitSignal()
    mixer = Mixer(sig)  # Mixer.clear() empties native buffers on construction
    sig.ambient[:] = [.4] * len(sig.ambient)
    sig.step[:] = [.4] * len(sig.step)
    return mixer, sig, cfg or _cfg()


def _ids(effects):
    return [e["id"] for e in effects]


class VibrationIndependenceTests(unittest.TestCase):
    """20 scenarios: each action switch is independent of every other source."""

    def test_01_walk_off_run_on(self):
        cfg = _cfg()
        cfg["effects"]["Walk"]["enabled"] = False
        fb = ControllerActionFallback()
        fb.step(1.0, frozenset(), True, .7, False, False, cfg, action_gain)
        normal = fb.step(1.1, frozenset(), True, .7, False, False, cfg, action_gain)
        self.assertEqual(_ids(normal), [])
        fb.reset()
        fb.step(2.0, frozenset({"sprint"}), True, .95, False, False, cfg, action_gain)
        run = fb.step(2.1, frozenset({"sprint"}), True, .95, False, False, cfg, action_gain)
        self.assertEqual(_ids(run), ["Run"])
        self.assertEqual(movement_gain(cfg, 3), cfg["effects"]["Run"]["gain"])

    def test_02_walk_on_run_off(self):
        cfg = _cfg()
        cfg["effects"]["Run"]["enabled"] = False
        fb = ControllerActionFallback()
        fb.step(1.0, frozenset(), True, .7, False, False, cfg, action_gain)
        walk = fb.step(1.1, frozenset(), True, .7, False, False, cfg, action_gain)
        self.assertEqual(_ids(walk), ["Walk"])
        fb.reset()
        fb.step(2.0, frozenset({"sprint"}), True, .95, False, False, cfg, action_gain)
        self.assertEqual(_ids(fb.step(2.1, frozenset({"sprint"}), True, .95, False, False,
                                     cfg, action_gain)), [])
        self.assertEqual(movement_gain(cfg, 2), cfg["effects"]["Walk"]["gain"])

    def test_03_only_fishing_enabled(self):
        cfg = _cfg()
        for key in ("SlowWalk", "Walk", "Run", "Footstep", "TreeChop", "MiningHit",
                    "JumpTakeoff", "Landing", "ToolSwing"):
            cfg["effects"][key]["enabled"] = False
        m, _sig, _ = _mixer(cfg)
        self.assertTrue(m.play(cfg, cfg["effects"]["FishingBite"], 1.0, {}))
        out = m.render(cfg, 1.0, False, False, gait=2, moving=False)
        self.assertGreater(max(out.left, out.right), 0)
        self.assertEqual(movement_gain(cfg, 2), 0)
        self.assertEqual(action_gain(cfg, cfg["effects"]["TreeChop"]), 0)

    def test_04_only_chop_enabled(self):
        cfg = _cfg()
        for key in ("SlowWalk", "Walk", "Run", "Footstep", "MiningHit", "FishingBite",
                    "FishingPull", "JumpTakeoff", "Landing"):
            cfg["effects"][key]["enabled"] = False
        m, _sig, _ = _mixer(cfg)
        self.assertTrue(m.play(cfg, cfg["effects"]["TreeChop"], 1.0, {}))
        self.assertGreater(max(m.render(cfg, 1.0, False, False).left,
                               m.render(cfg, 1.0, False, False).right), 0)
        self.assertEqual(action_gain(cfg, cfg["effects"]["MiningHit"]), 0)

    def test_05_only_mining_enabled(self):
        cfg = _cfg()
        for key in ("SlowWalk", "Walk", "Run", "Footstep", "TreeChop", "FishingBite",
                    "FishingPull", "JumpTakeoff", "Landing"):
            cfg["effects"][key]["enabled"] = False
        m, _sig, _ = _mixer(cfg)
        self.assertTrue(m.play(cfg, cfg["effects"]["MiningHit"], 1.0, {}))
        self.assertGreater(max(m.render(cfg, 1.0, False, False).left,
                               m.render(cfg, 1.0, False, False).right), 0)
        self.assertEqual(action_gain(cfg, cfg["effects"]["TreeChop"]), 0)

    def test_06_only_jump_and_landing(self):
        cfg = _cfg()
        for key in ("SlowWalk", "Walk", "Run", "Footstep", "TreeChop", "MiningHit",
                    "FishingBite", "FishingPull", "ToolSwing"):
            cfg["effects"][key]["enabled"] = False
        m, _sig, _ = _mixer(cfg)
        self.assertTrue(m.play(cfg, cfg["effects"]["JumpTakeoff"], 1.0, {}))
        self.assertTrue(m.play(cfg, cfg["effects"]["Landing"], 1.1, {}))
        self.assertEqual({v.effect["id"] for v in m.voices}, {"JumpTakeoff", "Landing"})
        self.assertEqual(movement_gain(cfg, 1), 0)

    def test_07_bite_off_pull_on(self):
        cfg = _cfg()
        cfg["effects"]["FishingBite"]["enabled"] = False
        m, _sig, _ = _mixer(cfg)
        self.assertFalse(m.play(cfg, cfg["effects"]["FishingBite"], 1.0, {}))
        self.assertTrue(m.play(cfg, cfg["effects"]["FishingPull"], 1.1, {}))
        # Detector state is unaffected by the output switch.
        from gamepad.feedback_events import Fishing
        f = Fishing()
        f.enter("wait", 1.0)
        self.assertEqual(f.phase, "wait")

    def test_08_bite_on_pull_off(self):
        cfg = _cfg()
        cfg["effects"]["FishingPull"]["enabled"] = False
        m, _sig, _ = _mixer(cfg)
        self.assertTrue(m.play(cfg, cfg["effects"]["FishingBite"], 1.0, {}))
        self.assertFalse(m.play(cfg, cfg["effects"]["FishingPull"], 1.0, {}))

    def test_09_single_strength_change_is_local(self):
        cfg = _cfg()
        before = (cfg["effects"]["TreeChop"]["gain"], cfg["effects"]["MiningHit"]["gain"])
        cfg["effects"]["TreeChop"]["gain"] = .31
        self.assertEqual(cfg["effects"]["MiningHit"]["gain"], before[1])
        self.assertNotEqual(cfg["effects"]["TreeChop"]["gain"], before[0])

    def test_10_all_actions_off_is_silent(self):
        cfg = _cfg()
        for eff in cfg["effects"].values():
            eff["enabled"] = False
        cfg["ambient"] = False
        m, sig, _ = _mixer(cfg)
        out = m.render(cfg, 1.0, False, True, gait=2, moving=True)
        self.assertEqual((out.left, out.right), (0, 0))
        self.assertEqual(sig.beds[-1], (0, 0))

    def test_11_global_switch_has_priority(self):
        cfg = _cfg()
        cfg["enabled"] = False
        cfg["mode"] = "controller"
        m, sig, _ = _mixer(cfg)
        out = m.render(cfg, 1.0, False, True, gait=2, moving=True)
        self.assertEqual((out.left, out.right), (0, 0))
        self.assertEqual(sig.beds[-1], (0, 0))

    def test_12_save_and_reload_preserves_independent_switches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Presets(root)
            store.update({"effects": {"Walk": {"enabled": False, "gain": .27},
                                      "Run": {"enabled": True, "gain": .81}}})
            again = Presets(root).config
            self.assertFalse(again["effects"]["Walk"]["enabled"])
            self.assertAlmostEqual(again["effects"]["Walk"]["gain"], .27)
            self.assertAlmostEqual(again["effects"]["Run"]["gain"], .81)

    def test_13_legacy_config_migration_maps_footstep_and_backs_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = defaults()
            old["version"] = 2
            for key in ("SlowWalk", "Walk", "Run", "ToolSwing", "FishingCast"):
                old["effects"].pop(key, None)
            old["effects"]["Footstep"]["enabled"] = False
            old["effects"]["Footstep"]["gain"] = .44
            raw = json.dumps(old, ensure_ascii=False).encode("utf8")
            (root / "settings.json").write_bytes(raw)
            store = Presets(root)
            self.assertEqual(store.migrated_from, 2)
            self.assertTrue((root / "settings.before-v2.0.6.json").exists())
            self.assertFalse(store.config["effects"]["Walk"]["enabled"])
            self.assertFalse(store.config["effects"]["Run"]["enabled"])
            self.assertAlmostEqual(store.config["effects"]["Walk"]["gain"], .44)
            self.assertFalse(store.config["ambient"])

    def test_14_static_sixty_seconds_no_automatic_vibration(self):
        cfg = _cfg()
        m, sig, _ = _mixer(cfg)
        for i in range(3600):
            out = m.render(cfg, 1.0 + i / 60, False, True, gait=0, moving=False)
            self.assertEqual((out.left, out.right), (0, 0))
        self.assertEqual(sig.beds[-1], (0, 0))

    def test_15_continuous_background_music_never_drives_motor_by_default(self):
        cfg = _cfg()
        cfg["ambient"] = False
        m, sig, _ = _mixer(cfg)
        for i in range(300):
            m.render(cfg, 1.0 + i / 100, False, True, gait=0, moving=False)
        self.assertEqual(sig.beds[-1][0], 0)
        cfg["ambient"] = True
        self.assertEqual(m.render(cfg, 4.0, False, True).left, 0)
        self.assertTrue(all(pair == (0, 0) for pair in sig.beds))

    def test_16_tool_held_thirty_seconds_no_periodic_cue(self):
        cfg = _cfg()
        fb = ControllerActionFallback()
        emitted = []
        held = frozenset({"use_tool"})
        for i in range(1800):
            actions = held if i else frozenset()
            emitted.extend(e["id"] for e in fb.step(i / 60, actions, False, 0., False, False,
                                                    cfg, action_gain))
        self.assertEqual(emitted.count("ToolSwing"), 1)
        self.assertNotIn("TreeChop", emitted)
        self.assertNotIn("MiningHit", emitted)

    def test_17_focus_pause_exit_stops_all_voices(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = FeedbackService(Presets(Path(tmp)), audio_factory=lambda: (_ for _ in ()).throw(OSError("none")))
            cfg = svc.store.config
            self.assertTrue(svc.mixer.play(cfg, cfg["effects"]["TreeChop"], 1.0, {}))
            svc.stop()
            self.assertFalse(svc.mixer.voices)
            self.assertTrue(svc.inhibit is False)

    def test_18_emergency_stop_cannot_be_bypassed(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = FeedbackService(Presets(Path(tmp)), audio_factory=lambda: (_ for _ in ()).throw(OSError("none")))
            reader = _FakeReader()
            svc.store.update({"mode":"controller"})
            game = {"game_pid":123, "foreground":True}
            svc.publish(reader, game, {"use_tool"}, False, False, False)
            svc._tick(time.perf_counter())
            self.assertGreater(svc.writer.desired[1].left, 0)
            svc.command("stop", {})
            self.assertTrue(svc.inhibit)
            svc.publish(reader, game, {"vault"}, True, False, False, move_mag=.9)
            svc._tick(time.perf_counter())
            self.assertTrue(reader.outputs)
            self.assertEqual((reader.outputs[-1].left, reader.outputs[-1].right), (0, 0))
            self.assertIsNone(svc.writer.desired[0])
            self.assertFalse(svc.mixer.voices)

    def test_19_reconnect_has_no_stale_voice_or_bed(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = FeedbackService(Presets(Path(tmp)), audio_factory=lambda: (_ for _ in ()).throw(OSError("none")))
            cfg = svc.store.config
            svc.mixer.play(cfg, cfg["effects"]["FishingBite"], 1.0, {})
            reader = SimpleNamespace(path="fake", feedback_ready=True)
            svc.stop(previous=reader)
            self.assertFalse(svc.mixer.voices)
            self.assertGreater(svc.epoch, 0)

    def test_20_audio_and_input_same_action_never_duplicates(self):
        arb = ActionEventArbiter()
        cfg = _cfg()
        m = Mixer(None)
        ok1 = arb.accept(1.0, "JumpTakeoff", SOURCE_AUDIO_CONFIRMED, active_voices=m.voices)
        ok2 = arb.accept(1.04, "JumpTakeoff", SOURCE_FALLBACK, active_voices=m.voices)
        self.assertTrue(ok1[0])
        self.assertFalse(ok2[0])
        self.assertEqual(arb.dedup_dropped, 1)


class _ChituHarness(_Harness):
    """Default LT=use_tool fishing layout, with deliberately conflicting wheel removed."""

    def __init__(self, tmp: Path, *, name: str = "魔派 赤兔 2"):
        super().__init__(tmp, kind=Kind.XBOX, name=name, transport="xinput", vid=0x045E, pid=0x0B13)
        self.store.update({"use_tool": "l2", "tool_wheel": ""})
        self.daemon._apply_scanned_devices_locked([self.device])

    def hold(self, frames: int, lt: float = .9, *, dt: float = 1 / 120, **kw):
        for _ in range(frames):
            self.step(lt=lt, dt=dt, **kw)


class ChituTriggerStabilityTests(unittest.TestCase):
    """20 scenarios: LT hold produces exactly one Down and zero premature Up."""

    def test_01_chitu_recognized_by_name_only(self):
        self.assertTrue(is_mobapad_chitu("Mobapad Chitu 2"))
        self.assertTrue(is_mobapad_chitu("魔派赤兔 HD"))
        self.assertEqual(classify_detail(0x045E, 0x0B13, "魔派赤兔 2")[0], Kind.XBOX)

    def test_02_generic_xbox_never_misidentified(self):
        for name in ("Xbox 360 Controller", "Xbox One Controller", "Xbox Series X Controller",
                     "Generic XInput Controller", "Controller"):
            self.assertFalse(is_mobapad_chitu(name))
        self.assertNotIn("赤兔", classify_detail(0x045E, 0x0B13, "Xbox 360 Controller")[1])

    def test_03_chitu_preset_only_touches_release_frames(self):
        cfg = EngineConfig()
        before = (cfg.trigger_threshold, cfg.trigger_release, cfg.deadzone_left)
        cfg.update(chitu_engine_patch())
        self.assertEqual(cfg.trigger_release_frames, CHITU_TRIGGER_RELEASE_FRAMES)
        self.assertEqual((cfg.trigger_threshold, cfg.trigger_release, cfg.deadzone_left), before)

    def test_04_hold_ten_seconds(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            h.hold(1200, dt=1 / 120)
            self.assertEqual((h.user32.mouse_left_downs(), h.user32.mouse_left_ups()), (1, 0))

    def test_05_hold_thirty_seconds(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            h.hold(1800, dt=1 / 60)
            self.assertEqual((h.user32.mouse_left_downs(), h.user32.mouse_left_ups()), (1, 0))

    def test_06_hold_sixty_seconds(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            h.hold(3600, dt=1 / 60)
            self.assertEqual((h.user32.mouse_left_downs(), h.user32.mouse_left_ups()), (1, 0))

    def test_07_single_zero_frame_does_not_release(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            h.hold(30)
            h.step(lt=0.0)
            h.hold(30)
            self.assertEqual((h.user32.mouse_left_downs(), h.user32.mouse_left_ups()), (1, 0))

    def test_08_brief_read_gap_does_not_release(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            h.hold(30)
            for _ in range(DISCONNECT_GRACE_FRAMES - 3):
                h.step(lt=.9, connected=False)
            h.hold(30)
            self.assertEqual((h.user32.mouse_left_downs(), h.user32.mouse_left_ups()), (1, 0))

    def test_09_jitter_around_release_threshold(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            h.hold(30)
            for i in range(60):
                h.step(lt=.19 if i % 2 else .23)
            self.assertEqual(h.user32.mouse_left_ups(), 0)

    def test_10_half_to_full_press(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            h.hold(30, lt=.5)
            h.hold(60, lt=1.0)
            self.assertEqual((h.user32.mouse_left_downs(), h.user32.mouse_left_ups()), (1, 0))

    def test_11_full_to_half_hold(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            h.hold(30, lt=1.0)
            h.hold(60, lt=.5)
            self.assertEqual((h.user32.mouse_left_downs(), h.user32.mouse_left_ups()), (1, 0))

    def test_12_both_triggers_together(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            h.hold(240)
            h.daemon.store.update({"use_tool": "l2|r2"})
            h.hold(120, rt=.94)
            self.assertTrue(h.daemon.engine._r2_down)
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertEqual(h.user32.mouse_left_ups(), 0)

    def test_13_trigger_with_stick(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            for i in range(600):
                h.step(lt=.9, lx=.8 if i % 3 else -.3)
            self.assertEqual((h.user32.mouse_left_downs(), h.user32.mouse_left_ups()), (1, 0))

    def test_14_trigger_with_vibration_concurrently(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            reader = _FakeReader()
            h.daemon.manager.feedback_reader = lambda _: reader
            svc = h.daemon.feedback = FeedbackService(Presets(Path(tmp) / "feedback"))
            svc.store.update({"mode":"controller"})
            for i in range(600):
                h.step(lt=.9, pressed=frozenset({Button.SOUTH}) if i % 120 == 0 else frozenset())
                svc._tick(time.perf_counter())
                reader.write_output(svc.writer.desired[1])
            self.assertTrue(any(v.left or v.right for v in reader.outputs))
            self.assertEqual((h.user32.mouse_left_downs(), h.user32.mouse_left_ups()), (1, 0))

    def test_15_switch_0x3f_change_only_report_never_expires(self):
        from gamepad.model import Kind as ModelKind
        with mock.patch("gamepad.hid_native.time.monotonic", return_value=1000.0):
            reader = NativeHidReader("bt-chitu", 0x057E, 0x2009, "Chitu Switch",
                                     input_len=64, output_len=48,
                                     kernel32=SimpleNamespace(CreateEventW=lambda *a: 1,
                                                              CloseHandle=lambda *a: 1))
            reader.connected = True
            reader.frames_received = 100
            reader._opened_at = 1.0
            reader._thread = __import__("threading").current_thread()
            reader._handle = 1
            reader._read_heartbeat = 999.8
            reader._last_valid_at = 2.0
            reader._reading.connected = True
            reader._reading.left_trigger = .9
            reader._reading.data_ok = True
            reader._reading.last_report_id = "0x3F"
            out = reader.read()
            self.assertTrue(out.connected)
            self.assertTrue(out.data_ok)
            self.assertAlmostEqual(out.left_trigger, .9)

    def test_16_real_release_is_prompt(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            h.hold(60)
            h.hold(CHITU_TRIGGER_RELEASE_FRAMES + 2, lt=0.0)
            self.assertEqual((h.user32.mouse_left_downs(), h.user32.mouse_left_ups()), (1, 1))

    def test_17_true_disconnect_releases(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            h.hold(60)
            h.hold(DISCONNECT_GRACE_FRAMES + 2, lt=.9, connected=False)
            self.assertEqual(h.user32.mouse_left_ups(), 1)

    def test_18_focus_loss_releases_immediately(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            h.hold(60)
            h.user32.foreground_ok = False
            h.hold(3)
            self.assertEqual(h.user32.mouse_left_ups(), 1)

    def test_19_pause_releases_immediately(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            h.hold(60)
            h.daemon.set_enabled(False)
            self.assertEqual(h.user32.mouse_left_ups(), 1)

    def test_20_repeated_fishing_cycles_have_clean_edges(self):
        with tempfile.TemporaryDirectory() as tmp, _ChituHarness(Path(tmp)) as h:
            for cycle in range(20):
                h.hold(30, lt=.9)
                h.hold(8, lt=.0)
            self.assertEqual(h.user32.mouse_left_downs(), 20)
            self.assertEqual(h.user32.mouse_left_ups(), 20)
            self.assertEqual(h.user32.mouse_left_ups() - h.user32.mouse_left_downs(), 0)


if __name__ == "__main__":
    unittest.main()
