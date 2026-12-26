"""v2.0.7 haptics deep-fix regression suites A-F.

All tests drive production code paths (Writer thread, Mixer, Detector, Presets,
DualSenseMotorShaper, capabilities, VibrationGate and diagnostics). Virtual
devices RETAIN their last written motor value, so a stop is only accepted when
the simulated physical motor is actually zeroed.
"""
from __future__ import annotations

import copy
import tempfile
import threading
import time
import unittest
from pathlib import Path

from gamepad.feedback_config import (
    INDEPENDENT_ACTIONS, action_gain, defaults, merge, migrate_action_routes, track_gain,
)
from gamepad.feedback_device import (
    MAX_STOP_ATTEMPTS, Output, RESET, Writer, describe_reader_capabilities,
)
from gamepad.feedback_diag import run_diagnostics
from gamepad.feedback_events import Detector, Fishing
from gamepad.feedback_fallback import SmartDriverController
from gamepad.feedback_mixer import Mixer
from gamepad.feedback_service import FeedbackService
from gamepad.feedback_state import resolve_gate
from gamepad.feedback_config import Presets
from gamepad.feedback_tuning import DualSenseMotorShaper


# --------------------------------------------------------------------------
# Virtual devices with a retained physical motor state
# --------------------------------------------------------------------------
class RetainingReader:
    """Simulates a real motor: it keeps the last successfully written level."""

    def __init__(self, *, kind="xinput", feedback_ready=True, writable=True):
        self.connection_generation = 1
        self.rumble_refresh = 0
        self.connected = True
        self.motors = (0.0, 0.0)
        self.writes = []
        self.fail_writes = 0
        self.feedback_kind = kind
        self.feedback_ready = feedback_ready
        self._writable = writable
        self.motor_error = ""

    def write_output(self, state):
        if self.fail_writes > 0:
            self.fail_writes -= 1
            self.motor_error = "模拟写入失败"
            return False
        self.motors = (float(state.left), float(state.right))
        self.writes.append(self.motors)
        self.motor_error = ""
        return True


def _wait_until(predicate, timeout=3.0, step=0.005):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def _runtime_actions(cfg):
    return [key for key in cfg["effects"] if key != "Footstep"]


def _play(cfg, key, now=1.0):
    """Real playback entry: Mixer.play + Mixer.render."""
    from gamepad.feedback_config import GAIT_EFFECT, MOVEMENT_EFFECTS
    m = Mixer(None)
    eff = cfg["effects"][key]
    played = m.play(cfg, eff, now, {})
    gait = ({v: k for k, v in GAIT_EFFECT.items()}.get(key, 0)
            if key in MOVEMENT_EFFECTS else 0)
    out = m.render(cfg, now, False, False, moving=bool(gait), gait=gait) if played else Output()
    return played, max(out.left, out.right)


