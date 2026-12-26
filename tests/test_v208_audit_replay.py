"""Replays of the bab78ae6f6 audit. No real game, controller, or desktop input."""
from http.client import HTTPConnection
from pathlib import Path
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from gamepad import __main__ as app
from gamepad.daemon import Hub
from gamepad.hid_native import NativeHidReader
from gamepad.instance_lock import workbench_routes
from gamepad.menu_detection import detect_dialog
from gamepad.menu_selection import same_layout
from gamepad.model import Button
from gamepad.sink import VK
from gamepad.ui import _discovery_path, serve
from test_v207_pipeline import DLL, FISH, Pipeline, SILENCE, SOUNDS
from test_v208_final import sample
from test_v208_dialog_recovery import image_for_dialog
from test_v209_stability import a, harness, tick


def scenery():
    return Image.new("RGB", (550, 344), (61, 170, 130))


class InputTests(unittest.TestCase):
    def test_empty_bubble_does_not_release_tool_or_cancel_jump(self):
        bubble = scenery()
        ImageDraw.Draw(bubble).rounded_rectangle((140,250,410,338), 25, fill=(236,234,212))
        for repeat in (False, True):
            with self.subTest(repeat=repeat), harness() as h:
                h.daemon._menu_running = True
                for i in range(140):
                    if i % 14 == 0:
                        sample(h, bubble if i == 28 or (repeat and i >= 28) else scenery())
                    h.step(pressed=a if 50 <= i < 61 else frozenset(), rt=.95 if 9 <= i < 95 else 0, ly=1)
                    if i < 95:
                        self.assertEqual(h.user32.mouse_left_ups(), 0)
                self.assertEqual(h.user32.mouse_left_downs(), 1)
                self.assertEqual(h.user32.mouse_left_ups(), 1)
                for key in ("F", "SPACE", "W"):
                    self.assertEqual(h.user32.key_downs().count(VK[key]), 1)

    def test_late_capture_with_recent_negative_and_concurrent_rt(self):
        for delay in (1, 4, 7, 10, 14):
            for trigger in (False, True):
                with self.subTest(delay=delay, trigger=trigger), harness() as h:
                    h.daemon._menu_running = True
                    h.step()
                    sample(h, scenery())
                    h.step(pressed=a, rt=.95 if trigger else 0)
                    for i in range(65):
                        if i >= delay and (i-delay) % 14 == 0:
                            sample(h, image_for_dialog(2))
                        h.step(rt=.95 if trigger and i < 18 else 0)
                    self.assertFalse(set(h.user32.key_downs()) & {VK["F"], VK["SPACE"]})
                    self.assertEqual((h.user32.mouse_left_downs(),h.user32.mouse_left_ups()), (1,1))
                    self.assertTrue(h.user32.cursor_positions)

    def test_confirm_when_tool_already_active(self):
        with harness() as h:
            h.daemon._menu_running = True
            for i in range(100):
                if i in (36,50,64,78,92):
                    sample(h, image_for_dialog(1))
                h.step(pressed=a if i == 30 else frozenset(), rt=.95 if i < 56 else 0)
            self.assertEqual(h.user32.mouse_left_downs(), 2)  # initial tool, one menu pulse
            self.assertEqual(h.user32.mouse_left_ups(), 2)
            self.assertEqual(len(h.user32.cursor_positions), 1)
            self.assertFalse(set(h.user32.key_downs()) & {VK["F"], VK["SPACE"]})

    def test_rapid_taps_and_no_capture(self):
        for delay in (4,6,9,14,None):
            with self.subTest(delay=delay), harness() as h:
                h.daemon._menu_running = True
                for i in range(50):
                    if i == delay:
                        sample(h, scenery())
                    h.step(pressed=a if i in (0,1,4,5) else frozenset())
                for key in ("F","SPACE"):
                    self.assertEqual(h.user32.key_downs().count(VK[key]), 2)
                    self.assertEqual(h.user32.key_ups().count(VK[key]), 2)
                self.assertEqual(h.user32.mouse_left_downs(), 0)

    def test_dialog_r3_cannot_latch_alt_or_disable_walk(self):
        with harness() as h:
            for i in range(55):
                if i % 14 == 0:
                    sample(h, image_for_dialog(2))
                h.step(pressed=frozenset({Button.R3}) if i == 24 else frozenset())
            sample(h, scenery())
            h.advance_idle(30)
            h.step(pressed=a, ly=1)
            h.advance_idle(24)
            self.assertFalse(h.daemon._mouse_mode)
            self.assertTrue({VK["W"],VK["F"],VK["SPACE"]} <= set(h.user32.key_downs()))
            self.assertEqual(h.user32.mouse_left_downs(), 0)

    def test_two_rectangular_labels_and_changed_suffix(self):
        image = scenery()
        draw = ImageDraw.Draw(image)
        draw.rectangle((155,257,396,332), fill=(235,229,210))
        for y in (170,198):
            draw.rectangle((350,y,427,y+19), fill=(58,49,40))
            draw.rectangle((365,y+7,397,y+11), fill=(228,222,204))
        self.assertIsNone(detect_dialog(image))
        before = image_for_dialog(2)
        for x in (374,387,405,433):
            after = before.copy()
            ImageDraw.Draw(after).rectangle((x,192,x+3,201), fill=(228,210,174))
            self.assertFalse(same_layout(detect_dialog(before),detect_dialog(after)))
            with harness() as h:
                for i in range(56):
                    if i % 14 == 0:
                        sample(h, before if i < 28 else after)
                    h.step(pressed=a if i == 23 else frozenset())
                self.assertEqual(h.user32.mouse_left_downs(),0)

    def test_focus_loss_discards_all_unresolved_actions(self):
        with harness() as h:
            h.daemon._menu_running = True
            h.step(pressed=a)
            h.step()
            h.step(pressed=a)
            h.user32.foreground_ok = False
            h.step()
            h.user32.foreground_ok = True
            h.advance_idle(50)
            self.assertFalse(set(h.user32.key_downs()) & {VK["F"], VK["SPACE"]})
            self.assertEqual(h.user32.mouse_left_downs(),0)


