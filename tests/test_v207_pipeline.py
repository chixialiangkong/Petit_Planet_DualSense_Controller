"""Production capture/recognition/mix and Win32 input paths with isolated endpoints."""
import ctypes
import itertools
import json
import math
from pathlib import Path
import random
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gamepad.devices import Device, XInputBackend
from gamepad.feedback_audio import DLL, PCM
from gamepad.feedback_config import Presets, MOVEMENT_EFFECTS
from gamepad.feedback_mixer import Mixer, Signal
from gamepad.feedback_service import FeedbackService
from gamepad.hid_native import NativeHidReader
from gamepad.mobapad_chitu import CHITU_PID
from gamepad.model import Button, Kind
from test_v202_vibration_reliability import _FakeReader
from test_xbox_chat_regression import _Harness, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP


def tone(*bins, levels=None, volume=.08):
    weights = levels or [1.] * len(bins)
    return PCM(*(int(32767 * volume * sum(
        weight * math.sin(math.tau * (i // 2) * k / 512)
        for k, weight in zip(bins, weights))) for i in range(960)))


SILENCE = PCM()
BASS = PCM(*(int(1800 * math.sin(math.tau * 100 * (i // 2) / 48000)) for i in range(960)))
NOISE = random.Random(1)
HIT = PCM(*(NOISE.randint(-6500, 6500) for _ in range(960)))
CAST = tone(8)
BITE = tone(3, 8, 14, 23, 43, levels=(.15, .85, .21, .28, .32))
REEL = tone(3, 8, 14, 23, 43, levels=(.12, .25, .33, .67, .55))
FISH = ("FishingCast", "FishingBite", "FishingPull")
SOUNDS = {53: CAST, 54: CAST, 154: BITE, 158: tone(45), 197: REEL}
MASKS = tuple(itertools.product((False, True), repeat=3))


class Feed:
    stats = [0] * 5
    pcm = SILENCE

    def read(self):
        return self.pcm

    def capture(self, pid):
        pass

    def stop_capture(self):
        pass

    stop_render = stop_capture
    close = stop_capture


class Pipeline:
    def __init__(self, root, mode="audio", enabled=None, kind="xinput", name="Xbox 360 Controller"):
        store = Presets(root)
        cfg = dict(mode=mode, enabled=True, ambient=False)
        if enabled is not None:
            cfg["effects"] = {key: dict(enabled=key in enabled) for key in store.config["effects"]}
        FeedbackService(store).command("save", {"config": cfg})
        self.svc = FeedbackService(Presets(root), os_caps={"processLoopbackSupported": True})
        self.reader = _FakeReader(kind, name)
        self.svc.audio = Feed()
        self.svc.dll_loaded = True
        self.svc.mixer = Mixer(Signal(ctypes.CDLL(str(DLL.resolve()))))
        self.now = 100.

    def frame(self, pcm=SILENCE, actions=(), mag=0., menu=False, fg=True):
        self.now += .01
        svc = self.svc
        svc.audio.pcm = pcm
        svc.latest = (self.now, self.reader, 123, fg)
        svc.frames.append((self.now, svc.epoch, frozenset(actions), mag > 0, False, menu, mag))
        svc._tick(self.now)
        out = svc.writer.desired[1]
        return max(out.direct_motors or (out.left, out.right))

    def fish(self):
        peaks = [0., 0., 0.]
        for i in range(255):
            pressed = 5 <= i < 40 or 185 <= i < 239
            peak = self.frame(SOUNDS.get(i, SILENCE), ("use_tool",) if pressed else ())
            stage = 0 if i < 154 else 1 if i < 197 else 2
            peaks[stage] = max(peaks[stage], peak)
            if i in (54, 158, 197):
                assert self.svc.detector.fishing.phase == {54:"wait", 158:"hooked", 197:"pull"}[i]
        return peaks


@unittest.skipUnless(DLL.exists(), "build PetitAudio first")
class NativePipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.root = Path(tmp.name)
        self.addCleanup(tmp.cleanup)

    def test_movement_matrix_after_save_restart_and_reader_switch(self):
        for mode, mask in itertools.product(("audio", "controller", "smart", "mixed"), MASKS):
            enabled = set(itertools.compress(MOVEMENT_EFFECTS, mask))
            p = Pipeline(self.root, mode, enabled)
            self.assertTrue(p.svc.mixer.signal.split)
            self.assertFalse(p.svc.store.config["effects"]["Footstep"]["enabled"])
            for kind in ("xinput", "switch_pro"):
                p.reader = _FakeReader(kind)
                for gait, mag in enumerate((.34, .82, 1.), 1):
                    peaks = [p.frame(HIT if i == 25 else BASS,
                                     ("sprint",) if gait == 3 and i == 1 else (), mag)
                             for i in range(40)]
                    self.assertEqual(p.svc.detector.gait, gait)
                    self.assertEqual(max(peaks) > 0, mask[gait-1], (mode, mask, kind, gait))
                    self.assertEqual(p.frame(HIT), 0)

    def test_fishing_matrix_real_fft_and_output(self):
        for kind, name in (("xinput", "Xbox 360 Controller"), ("dualsense", "DualSense"),
                           ("switch_pro", "Pro Controller"), ("xinput", "北通鲲鹏50"),
                           ("xinput", "MOBAPAD Pro-HD")):
            for mask in MASKS:
                enabled = set(itertools.compress(FISH, mask))
                p = Pipeline(self.root, "audio", enabled, kind, name)
                peaks = p.fish()
                self.assertEqual(tuple(v > 0 for v in peaks), mask, (name, mask, peaks))
                if name == "北通鲲鹏50":
                    self.assertTrue(p.svc.status["betopActive"])
                if name == "MOBAPAD Pro-HD":
                    self.assertEqual(p.svc.status["activeDevicePreset"], CHITU_PID)

    def test_60s_music_idle_menu_walking_running_tool_wait(self):
        for case in ("idle", "menu", "walk", "run", "tool", "wait", "drift"):
            p = Pipeline(self.root)
            if case == "wait":
                for i in range(80):
                    p.frame(SOUNDS.get(i, SILENCE), ("use_tool",) if 5 <= i < 40 else ())
                self.assertEqual(p.svc.detector.fishing.phase, "wait")
            mag = {"walk": .8, "run": 1., "menu": 1., "drift": .07}.get(case, 0.)
            active = 0
            for i in range(6000):
                actions = ("use_tool",) if case == "tool" else ("sprint",) if case == "run" and i == 2 else ()
                active += p.frame(HIT if i % 40 == 25 else BASS, actions, mag, case == "menu") > 0
            self.assertGreater(p.svc.impulses, 100)
            if case in ("walk", "run"):
                self.assertTrue(100 < active < 1800, (case, active))
            else:
                self.assertEqual(active, 0, case)
            self.assertEqual(p.svc.mixer.voice_limit_hits + p.svc.mixer.bg_limit_hits, 0)
            self.assertEqual(p.frame(), 0)

    def test_tap_sprint_twice_30s(self):
        for mode in ("smart", "audio", "controller", "mixed"):
            p = Pipeline(self.root, mode, {"Run"})
            for i in range(3100):
                level = p.frame(HIT if i % 30 == 25 else BASS, ("sprint",) if i in (50,3050) else (), .95)
                running = 50 <= i < 3050
                self.assertEqual(p.svc.detector.gait, 3 if running else 2)
                if mode != "controller":
                    self.assertEqual(p.svc.mixer.signal.params[7], p.svc.detector.gait)
                if not running:
                    self.assertEqual(level, 0)
                if i == 3049:
                    self.assertEqual(p.svc.last_action, "Run")
            self.assertEqual(p.frame(), 0)
            self.assertEqual(p.svc.detector.gait, 0)

    def test_only_confirmed_action_active(self):
        wood = {24: tone(5), 43: tone(1, 5, 12, 23, 43, levels=(.33,.57,.62,.32,.21))}
        mine = {41: tone(1), 44: tone(2, volume=.015), 50: tone(45), 53: tone(1)}
        jump = {10+i: tone(k) for i, k in enumerate(range(4, 11))}
        jump[44] = tone(1)
        for key, sounds in (("TreeChop", wood), ("MiningHit", mine),
                            ("JumpTakeoff", jump), ("Landing", jump)):
            p = Pipeline(self.root, enabled={key})
            action = "vault" if sounds is jump else "use_tool"
            peaks = [p.frame(sounds.get(i, SILENCE), (action,) if i < 65 else ()) for i in range(120)]
            self.assertGreater(max(peaks), 0, (key, p.svc.detector.log))
            self.assertEqual(p.svc.last_action, key)
            self.assertEqual(peaks[-1], 0)

    def test_tones_no_spurious_step_and_planting_only(self):
        high = tone(95)
        for pcm in (SILENCE, BASS, high):
            p = Pipeline(self.root)
            self.assertFalse(any(p.frame(pcm, mag=.8) for _ in range(150)))
        p = Pipeline(self.root, "controller", {"Planting"})
        self.assertFalse(any(p.frame(HIT, ("use_tool",)) for _ in range(6000)))

    def test_cancel_selective_save_and_no_replay(self):
        p = Pipeline(self.root, "controller", {"ToolSwing", "JumpTakeoff"})
        actions = ("use_tool", "vault")
        self.assertGreater(p.frame(actions=actions), 0)
        self.assertEqual(set(p.svc.status["voices"]), {"JumpTakeoff", "ToolSwing"})
        p.svc.command("save", {"config": {"effects": {"ToolSwing": {"enabled": False}}}})
        p.frame(actions=actions)
        self.assertEqual(p.svc.status["voices"], ["JumpTakeoff"])
        p.svc.command("save", {"config": {"effects": {"ToolSwing": {"enabled": True}}}})
        for _ in range(100):
            p.frame(actions=actions)
            self.assertNotIn("ToolSwing", p.svc.status["voices"])
        for name in ("Xbox", "北通鲲鹏50"):
            p = Pipeline(self.root, enabled=set(FISH), name=name)
            for i in range(160):
                p.frame(SOUNDS.get(i, SILENCE), ("use_tool",) if 5 <= i < 40 else ())
            self.assertIn("FishingBite", p.svc.status["voices"])
            self.assertEqual(p.frame(actions=("close_ui",)), 0)
            self.assertEqual(p.svc.detector.fishing.phase, "idle")

    def test_real_sprint_binding_keyboard_and_reader_transition(self):
        with _Harness(self.root) as h:
            svc = h.daemon.feedback = FeedbackService(Presets(self.root / "feedback"))
            svc.store.update({"mode":"controller"})
            reader = _FakeReader()
            h.daemon.manager.feedback_reader = lambda _: reader
            for i in range(120):
                tap = 5 <= i < 11 or 80 <= i < 86
                h.step(ly=.90, pressed=frozenset({Button.L1}) if tap else frozenset())
                svc._tick(time.perf_counter())
                self.assertEqual(svc.detector.gait, 3 if 11 <= i < 86 else 2)
            h.user32.async_keys[ord("W")] = 0x8000
            h.step()
            svc._tick(time.perf_counter())
            self.assertEqual(svc.detector.gait, 2)
            h.user32.async_keys.clear()
            h.step()
            svc._tick(time.perf_counter())
            self.assertEqual(svc.detector.gait, 0)
            game = {"game_pid":4321, "foreground":True}
            svc.publish(reader, game, {"sprint"}, True, False, False, move_mag=1.)
            svc._tick(time.perf_counter())
            self.assertEqual(svc.detector.gait, 3)
            svc.publish(_FakeReader(), game, set(), True, False, False, move_mag=1.)
            svc._tick(time.perf_counter())
            self.assertEqual(svc.detector.gait, 2)

    def test_legacy_and_v3_migration_independent_and_idempotent(self):
        for version in (2, 3):
            root = self.root / str(version)
            root.mkdir()
            effects = {"Footstep": {"enabled": False, "gain":.12}}
            if version == 3:
                effects["Run"] = {"enabled":True, "gain":.93}
            (root / "settings.json").write_text(json.dumps(dict(version=version, effects=effects)))
            store = Presets(root)
            self.assertFalse(store.error)
            self.assertFalse(store.config["effects"]["Walk"]["enabled"])
            self.assertEqual(store.config["effects"]["Run"]["enabled"], version == 3)
            store.update({"mode":"controller","effects":{"Run":{"enabled":True,"gain":.93}}})
            for _ in range(2):
                again = Presets(root)
                self.assertEqual(again.config, store.config)
                again.update({})
            svc = FeedbackService(again)
            reader = _FakeReader()
            for i in range(14):
                now = 10 + i * .01
                svc.latest = (now, reader, 4321, True)
                svc.frames.append((now, svc.epoch, {"sprint"} if not i else set(), True, False, False, 1.))
                svc._tick(now)
            self.assertEqual(svc.last_action, "Run")
            self.assertGreater(svc.writer.desired[1].left, 0)

    def test_channel_mute_stop_and_legacy_dll(self):
        p = Pipeline(self.root)
        p.svc.mixer.signal.split = False
        p.svc.command("save", {"config": {"ambient": True}})
        self.assertFalse(any(p.frame(HIT if i % 30 == 25 else BASS, mag=.8) for i in range(200)))
        self.assertTrue(p.svc.status["dspWarning"])
        for side in ("left", "right"):
            p = Pipeline(self.root, "controller")
            p.svc.command("save", {"config":{"outputs":{k:{"enabled": k == side} for k in ("left", "right")}}})
            self.assertGreater(p.frame(actions=("use_tool",)), 0)
            out = p.svc.writer.desired[1]
            self.assertEqual(out.right if side == "left" else out.left, 0)
            p.svc.command("stop", {})
            self.assertTrue(p.reader.outputs)
            self.assertFalse(any((p.reader.outputs[-1].left, p.reader.outputs[-1].right)))
            for op in ("motorLeft", "motorRight", "preview", "rumble", "calibrate"):
                with self.assertRaises(ValueError):
                    p.svc.command(op, {"id":"Walk"})
            self.assertFalse(any(p.frame(HIT, mag=.8) for _ in range(50)))
            p.svc.command("resume", {})
            p.svc.command("save", {"config":{"enabled": False}})
            self.assertFalse(any(p.frame(HIT, ("vault",), mag=.8) for _ in range(50)))


class VirtualXInput:
    def __init__(self):
        self.slot = 0
        self.packet = 1
        self.fail_read = self.fail_write = self.fail_next_read = False
        self.lt = self.rt = 0
        self.writes = []

    def XInputGetState(self, slot, ptr):
        if self.fail_next_read and slot == self.slot:
            self.fail_next_read = False
            return 1167
        if self.fail_read or slot != self.slot:
            return 1167
        state = ptr._obj
        state.dwPacketNumber = self.packet
        state.Gamepad.bLeftTrigger = self.lt
        state.Gamepad.bRightTrigger = self.rt
        return 0

    def XInputSetState(self, slot, ptr):
        self.writes.append((slot, ptr._obj.wLeftMotorSpeed, ptr._obj.wRightMotorSpeed))
        return 1167 if self.fail_write else 0


class InputPipelineTests(unittest.TestCase):
    def setUp(self):
        from gamepad.devices import GamepadManager
        tmp = tempfile.TemporaryDirectory()
        self.root = Path(tmp.name)
        self.addCleanup(tmp.cleanup)
        self.h = self.enterContext(_Harness(self.root))
        self.d = self.h.daemon
        self.h.store.update({"use_tool":"l2", "tool_wheel":""})
        self.d.devices = []
        self.d._selected_device_id = ""
        x = XInputBackend()
        self.dll = VirtualXInput()
        x.available, x.dll = True, self.dll
        self.d.manager = GamepadManager(x, SimpleNamespace(available=False))
        self.svc = self.d.feedback = FeedbackService(Presets(self.root / "feedback"))
        self.svc.store.update({"mode":"controller"})
        self.scan()

    def scan(self, name="MOBAPAD Chitu 2", path="hid-a"):
        self.d._rescan_at = 0.
        self.d._rescan(self.h.now, [dict(vid=0x045e, pid=0x028e, product=name, path=path)])

    def tick(self, lt=255, rt=0, *, new=True, count=1):
        for _ in range(count):
            self.dll.packet += int(new)
            self.dll.lt, self.dll.rt = lt, rt
            self.h.step()

    def edges(self):
        return [e["flags"] for e in self.h.user32.events if e["kind"] == "mouse"
                and e["flags"] in (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)]

    def test_scan_rescan_reconnect_slot_manual_restart(self):
        self.assertEqual(self.d.engine.trigger_policy, (3,.1))
        self.tick(count=20)
        self.dll.fail_next_read = True
        self.scan()
        self.d.select_device(self.d._device().device_id)
        self.tick(count=10)
        self.assertEqual(self.edges(), [MOUSEEVENTF_LEFTDOWN])
        self.d.update_config({"deadzone_left":.21})
        saved = json.loads((self.root/"config.json").read_text("utf8"))
        self.assertEqual((saved["trigger_release_frames"], saved["trigger_min_hold"]), (2,.08))
        self.assertEqual(saved["deadzone_left"], .21)
        self.dll.slot = 2
        self.scan()
        self.assertEqual(self.d._device().index, 2)
        self.assertEqual(self.d.engine.trigger_policy, (3,.1))
        self.assertEqual(self.edges(), [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])
        self.scan("Xbox 360 Controller", "hid-generic")
        self.tick(0)
        self.assertEqual(self.d.engine.trigger_policy, (2,.08))
        self.svc.command("set_device_preset", {"preset":CHITU_PID})
        self.tick(0)
        self.assertEqual(self.d.engine.trigger_policy, (3,.1))
        self.d.feedback = self.svc = FeedbackService(Presets(self.root / "feedback"))
        self.tick(0)
        self.assertEqual(self.d.engine.trigger_policy, (3,.1))
        self.scan("Xbox 360 Controller", "hid-other")
        self.assertEqual(self.d.engine.trigger_policy, (2,.08))
        self.scan("Xbox 360 Controller", "hid-generic")
        self.assertEqual(self.d.engine.trigger_policy, (3,.1))
        self.svc.command("set_device_preset", {"preset":"auto"})
        self.tick(0)
        self.assertEqual(self.d.engine.trigger_policy, (2,.08))

    def test_no_path_volatile_and_switch_devices(self):
        self.scan("Xbox 360 Controller", "")
        self.tick(0)
        self.svc.command("set_device_preset", {"preset":CHITU_PID})
        self.tick(0)
        self.assertEqual(self.d.engine.trigger_policy, (3,.1))
        self.svc.command("save", {"config":{"gain":.44}})
        self.assertFalse(Presets(self.root/"feedback").config["devicePresets"])
        self.d._apply_scanned_devices_locked([])
        self.scan("Xbox 360 Controller", "")
        self.assertEqual(self.d.engine.trigger_policy, (2,.08))
        for name in ("DualSense", "Xbox One", "Xbox Series X", "八爪鱼5", "北通鲲鹏50",
                     "北通鲲鹏20", "GameSir", "8BitDo", "GuliKit", "PXN-P50S", "Pro Controller", "WinMM"):
            normal = Device(1, Kind.XBOX, name, transport="winmm" if name == "WinMM" else "xinput")
            chitu = Device(0, Kind.XBOX, "魔派赤兔2 Lite")
            self.d._apply_scanned_devices_locked([normal, chitu])
            self.d.select_device(chitu.device_id)
            self.assertEqual(self.d.engine.trigger_policy, (3,.1))
            self.d.select_device(normal.device_id)
            self.assertEqual(self.d.engine.trigger_policy, (2,.08), name)

    def test_bindings_and_no_auto_rewrite(self):
        from gamepad.feedback_diag import run_diagnostics
        for tool, wheel, warning in (("l2","",False), ("l2","r2",True), ("r2","l2",False),
                                     ("l2","l2",True), ("l1+l2","l2",True)):
            bindings = {"use_tool":tool,"tool_wheel":wheel}
            report = run_diagnostics(self.svc, {"bindings":bindings}, other_instances=0)
            item = next(c for c in report["checks"] if c["id"] == "lt_binding")
            self.assertEqual(item["status"] == "warn", warning)
            self.assertEqual(bindings, {"use_tool":tool,"tool_wheel":wheel})

    def test_packet_release_latency_and_fast_repeat(self):
        for duplicate, expected in ((False, 3), (True, 6)):
            for _ in range(5):
                self.tick(count=16)
                expected_downs = self.h.user32.mouse_left_ups() + 1
                self.assertEqual(self.h.user32.mouse_left_downs(), expected_downs)
                for i in range(1, expected+1):
                    self.tick(0, new=i == 1 or not duplicate)
                    if self.h.user32.mouse_left_ups() == expected_downs:
                        break
                self.assertEqual(i, expected)
                self.assertEqual(self.h.user32.mouse_left_ups(), expected_downs)
        self.assertEqual(self.edges(), [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP]*10)

    def test_manager_slot_takeover_and_telemetry(self):
        from gamepad.feedback_device import Output
        self.tick(0)
        reader = self.d.manager.feedback_reader(self.d._device())
        self.dll.fail_write = True
        self.assertFalse(reader.write_output(Output(.2,.1)))
        self.svc._tick(time.perf_counter())
        self.assertFalse(self.svc.status["writtenMotorsKnown"])
        self.dll.fail_write = False
        self.assertTrue(reader.write_output(Output(direct_motors=(.01,.5))))
        self.assertTrue(reader.write_output(Output(direct_motors=(0.,.5))))
        self.assertEqual(self.dll.writes[-1][1], 0)
        self.assertGreater(self.dll.writes[-1][2], 0)
        old = self.d._device()
        other = Device(1, Kind.XBOX, "Xbox Series")
        self.d._apply_scanned_devices_locked([old,other])
        self.dll.slot = 1
        self.tick(count=18)
        self.assertEqual(self.d._device().index, 1)
        self.assertEqual(self.d.engine.trigger_policy, (2,.08))

    def test_dropouts_duplicate_packet_hold_release(self):
        self.tick(count=40)
        for n in (1, 2):
            self.tick(0, count=n)
            self.tick(0, new=False, count=2)
            self.tick(140, 255, count=10)
            self.assertTrue(self.d.engine._r2_down)
            self.dll.fail_read = True
            self.tick(count=4)
            self.dll.fail_read = False
            self.tick(count=10)
        self.assertEqual(self.edges(), [MOUSEEVENTF_LEFTDOWN])
        self.assertEqual(self.d.engine.recovered_lows, 3)
        self.tick(0, count=2)
        self.assertEqual(len(self.edges()), 1)
        self.tick(0)
        self.assertEqual(self.edges(), [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])
        self.tick(count=25)
        self.tick(0)
        self.tick(0, new=False, count=5)
        self.assertEqual(self.edges(), [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP]*2)

    def test_focus_pause_capture_during_gap_and_real_removal(self):
        for reason in ("focus", "pause", "record", "remove"):
            self.tick(count=20)
            self.dll.fail_read = True
            self.tick()
            if reason == "focus":
                self.h.user32.foreground_ok = False
                self.tick()
            elif reason == "pause":
                self.d.set_enabled(False)
            elif reason == "record":
                self.d.set_capture(True)
            else:
                self.d._apply_scanned_devices_locked([])
            self.assertEqual(self.edges(), [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP], reason)
            self.h.user32.foreground_ok = True
            self.d.set_capture(False)
            self.d.set_enabled(True)
            self.dll.fail_read = False
            self.tick(0, count=20)
            self.h.user32.clear()

    def test_change_only_worker_health_and_digital_edges(self):
        r = NativeHidReader("bt-test", 0x057e, 0x2009, "Pro Controller")
        r._writable = False
        r._thread = Mock()
        r._handle = 1
        r.connected = True
        r._opened_at = self.h.now
        r._handle_frame(bytes([0x3f, 0x40, 0, 8]) + b"\x00\x80"*4)
        self.d._apply_scanned_devices_locked([Device(0, Kind.SWITCH, "魔派赤兔 HD", native_hid=True, path="bt-test")])
        self.d.manager._hid_readers["bt-test"] = r
        for seconds in (10,30,60):
            self.h.now = 100. + seconds
            r._read_heartbeat = self.h.now - .3
            self.assertTrue(r.read().data_ok)
            self.assertTrue(r.read().down(Button.L2))
            self.tick(count=20)
            self.assertEqual(self.edges(), [MOUSEEVENTF_LEFTDOWN])
            self.assertFalse(r.input_stalled(self.h.now))
        self.h.now += 3
        self.assertTrue(r.input_stalled(self.h.now))
        self.assertFalse(r.read().data_ok)
        self.tick()
        self.assertEqual(self.edges(), [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])
        r._read_heartbeat = self.h.now
        r._thread.is_alive.return_value = False
        self.assertFalse(r.read().connected)
        r._thread.is_alive.return_value = True
        r._handle = None
        self.assertFalse(r.read().connected)

    @unittest.skipUnless(DLL.exists(), "build PetitAudio first")
    def test_worker_writer_failure_and_emergency_while_holding(self):
        feed = Feed()
        feed.lib = ctypes.CDLL(str(DLL.resolve()))
        self.svc.audio_factory = lambda: feed
        self.svc.start()
        try:
            def until(predicate):
                deadline = time.perf_counter() + 1.5
                while time.perf_counter() < deadline:
                    self.tick(count=6)
                    if predicate():
                        return
                    time.sleep(.002)
                self.fail((self.svc.errors, self.dll.writes[-4:]))
            until(lambda: any(l or r for _, l, r in self.dll.writes))
            self.assertEqual(self.svc.last_action, "ToolSwing")
            self.dll.fail_write = True
            self.svc.command("rumble", {"duration":.5,"strength":.45})
            until(lambda: self.svc.reader.write_error_count > 0)
            self.dll.fail_write = False
            until(lambda: not self.svc.reader.motor_error and any(self.dll.writes[-1][1:]))
            self.svc.command("stop", {})
            until(lambda: self.dll.writes[-1] == (0,0,0))
            self.tick(count=100)
            self.assertEqual(self.dll.writes[-1], (0,0,0))
            self.assertTrue(self.svc.inhibit)
            self.assertEqual(self.edges(), [MOUSEEVENTF_LEFTDOWN])
            self.tick(0, count=6)
            self.assertEqual(self.edges(), [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])
        finally:
            self.svc.close()
        self.assertFalse(self.svc.worker.is_alive())
        self.assertFalse(self.svc.writer.thread.is_alive())