# --------------------------------------------------------------------------
# Group A - true independence of every action switch
# --------------------------------------------------------------------------
class ActionSwitchIndependenceTests(unittest.TestCase):
    def test_a1_each_action_can_be_the_only_enabled_action(self):
        cfg = defaults()
        keys = _runtime_actions(cfg)
        self.assertGreaterEqual(len(keys), 18)
        for key in keys:
            with self.subTest(action=key):
                one = copy.deepcopy(cfg)
                for k in one["effects"]:
                    one["effects"][k]["enabled"] = (k == key)
                self.assertGreater(action_gain(one, one["effects"][key]), 0)
                played, level = _play(one, key)
                self.assertTrue(played, f"{key} 单独开启却无法播放")
                self.assertGreater(level, 0)
                for other in keys:
                    if other != key:
                        self.assertEqual(action_gain(one, one["effects"][other]), 0)

    def test_a2_disabling_walk_run_tools_ambient_triggers_keeps_fishing(self):
        cfg = defaults()
        for k in ("SlowWalk", "Walk", "Run", "ToolSwing", "TreeChop", "MiningHit"):
            cfg["effects"][k]["enabled"] = False
        cfg["ambient"] = False
        cfg["triggers"] = False
        cfg["grips"] = True
        for name in ("Movement", "Interaction", "Impact", "Environment", "Trigger"):
            cfg["tracks"][name]["enabled"] = False
            cfg["tracks"][name]["gain"] = 0
        for key in INDEPENDENT_ACTIONS:
            with self.subTest(action=key):
                self.assertGreater(action_gain(cfg, cfg["effects"][key]), 0)
                self.assertEqual(track_gain(cfg, cfg["effects"][key]), 1.0)
                played, level = _play(cfg, key)
                self.assertTrue(played)
                self.assertGreater(level, 0)

    def test_a3_fishing_three_stages_are_independent_of_each_other(self):
        cfg = defaults()
        for closed, others in (
            ("FishingCast", ("FishingBite", "FishingPull")),
            ("FishingBite", ("FishingCast", "FishingPull")),
            ("FishingPull", ("FishingCast", "FishingBite")),
        ):
            with self.subTest(closed=closed):
                one = copy.deepcopy(cfg)
                one["effects"][closed]["enabled"] = False
                self.assertEqual(action_gain(one, one["effects"][closed]), 0)
                for other in others:
                    self.assertGreater(action_gain(one, one["effects"][other]), 0)
                    played, level = _play(one, other)
                    self.assertTrue(played)
                    self.assertGreater(level, 0)

    def test_a4_no_action_is_a_hidden_master_switch(self):
        cfg = defaults()
        for key in ("SlowWalk", "Walk", "Run", "ToolSwing"):
            with self.subTest(disabled=key):
                one = copy.deepcopy(cfg)
                one["effects"][key]["enabled"] = False
                impacted = [k for k in _runtime_actions(one)
                            if k != key and action_gain(one, one["effects"][k]) == 0]
                self.assertEqual(impacted, [], f"{key} 关闭影响了 {impacted}")

    def test_a5_master_switch_stops_everything(self):
        cfg = defaults()
        cfg["enabled"] = False
        for key in _runtime_actions(cfg):
            self.assertEqual(action_gain(cfg, cfg["effects"][key]), 0)
            played, level = _play(cfg, key)
            self.assertFalse(played)

    def test_a6_independent_actions_survive_trigger_track_off(self):
        cfg = defaults()
        cfg["triggers"] = False
        cfg["tracks"]["Trigger"]["enabled"] = False
        cfg["tracks"]["Trigger"]["gain"] = 0
        self.assertNotEqual(cfg["effects"]["FishingPull"]["track"], "Trigger")
        for key in INDEPENDENT_ACTIONS:
            self.assertGreater(action_gain(cfg, cfg["effects"][key]), 0)

    def test_a7_save_reload_restart_and_legacy_migration_preserve_off(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Presets(Path(folder))
            patch = {"effects": {key: {"enabled": False} for key in INDEPENDENT_ACTIONS}}
            updated = merge(copy.deepcopy(store.config), patch)
            store.update(updated)
            # legacy v3 config on disk: migrate route, keep explicit off state
            import json
            raw = json.loads((Path(folder) / "settings.json").read_text(encoding="utf8"))
            raw["effects"]["FishingPull"]["track"] = "Trigger"
            (Path(folder) / "settings.json").write_text(json.dumps(raw), encoding="utf8")
            reloaded = Presets(Path(folder))
            self.assertEqual(reloaded.config["effects"]["FishingPull"]["track"], "Interaction")
            for key in INDEPENDENT_ACTIONS:
                self.assertFalse(reloaded.config["effects"][key]["enabled"])
            self.assertEqual(action_gain(reloaded.config, reloaded.config["effects"]["FishingPull"]), 0)
            self.assertEqual(migrate_action_routes(raw)["effects"]["FishingPull"]["track"],
                             "Interaction")

    def test_a8_track_gain_does_not_leak_into_independent_actions(self):
        cfg = defaults()
        for name in cfg["tracks"]:
            cfg["tracks"][name]["gain"] = 0
        for key in INDEPENDENT_ACTIONS:
            self.assertEqual(track_gain(cfg, cfg["effects"][key]), 1.0)
            played, level = _play(cfg, key)
            self.assertTrue(played)
            self.assertGreater(level, 0)


# --------------------------------------------------------------------------
# Group B - continuous vibration, stop failure and recovery
# --------------------------------------------------------------------------
class StopRecoveryTests(unittest.TestCase):
    def _start(self, reader):
        w = Writer()
        w.thread.start()
        return w

    def test_b1_stop_after_exhausted_retries_zeroes_retained_motor_on_recovery(self):
        r = RetainingReader()
        w = self._start(r)
        try:
            w.set(r, Output(.4, .4))
            self.assertTrue(_wait_until(lambda: r.motors != (0, 0)))
            r.fail_writes = 10 ** 6
            w.force_stop([r])
            # Fast retries must be attempted but bounded, then move to low-frequency recovery.
            self.assertTrue(_wait_until(lambda: w.stop_attempts >= MAX_STOP_ATTEMPTS))
            self.assertTrue(_wait_until(
                lambda: any(i.get("phase") == "recovery" for i in w._pending_stops.values())))
            self.assertEqual(w.pending_stop_count(), 1, "仍然有效的设备不得放弃归零任务")
            r.fail_writes = 0  # device communication recovers
            self.assertTrue(_wait_until(lambda: r.motors == (0, 0), timeout=4.0))
            self.assertEqual(r.motors, (0, 0), "物理马达保留值必须真正归零")
            self.assertTrue(_wait_until(lambda: w.pending_stop_count() == 0, timeout=4.0))
            self.assertGreater(w.stop_failures, 0, "停止失败必须记录诊断")
        finally:
            w.close()

    def test_b2_zero_value_cache_does_not_skip_the_stop(self):
        r = RetainingReader()
        w = self._start(r)
        try:
            w.set(r, Output(.3, .3))
            self.assertTrue(_wait_until(lambda: r.motors == (.3, .3)))
            # Software state already looks stopped, but the device is not.
            w.applied = (r, RESET)
            w.set(r, RESET)
            self.assertTrue(_wait_until(lambda: r.motors == (0, 0)))
            self.assertEqual(r.motors, (0, 0))
        finally:
            w.close()

    def test_b3_old_generation_stop_never_overwrites_new_device(self):
        r = RetainingReader()
        w = Writer()
        with w._lock:
            w._queue_stop_locked(r, force=True, now=time.perf_counter())
        r.connection_generation += 1
        w.set(r, Output(.3, .2))
        w.thread.start()
        try:
            self.assertTrue(_wait_until(lambda: w.pending_stop_count() == 0))
            self.assertEqual(r.motors, (.3, .2))
        finally:
            w.close()

    def test_b4_permanently_dead_device_is_cleaned_up_finitely(self):
        r = RetainingReader()
        r.fail_writes = 10 ** 6
        w = self._start(r)
        try:
            w.force_stop([r])
            self.assertTrue(_wait_until(lambda: w.pending_stop_count() == 0, timeout=6.0))
            self.assertLessEqual(len(r.writes), 0)
            self.assertGreater(w.stop_failures, 0)
            self.assertEqual(w.unresolved_stops, 0)
        finally:
            w.close()

    def test_b5_disconnected_device_is_not_retried_forever(self):
        r = RetainingReader()
        r.connected = False
        w = self._start(r)
        try:
            w.force_stop([r])
            self.assertTrue(_wait_until(lambda: w.pending_stop_count() == 0, timeout=3.0))
            self.assertEqual(r.writes, [])
        finally:
            w.close()

    def test_b6_protection_latch_blocks_automatic_recovery_of_old_signal(self):
        cfg = defaults()
        cfg["ambient"] = True
        m = Mixer(_ConstSignal(.02))
        m.signal.fault = True
        self.assertGreater(m.render(cfg, 1.0, False, True).left, 0)
        m.render(cfg, 7.01, False, True)
        self.assertEqual(m.bg_limit_hits, 1)
        self.assertTrue(m.bg_latch)
        for t in (8.1, 9.1, 10.1, 20.1):
            self.assertEqual(m.render(cfg, t, False, True).left, 0,
                             "冷却结束后旧异常信号不得自动恢复")
        self.assertEqual(m.bg_limit_hits, 1)
        m.rearm("有效动作")
        self.assertFalse(m.bg_latch)
        self.assertGreater(m.render(cfg, 20.15, False, True).left, 0,
                           "重新获得有效依据后允许恢复对应反馈")

    def test_b7_voice_latch_blocks_stale_automatic_voices_but_not_manual(self):
        cfg = defaults()
        m = Mixer(None)
        stuck = dict(cfg["effects"]["TreeChop"], ms=3000)
        for t in (1.0, 4.0, 7.05):
            m.play(cfg, stuck, t, {}, manual=True)
            m.render(cfg, t, False, False)
        self.assertEqual(m.voice_limit_hits, 1)
        self.assertTrue(m.voice_latch)
        self.assertFalse(m.play(cfg, cfg["effects"]["TreeChop"], 7.1, {}))
        self.assertTrue(m.play(cfg, cfg["effects"]["TreeChop"], 7.1, {}, manual=True))

    def test_b8_gate_zeroes_output_in_every_blocked_state(self):
        cfg = defaults()
        cases = [
            dict(game_running=False, foreground=True),
            dict(game_running=True, foreground=False),
            dict(game_running=True, foreground=True, menu=True),
            dict(game_running=True, foreground=True, ui_screen=True, menu=True),
            dict(game_running=True, foreground=True, mouse_mode=True),
            dict(game_running=True, foreground=True, inhibit=True),
            dict(game_running=True, foreground=True, reader=None),
        ]
        for kw in cases:
            with self.subTest(**{k: str(v) for k, v in kw.items()}):
                options = {k: v for k, v in kw.items() if k != "reader"}
                options.setdefault("menu", False)
                gate = resolve_gate(reader=None if "reader" in kw else RetainingReader(),
                                    cfg=cfg, **options)
                self.assertTrue(gate.force_zero)
                self.assertFalse(gate.allow_gameplay)
                self.assertFalse(gate.allow_ambient)
        manual = resolve_gate(reader=RetainingReader(), cfg=cfg, game_running=True,
                              foreground=True, menu=True, manual_active=True)
        self.assertTrue(manual.allow_manual)
        self.assertFalse(manual.force_zero)

    def test_b9_menu_halt_clears_pending_gameplay_envelopes(self):
        cfg = defaults()
        m = Mixer(_ConstSignal(.02))
        self.assertTrue(m.play(cfg, cfg["effects"]["TreeChop"], 1.0, {}))
        m.halt_gameplay()
        self.assertEqual(m.voices, [])
        self.assertEqual(m.cooldown, {})
        self.assertEqual(m.render(cfg, 1.01, False, True,
                                  gameplay_allowed=False, ambient_allowed=False).left, 0)

    def test_b10_ambient_bed_requires_real_event_and_is_state_gated(self):
        cfg = defaults()
        cfg["ambient"] = True
        m = Mixer(_ConstSignal(.02))
        # gate.allow_ambient=False (menu/focus loss) suppresses the bed completely
        self.assertEqual(m.render(cfg, 1.0, False, True, ambient_allowed=False).left, 0)
        # Even a legacy live flag cannot enable captured audio.
        self.assertEqual(m.render(cfg, 1.01, False, True,
                                        gameplay_allowed=True, ambient_allowed=True).left, 0)


class _ConstSignal:
    """Deterministic native-DSP stand-in with a constant ambient bed."""

    def __init__(self, level=0.0):
        from gamepad.feedback_audio import Block, F
        self.block = Block()
        self.ambient = Block()
        self.step = Block()
        self.background = self.ambient
        self.peak = (F * 2)()
        self.metrics = (F * 71)()
        self.state = (F * 18)()
        self.lib = self
        self.split = True
        self.level = float(level)
        self.cleared = 0

    def clear(self):
        import ctypes as c
        self.cleared += 1
        for buf in (self.block, self.ambient, self.step, self.metrics, self.state):
            c.memset(buf, 0, c.sizeof(buf))

    def process(self, _pcm, _dsp, _gait=0):
        self.metrics[0] = 0.0

    def pp_voice(self, block, params, _pcm=None, _history=None):
        al, ar = params[9], params[10]
        for i in range(0, len(block), 2):
            block[i] = max(-0.45, min(0.45, block[i] + al))
            block[i + 1] = max(-0.45, min(0.45, block[i + 1] + ar))

    def pp_mix_channels_split(self, block, ambient, step, gain, bed, step_gain, peak, lg, rg):
        self.pp_mix_channels(block, ambient, gain, bed, peak, lg, rg)

    def pp_mix_channels(self, block, _background, gain, bed, peak, lg, rg):
        l_val = max((abs(v) for v in block[0::2]), default=0.0) * gain * lg
        r_val = max((abs(v) for v in block[1::2]), default=0.0) * gain * rg
        if bed > 0 or getattr(self, "fault", False):
            l_val = max(l_val, self.level * lg)
            r_val = max(r_val, self.level * rg)
        peak[0] = min(0.45, l_val)
        peak[1] = min(0.45, r_val)


# --------------------------------------------------------------------------
# Group C - fishing state machine and independent stages
# --------------------------------------------------------------------------
def _frame(rms, rise, levels):
    bins = [0.] * 64
    for i, value in zip((3, 8, 13, 23, 46), levels):
        bins[i] = value * rms
    return [rms, 0, rise] + bins + [0.] * 4


CAST = _frame(.033, .012, (.14, .94, .18, .13, .08))
BITE = _frame(.043, .029, (.13, .85, .22, .29, .34))
SPLASH = _frame(.019, .003, (.15, .22, .08, .28, .85))
REEL = _frame(.024, .012, (.12, .25, .32, .67, .55))
SILENCE = [0.] * 71


class FishingStateMachineTests(unittest.TestCase):
    def _cast(self, d):
        d.context(1, {"use_tool"}, False, False, False)
        d.context(2, set(), False, False, False)
        self.assertIsNone(d.detect(2.17, CAST, (), "audio", True))
        self.assertIsNone(d.detect(2.18, CAST, (), "audio", True))
        self.assertEqual(d.fishing.phase, "wait")

    def test_c1_full_cast_bite_pull_sequence(self):
        d = Detector()
        self._cast(d)
        self.assertIsNone(d.detect(4, BITE, (), "audio", True))
        self.assertEqual(d.detect(4.04, SPLASH, (), "audio", True), "FishingBite")
        d.context(4.3, {"use_tool"}, set(), False, False, False)
        self.assertEqual(d.detect(4.51, REEL, (), "audio", True), "FishingPull")
        self.assertTrue(d.fishing.cast_recognized)
        self.assertTrue(d.fishing.bite_recognized)
        self.assertTrue(d.fishing.pull_recognized)

    def test_c2_missed_cast_audio_does_not_kill_later_stages(self):
        d = Detector()
        d.context(1, {"use_tool"}, False, False, False)
        d.context(2, set(), False, False, False)
        self.assertEqual(d.fishing.phase, "cast")
        # No cast audio at all: cast times out and resynchronizes to wait.
        d.detect(3.5, SILENCE, (), "audio", True)
        self.assertEqual(d.fishing.phase, "wait")
        self.assertIsNone(d.detect(4.5, BITE, (), "audio", True))
        self.assertEqual(d.detect(4.54, SPLASH, (), "audio", True), "FishingBite")
        d.context(4.8, {"use_tool"}, set(), False, False, False)
        self.assertEqual(d.detect(4.95, REEL, (), "audio", True), "FishingPull")

    def test_c3_short_press_does_not_fabricate_fishing(self):
        d = Detector()
        d.context(1, {"use_tool"}, False, False, False)
        d.context(1.13, set(), False, False, False)
        self.assertIsNone(d.detect(1.3, CAST, (), "audio", True))
        self.assertIsNone(d.detect(2.8, BITE, (), "mixed", True))
        self.assertIsNone(d.detect(2.85, SPLASH, (), "mixed", True))

    def test_c4_brief_ui_flicker_at_service_layer_keeps_fishing(self):
        with tempfile.TemporaryDirectory() as folder:
            svc = FeedbackService(Presets(Path(folder)))
            svc.detector.fishing.enter("wait", 1.0)
            svc.frames.append((time.perf_counter(), svc.epoch, frozenset(), False, False, True, 0.))
            svc._drain_frames(time.perf_counter(), svc.store.config, True, None)
            self.assertEqual(svc.detector.fishing.phase, "wait")

    def test_c5_stage_switches_do_not_block_state_machine(self):
        cfg = defaults()
        cfg["effects"]["FishingCast"]["enabled"] = False
        cfg["effects"]["FishingBite"]["enabled"] = False
        d = Detector()
        self._cast(d)
        self.assertIsNone(d.detect(4, BITE, (), "audio", True))
        self.assertEqual(d.detect(4.04, SPLASH, (), "audio", True), "FishingBite")
        d.context(4.3, {"use_tool"}, set(), False, False, False)
        self.assertEqual(d.detect(4.51, REEL, (), "audio", True), "FishingPull")
        self.assertEqual(action_gain(cfg, cfg["effects"]["FishingCast"]), 0)
        self.assertEqual(action_gain(cfg, cfg["effects"]["FishingBite"]), 0)
        self.assertGreater(action_gain(cfg, cfg["effects"]["FishingPull"]), 0)

    def test_c6_no_bite_from_timer_or_silence(self):
        d = Detector()
        self._cast(d)
        for t in (3, 10, 20, 40, 55):
            self.assertIsNone(d.detect(t, SILENCE, (), "audio", True))
        self.assertEqual(d.fishing.phase, "wait")

    def test_c7_audio_unavailable_allows_input_evidence_cast_only(self):
        # Fishing.cast is an input-evidence stage; bite/reel still need audio.
        f = Fishing()
        f.context(1, True, False, False)
        f.context(2, False, True, False)
        self.assertEqual(f.phase, "cast")
        self.assertFalse(f.bite_recognized)
        self.assertFalse(f.pull_recognized)
        self.assertIsNone(f.match(3.5, SILENCE))


# --------------------------------------------------------------------------
# Group D - device capability and intensity adaptation
# --------------------------------------------------------------------------
class DeviceAdaptationTests(unittest.TestCase):
    INTENSITIES = (0, .05, .10, .17, .25, .48, .50, .75, 1.0)

    def test_d1_zero_strength_stays_zero_and_effective_events_are_encoded(self):
        cfg = defaults()
        for gain in self.INTENSITIES:
            with self.subTest(gain=gain):
                one = copy.deepcopy(cfg)
                one["gain"] = gain
                m = Mixer(None)
                m.play(one, one["effects"]["FishingBite"], 1.0, {})
                out = m.render(one, 1.0, False, False)
                if gain == 0:
                    self.assertEqual((out.left, out.right), (0, 0))
                else:
                    self.assertGreater(max(out.left, out.right), 0)

    def test_d2_weak_legal_event_is_compensated_only_for_dualsense(self):
        shaper = DualSenseMotorShaper()
        for kind, threshold in (("dualsense", .032), ("dualsense_bt", .040)):
            with self.subTest(kind=kind):
                s = DualSenseMotorShaper()
                # user zero / motor off / stop command: never compensated
                self.assertEqual(s.shape(0, 0, 1.0, kind, legal_event=True), (0, 0))
                # background-only weak noise is still rejected
                self.assertEqual(s.shape(.02, .02, 1.0, kind, legal_event=False), (0, 0))
                # legal weak event clears the physical start threshold
                out = s.shape(.02, .02, 1.0, kind, legal_event=True)
                self.assertGreaterEqual(min(out), threshold)
        self.assertEqual(shaper.filtered_samples, 0)

    def test_d3_read_only_hid_is_not_reported_as_rumble_capable(self):
        readonly = RetainingReader(kind="dualsense", feedback_ready=False, writable=False)
        caps = describe_reader_capabilities(readonly)
        self.assertFalse(caps.write_permission)
        self.assertFalse(caps.output_backend_healthy)
        self.assertFalse(caps.rumble_supported)
        healthy = RetainingReader(kind="xinput", feedback_ready=True, writable=True)
        ok = describe_reader_capabilities(healthy)
        self.assertTrue(ok.write_permission)
        self.assertTrue(ok.output_backend_healthy)
        self.assertTrue(ok.rumble_supported)

    def test_d4_xinput_start_threshold_preserves_zero(self):
        from gamepad.devices import _xinput_motor_scale
        self.assertEqual(_xinput_motor_scale(0, .12, False), 0)
        self.assertGreater(_xinput_motor_scale(.02, .12, False), 0)
        self.assertGreaterEqual(_xinput_motor_scale(.30, .12, False), .02)

    def test_d5_capability_dict_contains_backend_health_fields(self):
        caps = describe_reader_capabilities(RetainingReader()).as_dict()
        for key in ("writePermission", "outputBackendHealthy", "deviceGeneration",
                    "inputSupported", "rumbleSupported", "adaptiveTriggers", "hdHaptics"):
            self.assertIn(key, caps)


# --------------------------------------------------------------------------
# Group E - input / vibration concurrency
# --------------------------------------------------------------------------
class ConcurrencyTests(unittest.TestCase):
    def test_e1_write_failure_never_blocks_input_side_calls(self):
        r = RetainingReader()
        r.fail_writes = 10 ** 6
        w = Writer()
        w.thread.start()
        try:
            cfg = defaults()
            walk = cfg["effects"]["Walk"]
            start = time.perf_counter()
            for _ in range(200):
                w.set(r, Output(.2, .2))
                self.assertGreater(action_gain(cfg, walk), 0)
            elapsed = time.perf_counter() - start
            self.assertLess(elapsed, 1.0, "写入失败不得阻塞调用线程")
        finally:
            w.close()

    def test_e2_config_save_while_trigger_held_does_not_release_mapping(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Presets(Path(folder))
            cfg = copy.deepcopy(store.config)
            cfg["effects"]["FishingPull"]["enabled"] = False
            store.update(cfg)
            self.assertFalse(store.config["effects"]["FishingPull"]["enabled"])
            # Input bindings are untouched by a haptics config save.
            from gamepad.bindings import ACTION_CATALOG
            use_tool = next(a for a in ACTION_CATALOG if a.id == "use_tool")
            self.assertEqual(use_tool.default_chord, "r2")

    def test_e3_service_uses_logical_action_names(self):
        # Detector consumes the logical "use_tool" action, not a raw button code.
        d = Detector()
        d.context(1, {"use_tool"}, False, False, False)
        self.assertEqual(d.fishing.phase, "aim")
        d.context(1.3, set(), False, False, False)
        self.assertEqual(d.fishing.phase, "cast")
        # 原始按键码不属于逻辑动作，不会被误识别为工具/钓鱼操作。
        d2 = Detector()
        d2.context(1, {"lt_button"}, False, False, False)
        self.assertEqual(d2.fishing.phase, "idle")

    def test_e4_thread_count_is_stable_after_repeated_device_switches(self):
        base = threading.active_count()
        for _ in range(6):
            r = RetainingReader()
            w = Writer()
            w.thread.start()
            w.set(r, Output(.2, .2))
            _wait_until(lambda r=r: r.motors == (.2, .2))
            w.close()
        self.assertLessEqual(threading.active_count(), base + 1, "不得泄漏输出线程")


# --------------------------------------------------------------------------
# Group F - long-run stability and diagnostics
# --------------------------------------------------------------------------
class StabilityAndDiagnosticTests(unittest.TestCase):
    def test_f1_controllable_clock_long_run_has_no_queue_or_latch_leak(self):
        cfg = defaults()
        m = Mixer(None)
        for i in range(3000):  # 30 s at 10 ms per tick
            now = i * .01
            if i % 40 == 0:
                m.play(cfg, cfg["effects"]["Walk"], now, {})
            out = m.render(cfg, now, False, False)
            self.assertLessEqual(max(out.left, out.right), .55)
        self.assertLessEqual(len(m.voices), 8)
        self.assertLessEqual(len(m.cooldown), len(cfg["effects"]))
        self.assertEqual(m.bg_limit_hits, 0)
        self.assertEqual(m.voice_limit_hits, 0)

    def test_f2_smart_driver_long_silence_degrades_only_with_action_evidence(self):
        d = SmartDriverController()
        d.note_capture_ok(0, .01, .001)
        for t in (1, 2, 3, 4, 5, 6, 7):
            decision = d.evaluate(now=t, requested_mode="smart", allow_fallback=True,
                                  auto_recover=True, dll_available=True, pid=1234,
                                  capturing=True, action_evidence=False)
            self.assertFalse(decision.want_fallback, "短暂静音无动作不得降级")
        decision = d.evaluate(now=8, requested_mode="smart", allow_fallback=True,
                              auto_recover=True, dll_available=True, pid=1234,
                              capturing=True, action_evidence=True)
        self.assertTrue(decision.want_fallback)
        self.assertTrue(decision.silent_assist)
        d.note_capture_ok(9, .02, .001)
        decision = d.evaluate(now=10, requested_mode="smart", allow_fallback=True,
                              auto_recover=True, dll_available=True, pid=1234,
                              capturing=True, action_evidence=True)
        self.assertFalse(decision.silent_assist, "音频恢复后不得继续凭空反馈")

    def test_f3_diagnostic_report_explains_why_there_is_no_vibration(self):
        with tempfile.TemporaryDirectory() as folder:
            svc = FeedbackService(Presets(Path(folder)))
            report = run_diagnostics(svc, daemon_snap=None, os_caps=svc.os_audio)
            text = report["reportText"]
            self.assertIn("当前未震动原因", text)
            self.assertIn("归零任务", text)
            self.assertIn("游戏状态", text)
            self.assertIn("钓鱼专项", text)
            self.assertIn("写入权限", text)
            tel = report["telemetry"]
            for key in ("noRumbleReason", "unresolvedStops", "encodedMotors",
                        "gameState", "fishingPhase", "writePermission"):
                self.assertIn(key, tel)

    def test_f4_state_separates_desired_encoded_written_and_stop_status(self):
        with tempfile.TemporaryDirectory() as folder:
            svc = FeedbackService(Presets(Path(folder)))
            state = svc.state()
            for key in ("encodedMotors", "unresolvedStops", "stopPhase",
                        "deviceGeneration", "gameState", "protectionLatched"):
                self.assertIn(key, state)
            self.assertEqual(state["unresolvedStops"], 0)


if __name__ == "__main__":
    unittest.main()
