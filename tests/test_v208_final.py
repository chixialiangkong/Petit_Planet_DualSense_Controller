"""Regression tests for the second 2.0.8 build. No system input or real devices."""
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw
from gamepad import __main__ as app
from gamepad.daemon import Hub, _MonitorCall
from gamepad.menu_detection import detect_dialog
from gamepad.model import Button, Device, Kind, Reading
from gamepad.sink import VK
from gamepad.ui import serve
from test_entry_and_switch_rumble import make_reader
from test_jump_vault import VAULT, sweep_frames, QUIET, landing_frame
from test_v207_pipeline import DLL, FISH, Pipeline, SILENCE, SOUNDS
from test_v208_dialog_recovery import image_for_dialog
from test_v209_stability import a, harness, tick


def sample(h, image):
    with patch("PIL.ImageGrab.grab", return_value=image):
        h.daemon.menu_capture.sample(True, bags=False)


class DialogTests(unittest.TestCase):
    def test_first_sample_and_trigger_races(self):
        for mode, expected in (("early", 1), ("both", 1), ("rt", 0), ("first_double", 2),
                               ("stable_triple", 3), ("held", 1)):
            with self.subTest(mode=mode), harness() as h:
                picture = image_for_dialog(2)
                if mode == "early":
                    h.step(pressed=a)
                sample(h, picture)
                if mode == "stable_triple":
                    h.now += .12
                    sample(h, picture)
                    h.step()
                for i in range(80):
                    if i and i % 15 == 0:
                        sample(h, picture)
                    presses = {"early": (), "rt": (), "held": range(35),
                               "stable_triple": (0, 6, 12), "first_double": (0, 10)}
                    h.step(pressed=a if i in presses.get(mode, (0,)) else frozenset(),
                           rt=.92 if i < 24 and mode in ("both", "rt") else 0)
                self.assertEqual(h.user32.mouse_left_downs(), expected)
                self.assertEqual(h.user32.mouse_left_ups(), expected)
                self.assertFalse(set(h.user32.key_downs()) & {VK["F"], VK["SPACE"]})

    def test_first_sample_exploration_and_no_capture_timeout(self):
        for captured in (True, False):
            with harness() as h:
                h.daemon._menu_running = True
                h.step(pressed=a, ly=1)
                if captured:
                    sample(h, Image.new("RGB", (550, 344), "green"))
                h.advance_idle(20)
                self.assertTrue({VK["W"], VK["F"], VK["SPACE"]} <= set(h.user32.key_downs()))
                self.assertEqual(h.user32.mouse_left_downs(), 0)
                for _ in range(20):
                    h.step(rt=.92)
                h.advance_idle(25)
                self.assertEqual(h.user32.mouse_left_downs(), 1)
                self.assertEqual(h.user32.mouse_left_ups(), 1)

    def test_a_during_tool_hold_never_interrupts_the_pulse(self):
        with harness() as h:
            h.daemon._menu_running = True
            h.step()
            for i in range(40):
                h.step(rt=.95, pressed=a if i == 14 else frozenset())
            h.advance_idle(25)
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertEqual(h.user32.mouse_left_ups(), 1)

    def test_new_lettering_cancels_old_target(self):
        with harness() as h:
            original = image_for_dialog(2)
            sample(h, original)
            h.now += .12
            sample(h, original)
            h.step(pressed=a)
            draw = ImageDraw.Draw(original)
            for y in (187, 212):
                draw.rectangle((380, y+7, 423, y+11), fill=(53, 46, 42))
                for x in (380, 392, 403):
                    draw.rectangle((x, y+5, x+6, y+14), fill=(174, 162, 125))
            for _ in range(3):
                h.now += .12
                sample(h, original)
                h.step()
            self.assertEqual(h.user32.mouse_left_downs(), 0)

    def test_rectangular_scenery_with_rounded_label(self):
        picture = Image.new("RGB", (550, 344), (61, 170, 130))
        draw = ImageDraw.Draw(picture)
        draw.rectangle((155, 257, 396, 332), fill=(235, 229, 210))
        draw.rounded_rectangle((350, 170, 427, 189), radius=8, fill=(58, 49, 40))
        draw.rectangle((365, 177, 397, 181), fill=(228, 222, 204))
        self.assertIsNone(detect_dialog(picture))

    def test_a_waits_for_continue_marker_without_jumping(self):
        with harness() as h:
            empty = image_for_dialog(0)
            ImageDraw.Draw(empty).rectangle((271,334,279,339), fill=(236,234,212))
            sample(h, empty)
            h.step(pressed=a)
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            for _ in range(2):
                h.now += .12
                sample(h, image_for_dialog(0))
                h.step()
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertNotIn(VK["SPACE"], h.user32.key_downs())

    def test_r3_before_dialog_does_not_trap_exploration(self):
        with harness() as h:
            h.step(pressed=frozenset({Button.R3}))
            h.step()
            self.assertTrue(h.daemon._mouse_mode)
            for _ in range(2):
                h.now += .12
                sample(h, image_for_dialog(1))
                h.step()
            h.daemon.menu_capture.sample(False)
            h.advance_idle(30)
            h.step(ly=1, pressed=a)
            self.assertFalse(h.daemon._mouse_mode)
            self.assertTrue({VK["W"], VK["F"], VK["SPACE"]} <= set(h.user32.key_downs()))


