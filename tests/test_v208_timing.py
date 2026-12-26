"""Regression coverage for the 05154be8b9 review, using isolated inputs and HTTP."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from PIL import ImageDraw

from gamepad import __main__ as app
from gamepad.daemon import Hub
from gamepad.hid_native import NativeHidReader
from gamepad.instance_lock import instance_info_path
from gamepad.menu_detection import detect_dialog
from gamepad.model import Button
from gamepad.sink import VK
from gamepad.ui import serve
from test_v207_pipeline import DLL, FISH, Pipeline, SILENCE, SOUNDS
from test_v208_audit_replay import scenery
from test_v208_dialog_recovery import image_for_dialog
from test_v208_final import sample
from test_v209_stability import a, harness


def playback(lag, length, *, enabled=True, rt_at=0, hz=120, extra=None):
    with harness() as h:
        d = h.daemon
        d.engine.config.dialog_navigation = enabled
        d._menu_running = True
        h.step()
        sample(h, scenery())
        spans = {key: [] for key in ("F", "SPACE", "W", "RT")}
        start = {}
        for frame in range(100 + length):
            if frame == lag:
                sample(h, scenery())
            old = len(h.user32.events)
            more = extra is not None and extra <= frame < extra+3
            h.step(pressed=a if frame < length or more else frozenset(),
                   rt=.95 if rt_at <= frame < rt_at+length else 0,
                   ly=1 if frame < 24 else 0, dt=1/hz)
            for event in h.user32.events[old:]:
                if event["kind"] == "key" and event["vk"] in (VK["W"],VK["F"],VK["SPACE"]):
                    key = next(k for k in ("W","F","SPACE") if VK[k]==event["vk"])
                    down = event["down"]
                elif event["kind"] == "mouse" and event["flags"] in (2,4):
                    key, down = "RT", event["flags"] == 2
                else:
                    continue
                if down:
                    start[key] = frame
                else:
                    spans[key].append(frame - start.pop(key))
        if start:
            raise AssertionError(start)
        return spans


class DurationTests(unittest.TestCase):
    def test_actual_key_and_mouse_durations_at_three_rates(self):
        for hz in (60,120,240):
            for length in (2,10,40):
                for rt_at in (0,3):
                    with self.subTest(hz=hz, length=length, rt=rt_at):
                        lag = round(.1*hz)
                        reference = playback(lag,length,hz=hz,rt_at=rt_at,enabled=False)
                        self.assertEqual(playback(lag,length,hz=hz,rt_at=rt_at),reference)
                        self.assertEqual(reference["W"],[24])
                        self.assertEqual(reference["SPACE"],[length])

    def test_rapid_taps_keep_both_lengths(self):
        for lag in (4,12,19,None):
            result = playback(lag,2,extra=5)
            for key in ("SPACE","F"):
                self.assertEqual(result[key],[2,3])

    def test_custom_confirm_does_not_split_a_hold(self):
        with harness() as h:
            h.daemon._menu_running = True
            h.store.update({"confirm_click":"west"})
            for frame in range(75):
                if frame in (11,24,39):
                    sample(h,scenery())
                buttons = a if 1 <= frame < 45 else frozenset()
                if frame == 12:
                    buttons |= {Button.WEST}
                h.step(pressed=buttons)
                for key in ("F","SPACE"):
                    if 1 <= frame < 45:
                        self.assertIn(VK[key],h.daemon.sink._keys)
                    else:
                        self.assertNotIn(VK[key],h.daemon.sink._keys)
            self.assertEqual(h.user32.key_downs().count(VK["SPACE"]),1)
            self.assertEqual(h.user32.mouse_left_downs(),0)

    def test_custom_confirm_is_not_replayed_as_tool_after_release(self):
        with harness() as h:
            h.daemon._menu_running = True
            h.store.update({"confirm_click":"west"})
            for frame in range(70):
                if frame in (11,24,39):
                    sample(h,scenery())
                buttons = a if 1 <= frame < 16 else frozenset()
                if frame == 12:
                    buttons |= {Button.WEST}
                h.step(pressed=buttons)
            self.assertEqual(h.user32.key_downs().count(VK["F"]),1)
            self.assertEqual(h.user32.mouse_left_downs(),0)

    def test_switching_focus_cancels_playback_tail(self):
        with harness() as h:
            h.daemon._menu_running = True
            for i in range(60):
                if i == 12:
                    sample(h,scenery())
                h.user32.foreground_ok = i != 14
                h.step(pressed=a if i < 10 else frozenset())
            self.assertEqual(h.user32.key_downs().count(VK["SPACE"]),1)
            self.assertEqual(h.user32.key_ups().count(VK["SPACE"]),1)
            self.assertFalse(h.daemon._deferred.queues)


class DialogueTests(unittest.TestCase):
    def test_side_objects_do_not_move_the_bubble_edges(self):
        for count in (0,1,2):
            for box in ((80,230,130,290),(420,230,464,300),(132,248,139,270)):
                with self.subTest(count=count, box=box), harness() as h:
                    image = image_for_dialog(count)
                    expected = detect_dialog(image)
                    ImageDraw.Draw(image).rectangle(box, fill=(233,230,210))
                    self.assertEqual(detect_dialog(image),expected)
                    for i in range(60):
                        if i%14 == 0:
                            sample(h,image)
                        h.step(pressed=a if i==20 else frozenset())
                    self.assertTrue(h.user32.cursor_positions)
                    self.assertEqual(h.user32.mouse_left_downs(),1)
                    self.assertFalse(set(h.user32.key_downs()) & {VK["F"],VK["SPACE"]})

    def test_wide_screens_preserve_target_coordinates(self):
        for count in (0,1,2):
            for width,height in ((1280,720),(3440,1440),(3840,1080)):
                image = image_for_dialog(count).resize((width,height))
                with harness() as h:
                    sample(h,image)
                    candidate = h.daemon.menu_capture.dialog_candidate
                    self.assertIsNotNone(candidate,(count,width,height))
                    self.assertEqual(len(candidate.layout.rows),max(1,count))
                    self.assertLess(candidate.layout.rows[0][0][1],candidate.size[1])

    def test_blank_bubble_and_first_delayed_capture(self):
        for origin in ("bubble","blank","first"):
            with self.subTest(origin=origin), harness() as h:
                d = h.daemon
                d._menu_running = True
                h.step()
                if origin == "bubble":
                    initial = image_for_dialog(0)
                    ImageDraw.Draw(initial).rectangle((271,334,279,339), fill=(236,234,212))
                    sample(h,initial)
                elif origin == "blank":
                    sample(h,scenery())
                for i in range(80):
                    if i == 1 and origin == "first":
                        d.menu_capture.capturing = True
                    if i in (20,34,48,62):
                        sample(h,image_for_dialog(2))
                    h.step(pressed=a if i<6 else frozenset(),rt=.95 if i<21 else 0)
                self.assertEqual(h.user32.mouse_left_downs(),1)
                self.assertEqual(h.user32.mouse_left_ups(),1)
                self.assertTrue(h.user32.cursor_positions)
                self.assertFalse(set(h.user32.key_downs()) & {VK["F"],VK["SPACE"]})


class RecoveryTests(unittest.TestCase):
    def test_corrupt_switch_mode_transition_and_silence(self):
        for report in (b"\x30",b"\x30\x01\x02",b"\x3f",b""):
            with harness() as h:
                reader = NativeHidReader("bt-test",0x057e,0x2009,"Pro Controller")
                reader.connected,reader._writable = True,False
                reader._thread,reader._handle,reader._opened_at = Mock(),1,h.now
                reader._handle_frame(bytes([0x3f,0x40,0,8])+b"\x00\x80"*4)
                reader._handle_frame(report)
                h.now += 360
                reader._read_heartbeat = h.now
                self.assertEqual(reader.input_stalled(h.now),bool(report))
                self.assertEqual(reader.read().down(Button.L2),not report)
                reader._handle_frame(bytes([0x30])+bytes(63))
                self.assertFalse(reader.input_stalled(h.now))
                reader._handle = None

    def test_live_installation_replaces_stale_metadata(self):
        with (tempfile.TemporaryDirectory() as root,
              patch("gamepad.instance_lock.user_data_dir",return_value=Path(root)),
              patch.object(app.sys,"frozen",True,create=True)):
            hub = Hub()
            server = serve(hub,0)
            try:
                hub.last_tick = time.monotonic()-14
                expected = app._running_record()
                for invalid in ({"pid":os.getpid()},dict(expected,pid=os.getpid()+123),
                                dict(expected,port=0),dict(expected,build_id="old")):
                    instance_info_path().write_text(json.dumps(invalid),encoding="utf8")
                    current = app._running_record()
                    self.assertEqual(current,expected)
                    self.assertEqual(app._mapping_status(current),"stalled")
                    self.assertFalse(app._request_local_exit(invalid))
                self.assertFalse(hub.stop_event.is_set())
                self.assertTrue(app._request_local_exit(expected))
                self.assertTrue(hub.stop_event.wait(1))
            finally:
                server.shutdown()
                server.server_close()

    def test_stalled_window_lookup_verifies_foreground_and_recovers(self):
        with harness() as h:
            d = h.daemon
            stop = Mock()
            stop.is_set.side_effect = lambda: stop.wait.call_count >= 5
            stop.wait.side_effect = lambda **kw: setattr(h,"now",h.now+4.2)
            d.manager.scan = Mock(return_value=[h.device])
            gate = threading.Event()
            server = serve(d.hub,0)
            try:
                with (patch("gamepad.daemon.list_hid_pads",return_value=[]),
                      patch("gamepad.daemon.other_petitpad_count",return_value=0),
                      patch("gamepad.daemon.game_status",side_effect=lambda: gate.wait(5)),
                      patch("gamepad.sink.game_audio_pid",return_value=4321)):
                    d._background_monitor(stop)
                self.assertEqual(d.manager.scan.call_count,5)
                self.assertEqual(d._cached_game_status["game_pid"],4321)
                self.assertTrue(d._cached_game_status["foreground"])
                d.hub.last_tick = h.now
                info = dict(port=server.server_port, build_id=d.hub.snapshot()["build_id"])
                self.assertEqual(app._mapping_status(info),"window_stalled")
                self.assertFalse(app._probe_petitpad(server.server_port))
                gate.set()
                stop.wait.reset_mock()
                stop.is_set.side_effect = lambda: stop.wait.call_count >= 1
                with (patch("gamepad.daemon.list_hid_pads",return_value=[]),
                      patch("gamepad.daemon.other_petitpad_count",return_value=0),
                      patch("gamepad.daemon.game_status",return_value={"game_running":False})):
                    d._background_monitor(stop)
                self.assertEqual(app._mapping_status(info),"running")
            finally:
                gate.set()
                server.shutdown()
                server.server_close()


@unittest.skipUnless(DLL.exists(),"build PetitAudio first")
class FishingTests(unittest.TestCase):
    def test_simultaneous_a_and_rt_preserve_all_three_stages(self):
        for lag in (4,12,17,21,None):
            with self.subTest(lag=lag), harness() as h, tempfile.TemporaryDirectory() as root:
                d = h.daemon
                d._menu_running = True
                p = Pipeline(Path(root),enabled=FISH)
                d.feedback = p.svc
                d.manager.feedback_reader = lambda dev:p.reader
                active,peaks = [],[]
                for i in range(255):
                    if i == 5 or (lag is not None and i == 5+lag):
                        sample(h,scenery())
                    with patch("gamepad.feedback_service.time.perf_counter",return_value=h.now+.01):
                        h.step(pressed=a if 5<=i<12 else frozenset(),
                               rt=.95 if 5<=i<30 or 185<=i<239 else 0, dt=.01)
                        if d._tool_active and i<100:
                            active.append(i)
                        # Game audio follows the delivered release. For slow
                        # captures the old fixed cue could precede release.
                        offset = max(0, (lag if lag is not None else 24) - 12)
                        p.svc.audio.pcm = SOUNDS.get(i-offset if i < 120 else i,SILENCE)
                        p.svc._tick(h.now)
                        out = p.svc.writer.desired[1]
                        peaks.append(max(out.direct_motors or (out.left,out.right)))
                self.assertEqual(len(active),26)
                self.assertEqual(h.user32.mouse_left_downs(),2)
                self.assertEqual(h.user32.mouse_left_ups(),2)
                for section in (peaks[:154],peaks[154:197],peaks[197:]):
                    self.assertGreater(max(section),0)