class MonitorTests(unittest.TestCase):
    def test_single_truncated_change_packet_expires_but_silence_keeps_hold(self):
        for bad in (0,1,2,3):
            with self.subTest(bad=bad), harness() as h:
                r = NativeHidReader("bt-test", 0x057e, 0x2009, "Pro Controller")
                r._writable = False
                r._thread, r._handle = Mock(), 1
                r.connected, r._opened_at = True, h.now
                r._handle_frame(bytes([0x3f, 0x40, 0, 8]) + b"\x00\x80"*4)
                for _ in range(bad):
                    h.now += .03
                    r._handle_frame(b"\x3f")
                h.now += 360
                r._read_heartbeat = h.now
                self.assertEqual(r.input_stalled(h.now), bool(bad))
                self.assertEqual(r.read().down(Button.L2), not bad)
                r._handle_frame(bytes([0x3f, 0, 0, 8]) + b"\x00\x80"*4)
                self.assertFalse(r.input_stalled(h.now))
                self.assertTrue(r.read().data_ok)
                r._handle = None

    def test_blocked_window_status_does_not_stop_enumeration(self):
        with harness() as h:
            stop = Mock()
            stop.is_set.side_effect = lambda: stop.wait.call_count >= 4
            gate = threading.Event()
            h.daemon.manager.scan = Mock(return_value=[h.device])
            try:
                with (patch('gamepad.daemon.game_status', side_effect=lambda: gate.wait(5)) as check,
                      patch('gamepad.daemon.other_petitpad_count', return_value=0),
                      patch('gamepad.daemon.RESCAN_INTERVAL', 0),
                      patch('gamepad.daemon.STATUS_INTERVAL', 0),
                      patch('gamepad.daemon.list_hid_pads', return_value=[])):
                    h.daemon._background_monitor(stop)
                self.assertEqual(h.daemon.manager.scan.call_count, 4)
                check.assert_called_once()
            finally:
                gate.set()

    def test_failed_scans_are_visible_and_empty_scan_is_recovery(self):
        with harness() as h:
            stop = Mock()
            stop.is_set.side_effect = lambda: stop.wait.call_count >= 18
            stop.wait.side_effect = lambda **kw: setattr(h, 'now', h.now+1.3)
            h.daemon.manager.scan = Mock(side_effect=OSError("driver"))
            hub = h.daemon.hub
            server = serve(hub,0)
            try:
                with (patch('gamepad.daemon.game_status', return_value={}),
                      patch('gamepad.daemon.other_petitpad_count', return_value=0),
                      patch('gamepad.daemon._log_runtime_error'),
                      patch('gamepad.daemon.list_hid_pads', return_value=[])):
                    h.daemon._background_monitor(stop)
                    hub.last_tick = h.now
                    info = dict(port=server.server_port, build_id=hub.snapshot()["build_id"])
                    self.assertEqual(hub.scan_failures,18)
                    self.assertEqual(app._mapping_status(info),"scan_stalled")
                    self.assertFalse(app._probe_petitpad(server.server_port))
                    stop.wait.reset_mock()
                    stop.is_set.side_effect = lambda: stop.wait.call_count >= 1
                    h.daemon.manager.scan = Mock(return_value=[])
                    h.daemon._background_monitor(stop)
                    self.assertEqual(hub.scan_failures,0)
                    self.assertTrue(app._probe_petitpad(server.server_port))
            finally:
                server.shutdown()
                server.server_close()