class DeviceTests(unittest.TestCase):
    def test_zero_frame_malformed_switch_prefix(self):
        r = make_reader(0x2009, bluetooth=True, length=49)
        r._opened_at = time.monotonic()-90
        r._handle_frame(bytes([0x3f]))
        r.read_timeouts = 500
        self.assertFalse(r.read().data_ok)
        self.assertTrue(r.input_stalled(time.monotonic()))

    def test_manual_takeover_requires_nonstale_input_and_ignores_isolated_neutral(self):
        with harness() as h:
            d = h.daemon
            d.devices.append(Device(index=1, kind=Kind.SWITCH, name="Pro", transport="hid-bt"))
            d.select_device(h.device.device_id)
            def read(dev):
                if dev.index:
                    return Reading(connected=True, pressed=a, stale_motion=stale, left_y=1)
                return Reading(connected=True, data_ok=i % 14 == 0)
            d.manager.read = read
            stale = True
            for i in range(60):
                h.step(dt=.1)
            self.assertEqual(d._device().index, 0)
            self.assertFalse(h.user32.key_downs())
            stale = False
            h.step(dt=.1)
            self.assertEqual(d._device().index, 1)

    def test_slow_hid_enumeration_still_applies_xinput_scan(self):
        with harness() as h:
            stop, release = threading.Event(), threading.Event()
            seen = []
            def scan(*, pads):
                seen.append(pads)
                return [h.device]
            h.daemon.manager.scan = scan
            try:
                with (patch("gamepad.daemon.list_hid_pads", side_effect=lambda: release.wait(2)),
                      patch("gamepad.daemon.game_status", side_effect=lambda: stop.set()),
                      patch("gamepad.daemon.other_petitpad_count", return_value=0),
                      patch("gamepad.daemon._log_runtime_error")):
                    h.daemon._background_monitor(stop)
                self.assertEqual(seen, [[]])
                self.assertTrue(h.daemon.hub.snapshot()["hid_scan_delayed"])
            finally:
                release.set()

    def test_driver_stall_does_not_spawn_unbounded_workers(self):
        call = _MonitorCall()
        release = threading.Event()
        fn = Mock(side_effect=lambda: release.wait(2))
        try:
            for _ in range(3):
                with self.assertRaises(TimeoutError):
                    call.poll(fn, .015)
        finally:
            release.set()
        self.assertTrue(call.poll(fn, 1))
        fn.assert_called_once()


