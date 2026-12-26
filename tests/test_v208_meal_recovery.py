"""Regression cases from the 56c33cca75 build review. No desktop input."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw, ImageFont

from gamepad import __main__ as app
from gamepad.bounded_io import BoundedIO
from gamepad.daemon import Hub
from gamepad.feedback_events import Detector
from gamepad.instance_lock import instance_info_path
from gamepad.menu_detection import detect_dialog
from gamepad.model import Button
from gamepad.sink import VK
from gamepad.ui import serve
import test_v207_pipeline as pipeline
from test_v208_audit_replay import scenery
from test_v208_dialog_recovery import image_for_dialog
from test_v208_final import sample
from test_v209_stability import a, harness

DOWN, LEFT = Button.DPAD_DOWN, Button.DPAD_LEFT


def press(h, *keys, length=8, rest=15):
    start = len(h.user32.events)
    for _ in range(length):
        h.step(pressed=frozenset(keys))
    h.advance_idle(rest)
    return [e["vk"] for e in h.user32.events[start:] if e["kind"] == "key" and e["down"]]


class Meals(unittest.TestCase):
    def test_meal_and_diagonal_do_not_enter_build(self):
        with harness() as h:
            for i in range(120):
                h.step(pressed=frozenset({LEFT, DOWN} if i < 60 else {DOWN}))
                self.assertIn(VK["Z"], h.daemon.sink._keys)
            h.advance_idle()
            self.assertFalse(h.daemon._build_mode)
            self.assertEqual(h.user32.key_ups().count(VK["Z"]), 1)
            self.assertEqual(press(h, DOWN), [VK["Z"]])
            press(h, LEFT, length=55)
            for group in range(3):
                self.assertTrue(h.daemon._build_mode)
                self.assertEqual(press(h, DOWN), [VK["2"]])
                press(h, Button.R1)
                self.assertEqual(h.daemon._build_tool_group, (group+1)%3)
            press(h, LEFT, length=55)
            self.assertEqual(press(h, DOWN), [VK["Z"]])

    def test_keyboard_and_mouse_leave_build_only_for_foreground_exit(self):
        with harness() as h:
            d = h.daemon
            event = d.input_mode.note_raw_kbm_event
            for mode in ("keyboard", "mouse"):
                self.assertEqual(press(h, Button.NORTH), [VK["K"]])
                with patch("gamepad.daemon.cursor_pos", return_value=(530,305)):
                    event(is_hardware=True, kind="mouse", button_flags=1)
                event(is_hardware=False, kind="keyboard", vkey=VK["ESC"])
                with patch("gamepad.daemon.foreground_game_client", return_value=None):
                    event(is_hardware=True, kind="keyboard", vkey=VK["ESC"])
                self.assertEqual(press(h, DOWN), [VK["2"]])
                with patch("gamepad.daemon.cursor_pos", return_value=(1080,26)):
                    event(is_hardware=True, kind=mode, vkey=VK["ESC"], button_flags=1)
                self.assertEqual(press(h, DOWN), [VK["Z"]])
                self.assertFalse(d._build_mode)

    def test_y_leads_chat_and_does_not_open_construction(self):
        with harness() as h:
            press(h, Button.NORTH, length=2, rest=0)
            press(h, Button.NORTH, Button.L1)
            self.assertNotIn(VK["K"], h.user32.key_downs())
            self.assertIn(VK["ENTER"], h.user32.key_downs())
            self.assertEqual(press(h, DOWN), [VK["Z"]])

    def test_mouse_mode_and_shoulder_combos(self):
        with harness() as h:
            press(h, Button.R3)
            self.assertIn(VK["LALT"], h.daemon.sink._keys)
            h.step(pressed=frozenset({DOWN}))
            self.assertIn(VK["Z"], h.daemon.sink._keys)
            self.assertNotIn(VK["LALT"], h.daemon.sink._keys)
            h.advance_idle(15)
            self.assertIn(VK["LALT"], h.daemon.sink._keys)
            press(h, Button.R3)
            for mod in (Button.L1,Button.R1):
                self.assertNotIn(VK["Z"], press(h, mod, DOWN))
                self.assertEqual(press(h, DOWN), [VK["Z"]])


def timeline(aa, rt=(), walk=(), captures=(14,28), hz=120):
    with harness() as h:
        h.daemon._menu_running = True
        h.step()
        sample(h,scenery())
        out = {k: [] for k in ("F","W","SPACE","RT")}
        for i in range(100):
            if i in captures:
                sample(h,scenery())
            old = len(h.user32.events)
            h.step(pressed=a if i in aa else frozenset(), rt=.95 if i in rt else 0,
                   ly=1 if i in walk else 0, dt=1/hz)
            for e in h.user32.events[old:]:
                if e["kind"] == "key":
                    for k in ("F","W","SPACE"):
                        if e["vk"] == VK[k]:
                            out[k].append(i)
                elif e["kind"] == "mouse" and e["flags"] in (2,4):
                    out["RT"].append(i)
        return out


class Combinations(unittest.TestCase):
    def test_moving_jump_is_immediate(self):
        for hz in (60,120,240):
            out = timeline(range(5,11), range(15,23), range(1,15), (20,), hz)
            self.assertEqual(out["F"], [5,11])
            self.assertEqual(out["SPACE"], [5,11])
            self.assertEqual(out["W"], [1,15])
            self.assertEqual(out["RT"][0], 15)

    def test_independent_actions_keep_relative_edges(self):
        out = timeline(range(5,11), range(15,23), captures=(20,))
        self.assertEqual(out["F"], [20,26])
        self.assertEqual(out["RT"], [30,41])

    def test_gap_between_captures(self):
        out = timeline([*range(7),*range(18,25)], captures=(14,22))
        self.assertEqual(out["F"], [14,21,32,39])
        self.assertEqual(out["SPACE"], out["F"])
        out = timeline(range(8), [*range(8),*range(18,28)])
        self.assertEqual(out["RT"], [14,25,32,43])

    def test_release_starts_fishing_window(self):
        d = Detector()
        for i in range(53):
            active = 26 <= i < 52
            timing = ((i-5)/100, (i-31)/100 if i >= 31 else None) if active else None
            d.context(i/100, {"use_tool"} if active else set(), False, False, False, tool_timing=timing)
            if active:
                self.assertEqual(d.fishing.phase, "aim")
        self.assertEqual(d.fishing.phase, "cast")
        self.assertAlmostEqual(d.fishing.since, .52)
        self.assertFalse(d.fishing.expire(1.56))


class Dialogue(unittest.TestCase):
    def test_continuous_four_dark_pixels(self):
        for count in (0,1,2):
            im = image_for_dialog(count)
            original = detect_dialog(im)
            ImageDraw.Draw(im).rectangle((180,264,183,267), fill=(44,44,44))
            self.assertEqual(detect_dialog(im), original)

    def test_chinese_lettering_in_bubble(self):
        path = Path(os.environ.get("WINDIR","C:/Windows"))/"Fonts/msyh.ttc"
        if not path.exists():
            self.skipTest("Microsoft YaHei unavailable")
        for size in (14,18,22):
            font = ImageFont.truetype(str(path),size)
            for count in (0,1,2):
                original = image_for_dialog(count).resize((1100,688))
                for y in range(504,540,2):
                    im = original.copy()
                    ImageDraw.Draw(im).text((334,y),"今天的天气真好，我们一起出去吧！",
                                             font=font,fill=(64,53,40))
                    layout = detect_dialog(im.resize((550,344),Image.Resampling.BILINEAR))
                    self.assertIsNotNone(layout,(size,count,y))
                    self.assertEqual(len(layout.rows),max(1,count))
                    if y == 520 and size == 18:
                        with harness() as h:
                            for i in range(65):
                                if i%14 == 0:
                                    sample(h, im)
                                h.step(pressed=a if 20<=i<24 else frozenset())
                            self.assertEqual(h.user32.mouse_left_downs(),1)
                            self.assertTrue(h.user32.cursor_positions)
                            self.assertFalse({VK["F"],VK["SPACE"]} & set(h.user32.key_downs()))

    def test_initial_negative_and_long_blank_transition(self):
        for onset in (20,30):
            with harness() as h:
                h.daemon._menu_running = True
                h.step()
                initial = scenery() if onset == 20 else image_for_dialog(0)
                if onset == 30:
                    ImageDraw.Draw(initial).rectangle((271,334,279,339),fill=(236,234,212))
                sample(h,initial)
                for i in range(84):
                    if i == 3:
                        sample(h,initial)
                    if i in (onset,onset+14,onset+28):
                        sample(h,image_for_dialog(2))
                    h.step(pressed=a if i < 6 else frozenset(),rt=.95 if i < 26 else 0)
                self.assertEqual(h.user32.mouse_left_downs(),1)
                self.assertTrue(h.user32.cursor_positions)
                self.assertFalse({VK["F"],VK["SPACE"]} & set(h.user32.key_downs()))


class Recovery(unittest.TestCase):
    def test_one_stuck_read_keeps_hold_on_fresh_retry(self):
        t = pipeline.InputPipelineTests()
        t.setUp()
        gate = threading.Event()
        try:
            t.h.store.update({"use_tool":"r2","tool_wheel":"l2"})
            t.scan("BETOP Kunpeng 20")
            original = t.dll.XInputGetState
            t.tick(0,210,count=20)

            def first_only(index, ptr):
                t.dll.XInputGetState = original
                gate.wait(4)
                ptr._obj.Gamepad.wButtons = 2
                return 0

            t.dll.XInputGetState = first_only
            t.tick(0,210,count=3)
            self.assertEqual(t.edges(),[2])
            self.assertEqual(t.d._disconnects,0)
            gate.set()
            t.tick(0,210,count=10)
            t.tick(0,0,count=20)
            self.assertEqual(t.edges(),[2,4])
            self.assertNotIn(VK["Z"],t.h.user32.key_downs())
        finally:
            gate.set()
            t.doCleanups()

    def test_driver_timeout_releases_controls_and_discards_late_result(self):
        t = pipeline.InputPipelineTests()
        t.setUp()
        gate = threading.Event()
        try:
            t.h.store.update({"use_tool":"r2","tool_wheel":"l2"})
            t.scan("BETOP Kunpeng 20")
            original = t.dll.XInputGetState
            t.tick(0,210,count=20)

            def blocked(index, ptr):
                result = original(index,ptr)
                ptr._obj.Gamepad.wButtons = 2
                gate.wait(5)
                return result

            t.dll.XInputGetState = blocked
            start = time.perf_counter()
            t.tick(0,0)
            self.assertLess(time.perf_counter()-start,1.)
            self.assertTrue(t.d.hub.snapshot()["driver_stalled"])
            self.assertEqual(t.edges(),[2,4])
            t.dll.XInputGetState = original
            gate.set()
            workers = t.d.manager.xinput._polls[t.dll.slot]._workers
            self.assertEqual(len(workers), 2)
            self.assertTrue(all(w.done.wait(1) for w in workers))
            t.tick(0,0,count=3)
            self.assertFalse(t.d.hub.snapshot()["driver_stalled"])
            t.tick(0,210,count=20)
            t.tick(0,0,count=20)
            self.assertEqual(t.edges(),[2,4,2,4])
            self.assertNotIn(VK["Z"],t.h.user32.key_downs())
        finally:
            gate.set()
            t.doCleanups()

    def test_bounded_workers(self):
        io = BoundedIO("test-stuck")
        gate = threading.Event()
        try:
            for i in range(6):
                with self.assertRaises(TimeoutError):
                    io.call(lambda:gate.wait(3),.02)
                if i == 0:
                    time.sleep(.52)
            self.assertEqual(len(io._workers),2)
        finally:
            gate.set()
        self.assertTrue(all(w.done.wait(1) for w in io._workers))
        self.assertEqual(io.call(lambda:42,.2),42)

    def test_blocked_screenshot_cannot_hide_next_confirm(self):
        gate = threading.Event()
        with harness() as h:
            d = h.daemon
            d._menu_running = True
            def blocked(**kw):
                gate.wait(4)
                return scenery()
            try:
                with patch("PIL.ImageGrab.grab",side_effect=blocked):
                    d.menu_capture.sample(True,bags=False)
                self.assertTrue(d.menu_capture.stalled)
                time.sleep(.15)
                for i in range(65):
                    if i%14==0:
                        sample(h,image_for_dialog(2))
                    if i==15:
                        gate.set()
                    h.step(pressed=a if i==20 else frozenset())
                self.assertFalse(d.menu_capture.stalled)
                self.assertEqual(h.user32.mouse_left_downs(),1)
                self.assertNotIn(VK["SPACE"], h.user32.key_downs())
            finally:
                gate.set()

    def test_slow_health_and_partial_record_allow_handover(self):
        with (tempfile.TemporaryDirectory() as root,
              patch("gamepad.instance_lock.user_data_dir",return_value=Path(root)),
              patch.object(app.sys,"frozen",True,create=True)):
            hub = Hub()
            server = serve(hub,0)
            try:
                hub.last_tick = time.monotonic()-14
                instance_info_path().write_text(json.dumps({"pid":os.getpid()}),encoding="utf8")
                handler = server.RequestHandlerClass
                original = handler._json
                def reply(self,data,*args,**kwargs):
                    if self.path == "/api/health":
                        time.sleep(1.7)
                    return original(self,data,*args,**kwargs)
                lock = Mock()
                lock.acquire.side_effect = hub.stop_event.is_set
                with patch.object(handler,"_json",reply), patch.object(app,"request_tray_exit",return_value=False):
                    info = app._running_record()
                    self.assertEqual(app._mapping_status(info),"stalled")
                    self.assertTrue(app._recover_instance(lock,info))
                    self.assertTrue(hub.stop_event.is_set())
            finally:
                server.shutdown()
                server.server_close()
