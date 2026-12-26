"""Deep v207 regressions. Real engine, native DSP and Win32 mapping, virtual endpoints."""
import ctypes
import itertools
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import test_v207_pipeline as v
from gamepad import feedback_service as fs
from gamepad.devices import _xinput_motor_scale
from gamepad.model import Device, Kind, Reading


class TwoPads(v.VirtualXInput):
    def XInputGetState(self, slot, ptr):
        if slot not in (0, 1):
            return 1167
        ptr._obj.dwPacketNumber = self.packet
        ptr._obj.Gamepad.bLeftTrigger = 255 if slot == 0 else 0
        return 0


class Continuity(unittest.TestCase):
    def setUp(self):
        self.t = v.InputPipelineTests()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)

    def test_rescan_order(self):
        t = self.t
        t.dll = t.d.manager.xinput.dll = TwoPads()
        a = dict(vid=0x045e, pid=0x028e, product="MOBAPAD Chitu 2", path="hid-a")
        b = dict(a, product="Xbox 360 Controller", path="hid-b")
        for pads in ([a, b], [b, a], [], [a, b]):
            t.d._rescan_at = 0
            t.d._rescan(t.h.now, pads)
            t.tick(count=45)
            self.assertEqual(t.edges(), [2])
            self.assertEqual(t.d.engine.trigger_policy, (3, .1))
            self.assertNotIn("Chitu", t.d.devices[1].name)

    def test_scan_gap(self):
        t = self.t
        for name in ("MOBAPAD Chitu 2", "Xbox 360 Controller"):
            t.scan(name, name)
            t.tick(0, count=25)
            t.h.user32.clear()
            t.tick(count=40)
            for n in (1, 3, 6, 12):
                t.dll.fail_read = True
                t.tick(count=n)
                t.scan(name, name)
                t.dll.fail_read = False
                t.scan(name, name)
                t.tick(count=8)
                self.assertEqual(t.edges(), [2])
            t.tick(0, count=10)
            self.assertEqual(t.edges(), [2, 4])

    def test_change_report_silence(self):
        t = self.t
        r = v.NativeHidReader("bt-test", 0x057e, 0x2009, "Pro Controller")
        r._writable = False
        r._thread = Mock()
        r._handle = 1
        r.connected = True
        r._opened_at = t.h.now
        r._handle_frame(bytes([0x3f, 0x40, 0, 8])+b"\0\x80\0\0"+b"\0\x80"*2)
        t.d._apply_scanned_devices_locked([Device(0, Kind.SWITCH, "魔派赤兔 HD",
                                                 native_hid=True, path="bt-test")])
        t.d.manager._hid_readers["bt-test"] = r
        reader = v._FakeReader("switch_pro", "Pro Controller")
        t.d.manager.feedback_reader = lambda _: reader
        s = t.svc
        s.audio = v.Feed()
        s.mixer = v.Mixer(v.Signal(ctypes.CDLL(str(v.DLL.resolve()))))
        with patch.object(fs.time, "perf_counter", side_effect=lambda: t.h.now):
            levels = []
            for _ in range(3600):
                r._read_heartbeat = t.h.now-.05
                t.h.step(dt=1/60)
                s._tick(t.h.now)
                out = s.writer.desired[1]
                levels.append(max(out.left, out.right))
            self.assertEqual(t.edges(), [2])
            r._handle_frame(bytes([0x3f, 0, 0, 8])+b"\0\x80"*4)
            t.tick(0, count=10)
            self.assertEqual(t.edges(), [2, 4])
            self.assertGreater(max(levels[:60]), 0)
            self.assertEqual(sum(x > 0 for x in levels[120:]), 0)

    def test_auto_once(self):
        t = self.t
        for preset in ("generic_xinput", "mobapad_chitu", "auto"):
            t.tick(count=20)
            t.svc._tick(time.perf_counter())
            t.svc.command("set_device_preset", {"preset": preset, "deviceKey": t.svc.status["deviceKey"]})
        t.tick()
        self.assertEqual(t.d.engine.trigger_policy, (3, .1))
        self.assertEqual(t.edges(), [2])

    def test_stale_ui(self):
        t = self.t
        def switch(path):
            t.scan("Xbox 360 Controller", path)
            t.tick()
            t.svc._tick(time.perf_counter())
            return t.svc.status
        a = switch("hid-A")
        switch("hid-B")
        with self.assertRaises(ValueError):
            t.svc.command("set_device_preset", dict(preset="mobapad_chitu", deviceKey=a["deviceKey"],
                                                    deviceSession=a.get("deviceSession", "")))
        t.tick()
        self.assertEqual(t.d.engine.trigger_policy, (2, .08))

    def test_takeover(self):
        t = self.t
        t.tick(count=30)
        d = t.d
        d._apply_scanned_devices_locked([d._device(), Device(1, Kind.XBOX, "Xbox Series")])
        original = d.manager.read
        d.manager.read = lambda dev: original(dev) if not dev.index else Reading(
            connected=True, kind=Kind.XBOX, left_x=.26)
        t.tick(70, count=80)
        self.assertEqual(t.edges(), [2])
        self.assertEqual(d._device().index, 0)
        t.tick(0, count=70)
        self.assertEqual(d._device().index, 1)


    def test_telemetry_bounded_and_private(self):
        t = self.t
        t.tick(count=20)
        self.assertFalse(t.d.input_trace_snapshot()["triggerEvents"])
        t.d.set_input_trace(enabled=True)
        t.tick(count=20)
        t.tick(0)
        t.tick(0, new=False)
        t.dll.fail_read = True
        t.tick()
        t.scan()
        t.d.set_enabled(False)
        snap = t.d.input_trace_snapshot()
        self.assertTrue({"frame", "read-gap", "scan", "release"} <= {x["event"] for x in snap["triggerEvents"]})
        self.assertFalse(snap["triggerEvents"][-1]["mouseLeft"])
        self.assertIn("暂停映射", snap["reportText"])
        self.assertNotIn("hid-a", str(snap))
        self.assertEqual(snap["triggerEvents"][0]["rawLT"], 255)
        self.assertTrue(any(x["fresh"] is False for x in snap["triggerEvents"]))

    def test_rates_gaps_real_disconnect_and_release(self):
        for rate in (30, 60, 90, 120, 240, 500):
            t = self.t
            def advance(value, count):
                t.dll.lt = value
                for _ in range(count):
                    t.dll.packet += 1
                    t.h.step(dt=1/rate)
            t.dll.fail_read = False
            t.scan()
            advance(0, rate//4)
            t.h.user32.clear()
            advance(255, rate//3)
            advance(0, 3 if rate >= 240 else 2)
            advance(200, rate//3)
            t.dll.fail_read = True
            advance(255, int(.09*rate))
            t.scan()
            t.dll.fail_read = False
            advance(255, rate//3)
            self.assertEqual(t.edges(), [2], rate)
            delay = 0
            while t.edges() == [2] and delay < rate:
                advance(0, 1)
                delay += 1
            self.assertLessEqual(delay/rate, .101)
            self.assertEqual(t.edges(), [2, 4])
            advance(255, rate//4)
            t.dll.fail_read = True
            delay_gap = 0
            while t.edges() == [2, 4, 2] and delay_gap < rate:
                advance(255, 1)
                delay_gap += 1
            self.assertTrue(.124 <= delay_gap/rate <= .125+1/rate)
            self.assertEqual(t.edges(), [2, 4, 2, 4])
            print("release/gap ms", rate, round(1000*delay/rate, 2), round(1000*delay_gap/rate, 2))

    def test_long_hold(self):
        t = self.t
        start = t.h.now
        for second in range(300):
            if second % 2 == 0:
                t.scan()
            t.tick(255, 255 if second % 3 else 0, count=58)
            t.tick(0, count=2)
            t.tick(70, count=60)
            self.assertEqual(t.edges(), [2], second)
        self.assertAlmostEqual(t.h.now - start, 300)
        t.tick(0, count=10)
        self.assertEqual(t.edges(), [2, 4])

    def test_ambiguous_first_scan_and_sparse_indices(self):
        from gamepad.devices import discover
        a = dict(vid=0x045e, pid=0x028e, product="MOBAPAD Chitu 2", path="hid-a")
        backend = Mock(spec=["state", "activity"])
        for slots in ((0, 1), (1, 3)):
            backend.state.side_effect = lambda s: object() if s in slots else None
            backend.activity.return_value = 5
            for name in ("Xbox One", "飞智八爪鱼5", "MOBAPAD Chitu 2"):
                b = dict(a, path="hid-b", product=name)
                for seq in ([a, b], [b, a]):
                    devices = discover(backend, hid_pads=seq)
                    self.assertEqual(tuple(d.index for d in devices), slots)
                    self.assertFalse(any(d.path or d.vid or "Chitu" in d.name for d in devices))

    def test_same_model_scope_and_legacy_auto(self):
        # 输入策略与震动预设解耦后：赤兔可靠身份始终启用 LT 保护，
        # 旧通用 VID/PID 的“震动配置”不得关闭它（本轮修复的核心语义）。
        t = self.t
        legacy = {"xinput:045e:028e": "generic_xinput"}
        t.svc.store.update(dict(devicePresets=legacy))
        t.tick()
        self.assertEqual(t.d.engine.trigger_policy, (3, .1))
        t.svc.command("set_device_preset", dict(preset="auto"))
        t.tick()
        self.assertEqual(t.d.engine.trigger_policy, (3, .1))
        t.scan(path="hid-b")
        self.assertEqual(t.d.engine.trigger_policy, (3, .1))
        t.scan(path="hid-a")
        self.assertEqual(t.d.engine.trigger_policy, (3, .1))
        # 明确为当前实体设备选择通用输入策略时，才关闭赤兔保护。
        t.svc.command("set_device_preset", dict(preset="generic_xinput"))
        t.tick()
        self.assertEqual(t.d.engine.trigger_policy, (2, .08))


    def test_gap_breaks_low_confirmation(self):
        t = self.t
        t.tick(count=40)
        t.tick(0, count=2)
        t.dll.fail_read = True
        t.tick(count=5)
        t.dll.fail_read = False
        t.tick(0)
        t.tick(count=25)
        self.assertEqual(t.edges(), [2])
        t.tick(0, count=3)
        self.assertEqual(t.edges(), [2, 4])

    def test_confirmed_loss_drops_slot_identity_until_rediscovery(self):
        t = self.t
        t.tick(count=20)
        key = t.d._device().session_key
        t.dll.fail_read = True
        t.tick(count=20)
        self.assertEqual(t.edges(), [2, 4])
        t.dll.fail_read = False
        t.tick(0)
        self.assertNotEqual(key, t.d._device().session_key)
        # 只读身份证据保留：确认丢失后型号参数不应退回通用值，重扫后仍一致。
        self.assertEqual(t.d.engine.trigger_policy, (3, .1))
        t.scan()
        self.assertEqual(t.d.engine.trigger_policy, (3, .1))

    def test_partial_duplicate_metadata(self):
        t = self.t
        t.dll = t.d.manager.xinput.dll = TwoPads()
        a = dict(vid=0x045e, pid=0x028e, product="MOBAPAD Chitu 2", path="hid-a")
        b = dict(a, product="Xbox 360 Controller", path="hid-b")
        for pads in ([a, b], [b], [dict(a, path=""), b], [dict(a, product=""), b], [a, b]):
            t.d._rescan_at = 0
            t.d._rescan(t.h.now, pads)
            t.tick(count=20)
            self.assertEqual(t.edges(), [2])
            self.assertEqual(t.d.engine.trigger_policy, (3, .1))
            self.assertEqual(t.d._device().path, "hid-a")


class Rumble(unittest.TestCase):
    def pipe(self, *args, **kwargs):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return v.Pipeline(Path(temp.name), *args, **kwargs)

    def test_step_after_muted_landing(self):
        for enabled in ({"Walk", "Landing"}, {"Walk"}):
            p = self.pipe(enabled=enabled)
            jump = {10+i: v.tone(k) for i, k in enumerate(range(4, 11))}
            jump.update({44: v.tone(1), 60: v.HIT})
            for i in range(61):
                p.frame(jump.get(i, v.SILENCE), ("vault",) if i == 0 else (), .9)
            self.assertIn("Walk", p.svc.status["voices"])

    def test_cadence(self):
        for mode in ("audio", "smart", "mixed", "controller"):
            p = self.pipe(mode)
            p.svc.command("save", {"config": {"effects": {"Walk": {"ms": 800}}}})
            levels = [_xinput_motor_scale(p.frame(v.HIT if i % 40 == 25 else v.BASS, mag=.9))
                      for i in range(1600)]
            self.assertEqual(p.frame(), 0)
            self.assertGreater(sum(bool(x) for x in levels), 100)
            self.assertEqual(p.svc.mixer.voice_limit_hits, 0)
            self.assertLessEqual(max(len(list(group)) for on, group in itertools.groupby(levels, bool) if on), 25)

    def test_slow_walk_classic(self):
        for kind in ("dualsense", "dualsense_bt"):
            p = self.pipe("controller", {"SlowWalk"}, kind, "DualSense")
            self.assertGreater(max(p.frame(actions=("slow_walk",), mag=.35) for _ in range(200)), 0)
            self.assertEqual(p.frame(), 0)

    def test_betop_muted_motors(self):
        for left, right in ((0, 0), (1, 0), (0, 1)):
            p = self.pipe("audio", {"FishingBite"}, "xinput", "北通鲲鹏50")
            p.svc.command("save", {"config": {"effects": {"FishingBite": dict(left=left, right=right)}}})
            for i in range(164):
                p.frame(v.SOUNDS.get(i, v.SILENCE), ("use_tool",) if 5 <= i < 40 else ())
            out = p.svc.writer.desired[1]
            self.assertEqual(tuple(map(bool, out.direct_motors or (out.left, out.right))), (left, right))
    def test_every_action_isolation_save_reload_and_modes(self):
        from gamepad.feedback_config import defaults, MODES
        keys = set(defaults()["effects"]) - {"Footstep"}
        for mode in MODES:
            for key in sorted(keys):
                for enabled in ({key}, keys - {key}):
                    p = self.pipe(mode, enabled)
                    s = p.svc
                    cfg = s.store.config
                    self.assertEqual(cfg["mode"], mode)
                    for action, effect in cfg["effects"].items():
                        s.mixer.clear()
                        s.arbiter.reset()
                        gait = {"SlowWalk": 1, "Walk": 2, "Run": 3}.get(action, 0)
                        # Confirmed events injected at the playback boundary.
                        allowed = s._play_arbitrated(cfg, effect, 1., fs.SOURCE_FALLBACK, gait=gait)
                        self.assertEqual(allowed, action in enabled, (mode, key, action))
                        out = s.mixer.render(cfg, 1., False, False, gait=gait, moving=bool(gait))
                        self.assertEqual(bool(out.left or out.right), allowed, (mode, key, action))

    def test_all_durations_and_gaits(self):
        for gait, mag, controls in (("SlowWalk", .35, ("slow_walk",)), ("Walk", .9, ()),
                                    ("Run", 1., ("sprint",))):
            for duration in (30, 100, 300, 800, 1500, 3000):
                p = self.pipe("controller", {gait})
                p.svc.command("save", dict(config=dict(effects={gait: dict(ms=duration)})))
                frames = [p.frame(actions=controls, mag=mag) for _ in range(800)]
                bursts = [(value, len(list(group))) for value, group in itertools.groupby(frames, bool)]
                on = [ms for value, ms in bursts if value]
                off = [ms for value, ms in bursts[1:-1] if not value]
                self.assertGreater(len(on), 4, (duration, gait))
                self.assertGreaterEqual(min(off), 7)
                self.assertEqual(p.svc.store.config["effects"][gait]["ms"], duration)
                self.assertEqual(p.frame(), 0)
                self.assertEqual(p.svc.mixer.voice_limit_hits, 0)
                print("cadence", gait, duration, "maxOn/minOff(ms)", max(on)*10, min(off)*10)

    def test_five_minutes(self):
        for case in ("idle", "menu", "walk", "mixed", "fishing"):
            p = self.pipe("mixed" if case == "mixed" else "audio")
            count = 0
            for i in range(30000):
                mag = .9 if case in ("walk", "mixed") else 0.
                k = i % 300
                actions = ("sprint",) if case == "mixed" and k == 100 else ()
                pcm = v.HIT if i % 40 == 25 else v.BASS
                if case == "fishing":
                    pcm = v.SOUNDS.get(k, v.SILENCE)
                    actions = ("use_tool",) if 5 <= k < 40 or 185 <= k < 239 else ()
                count += bool(p.frame(pcm, actions, mag, case == "menu"))
            self.assertEqual(bool(count), case not in ("idle", "menu"), case)
            self.assertEqual(p.svc.mixer.voice_limit_hits, 0)
            self.assertEqual(p.svc.mixer.bg_limit_hits, 0)
            self.assertEqual(p.frame(), 0)
            print("300s", case, count)

    def test_writer_stop_during_first_reset(self):
        from gamepad.feedback_device import Writer, Output, RESET
        writer = Writer()
        reached = v.threading.Event()
        resume = v.threading.Event()
        actual = []
        class Reader:
            def write_output(self, state):
                actual.append(state)
                if len(actual) == 1:
                    reached.set()
                    resume.wait(2)
                return True
        reader = Reader()
        writer.thread.start()
        try:
            writer.set(reader, Output(.3, .4))
            self.assertTrue(reached.wait(1))
            writer.force_stop([reader])
        finally:
            resume.set()
            writer.close()
        self.assertTrue(actual)
        self.assertTrue(all(state == RESET for state in actual))