class RecoveryTests(unittest.TestCase):
    def test_missing_instance_json_uses_verified_live_record(self):
        with (tempfile.TemporaryDirectory() as root,
              patch("gamepad.instance_lock.user_data_dir", return_value=Path(root)),
              patch.object(app.sys,"frozen",True,create=True)):
            hub = Hub()
            server = serve(hub,0)
            try:
                hub.last_tick = time.monotonic()-9
                info = app._running_record()
                self.assertEqual(info["pid"],os.getpid())
                self.assertEqual(info["port"],server.server_port)
                self.assertEqual(app._mapping_status(info),"stalled")
                with patch.object(app,"last_workbench",return_value=("wrong",server.server_port)):
                    self.assertFalse(app._running_record())
                    self.assertFalse(app._request_local_exit(info))
                self.assertTrue(app._request_local_exit(info))
                self.assertTrue(hub.stop_event.wait(1))
            finally:
                server.shutdown()
                server.server_close()

    def test_rotated_out_origin_only_gets_matching_discovery(self):
        with (tempfile.TemporaryDirectory() as root,
              patch("gamepad.instance_lock.user_data_dir",return_value=Path(root)),
              patch.object(app.sys,"frozen",True,create=True)):
            server = serve(Hub(),0)
            try:
                port = next(p for p in range(42000,42100) if p not in server.discovery_ports)
                origin = f"http://127.0.0.1:{port}"
                route = _discovery_path(server.installation,origin)
                for listener in (server,server.discovery_server):
                    for url, expected in ((route,origin),("/api/discover",None),
                                          (route+"x",None),("/api/state",None)):
                        client = HTTPConnection("127.0.0.1", listener.server_port, timeout=2)
                        client.request("GET",url,headers={"Origin":origin})
                        reply = client.getresponse()
                        self.assertEqual(reply.getheader("Access-Control-Allow-Origin"),expected)
                        reply.read()
                        client.close()
            finally:
                server.shutdown()
                server.server_close()

    def test_old_workbench_survives_multiple_port_changes(self):
        with (tempfile.TemporaryDirectory() as root,
              patch("gamepad.instance_lock.user_data_dir",return_value=Path(root)),
              patch.object(app.sys,"frozen",True,create=True)):
            for port in range(41000,41015):
                workbench_routes(port)
            server = serve(Hub(),0)
            try:
                for listener in (server,server.discovery_server):
                    client = HTTPConnection("127.0.0.1", listener.server_port, timeout=2)
                    origin = "http://127.0.0.1:41000"
                    client.request("GET","/api/discover",headers={"Origin":origin})
                    reply = client.getresponse()
                    self.assertEqual(reply.getheader("Access-Control-Allow-Origin"),origin)
                    reply.read()
                    client.close()
            finally:
                server.shutdown()
                server.server_close()


@unittest.skipUnless(DLL.exists(), "build PetitAudio first")
class FishingTests(unittest.TestCase):
    def test_release_during_overlay(self):
        for physical in (True,False):
            with tempfile.TemporaryDirectory() as folder:
                p = Pipeline(Path(folder),enabled=FISH)
                values = []
                publish = p.svc.publish
                for i in range(255):
                    menu = 30 <= i < 50
                    tool = 5 <= i < 40 or 185 <= i < 239
                    actions = ("use_tool",) if tool and not menu else ()
                    if physical and menu:
                        with patch.object(p.svc,"publish",side_effect=lambda *a, **kw: publish(*a,**kw,physical_tool=tool)):
                            value = tick(p,actions,menu=menu,pcm=SOUNDS.get(i,SILENCE))
                    else:
                        value = tick(p,actions,menu=menu,pcm=SOUNDS.get(i,SILENCE))
                    if menu:
                        self.assertEqual(value,0)
                    values.append(value)
                for section in (values[:154],values[154:197],values[197:]):
                    self.assertGreater(max(section),0)

    def test_no_fake_release_from_masking_held_rt(self):
        with harness() as h:
            h.daemon.feedback = Mock()
            h.daemon.manager.feedback_reader = lambda device: object()
            for i in range(54):
                if i in (24,38,52):
                    sample(h, image_for_dialog(1))
                h.step(rt=.95 if i < 48 else 0)
                if i >= 39:
                    self.assertEqual(h.daemon.feedback.publish.call_args.kwargs["physical_tool"],i<48)