class RecoveryTests(unittest.TestCase):
    def server(self):
        hub = Hub()
        server = serve(hub, 0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return hub, server.server_port

    def test_hung_startup_and_scan_are_distinct(self):
        hub, port = self.server()
        info = dict(port=port, build_id=hub.snapshot()["build_id"])
        hub.starting_at = time.monotonic()-17
        self.assertFalse(app._probe_petitpad(port))
        self.assertEqual(app._mapping_status(info), "stalled")
        hub.last_tick = time.monotonic()
        hub.scan_started = time.monotonic()-18
        self.assertEqual(app._mapping_status(info), "scan_stalled")
        hub.scan_started = None
        self.assertTrue(app._probe_petitpad(port))

    def test_tray_missing_only_matching_local_instance_can_exit(self):
        hub, port = self.server()
        info = dict(port=port, pid=os.getpid(), build_id=hub.snapshot()["build_id"])
        with patch.object(app, "read_instance_info", return_value=info):
            self.assertFalse(app._request_local_exit(dict(info, pid=info["pid"]+1)))
            self.assertFalse(hub.stop_event.is_set())
            self.assertTrue(app._request_local_exit(info))
            self.assertTrue(hub.stop_event.wait(1))

    def test_fresh_state_prevents_exit_on_health_timeout(self):
        hub, port = self.server()
        hub.publish(enabled=True)
        info = dict(port=port, pid=os.getpid(), build_id=hub.snapshot()["build_id"])
        with (patch.object(app, "read_instance_info", return_value=info),
              patch.object(app, "_find_running_petitpad_port", return_value=None),
              patch.object(app, "_mapping_status", return_value="unknown"),
              patch.object(app, "_open_app_window") as opened,
              patch.object(app, "request_tray_exit") as exit_tray):
            self.assertIsNone(app._reuse_or_recover(Mock(), port, interactive=True))
            opened.assert_called_once()
            exit_tray.assert_not_called()

    def test_ephemeral_port_discovery_is_read_only(self):
        with (tempfile.TemporaryDirectory() as folder,
              patch("gamepad.instance_lock.user_data_dir", return_value=Path(folder)),
              patch.object(app.sys, "frozen", True, create=True)):
            old = serve(Hub(), 0)
            known = old.discovery_ports
            old_port = old.server_port
            old.shutdown()
            old.server_close()
            hub = Hub()
            new = serve(hub, 0)
            self.addCleanup(new.server_close)
            self.addCleanup(new.shutdown)
            dest = new.discovery_server.server_port
            self.assertIn(dest, known)
            client = HTTPConnection("127.0.0.1", dest, timeout=2)
            self.addCleanup(client.close)
            client.request("GET", "/api/discover",
                           headers={"Origin": f"http://127.0.0.1:{old_port}"})
            response = client.getresponse()
            self.assertEqual(json.loads(response.read())["workbench_port"], new.server_port)
            self.assertEqual(response.getheader("Access-Control-Allow-Origin"),
                             f"http://127.0.0.1:{old_port}")
            client.request("POST", "/api/shutdown", b"{}")
            self.assertEqual(client.getresponse().status, 405)
            self.assertFalse(hub.stop_event.is_set())


@unittest.skipUnless(DLL.exists(), "build PetitAudio first")
class FeedbackTests(unittest.TestCase):
    def test_synthetic_fishing_through_menu_interruption(self):
        for start, length in [(45,3),(50,2),(100,26),(149,12),(160,25),(175,18),(188,1),(190,3),(190,20)]:
            with self.subTest(start=start, length=length), tempfile.TemporaryDirectory() as folder:
                p = Pipeline(Path(folder), enabled=FISH)
                peaks = []
                for i in range(255):
                    menu = start <= i < start+length
                    tool = (5 <= i < 40 or 185 <= i < 239) and not menu
                    peaks.append(tick(p, ("use_tool",) if tool else (), menu=menu,
                                      pcm=SOUNDS.get(i, SILENCE)))
                for part in (peaks[:154], peaks[154:197], peaks[197:]):
                    self.assertGreater(max(part), 0)

    def test_brief_menu_keeps_pending_takeoff_and_landing(self):
        for pause in (2,12,26):
            with self.subTest(pause=pause), tempfile.TemporaryDirectory() as folder:
                p = Pipeline(Path(folder))
                for i in range(45):
                    tick(p, VAULT if 5 <= i < 10 else (), menu=16 <= i < 16+pause)
                d = p.svc.detector
                events = [d.detect(t, frame, (), "audio", True) for t,frame in sweep_frames(100.46)]
                for i in range(8,20):
                    d.detect(100.46+.01*i, QUIET, (), "audio", True)
                events.append(d.detect(100.79, landing_frame(), (), "audio", True))
                self.assertEqual([event for event in events if event], ["JumpTakeoff", "Landing"])

