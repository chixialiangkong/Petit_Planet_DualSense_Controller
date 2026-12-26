"""End-to-end dialogue input and local service recovery, without physical input."""
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from gamepad import __main__ as app
from gamepad.daemon import Hub
from gamepad.engine import ConfigStore, EngineConfig
from gamepad.menu_detection import detect_dialog
from gamepad.model import Button
from gamepad.sink import VK
from gamepad.ui import serve
from test_xbox_chat_regression import _Harness


def image_for_dialog(rows):
    image = Image.new("RGB", (550, 344), (70, 136, 177))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((140, 250, 410, 338), radius=25, fill=(236, 234, 212))
    if not rows:
        draw.polygon(((271, 334), (279, 334), (275, 339)), fill=(244, 221, 114))
    for i in range(rows):
        y = 187 + 25*i
        draw.rounded_rectangle((367, y, 444, y+19), radius=8, fill=(53, 46, 42))
        draw.rectangle((380, y+7, 423, y+11), fill=(174, 162, 125))
    return image


class DialogRecovery(unittest.TestCase):
    def test_upgrade_and_opt_out(self):
        with tempfile.TemporaryDirectory() as root:
            store = ConfigStore(Path(root)/"config.json")
            store.path.write_text('{"menu_navigation":false,"look_sensitivity":1.2}')
            cfg = store.load(EngineConfig())
            self.assertTrue(cfg.dialog_navigation)
            self.assertFalse(cfg.menu_navigation)
            self.assertAlmostEqual(cfg.look_sensitivity, 1.2)
            cfg.update({"dialog_navigation": False, "menu_navigation": True})
            store.save(cfg)
            loaded = store.load(EngineConfig())
            self.assertFalse(loaded.dialog_navigation)
            self.assertTrue(loaded.menu_navigation)

    def test_pale_scenery_does_not_consume_input(self):
        self.assertIsNone(detect_dialog(Image.new("RGB", (550, 344), (236, 234, 212))))

    def test_default_a_continue_single_and_multiple_choices(self):
        bounds = (0, 0, 1100, 688)
        a = frozenset({Button.SOUTH})
        for rows in (0, 1, 2):
            with (self.subTest(rows=rows), tempfile.TemporaryDirectory() as root,
                  _Harness(Path(root), name="BETOP Kunpeng 20") as h,
                  patch("gamepad.menu_navigation.foreground_game_client", return_value=bounds),
                  patch("gamepad.daemon.foreground_game_client", return_value=bounds),
                  patch("PIL.ImageGrab.grab", return_value=image_for_dialog(rows))):
                self.assertTrue(h.daemon.engine.config.dialog_navigation)
                self.assertFalse(h.daemon.engine.config.menu_navigation)
                capture = h.daemon.menu_capture
                capture.sample(True, bags=False)
                h.now += .12
                capture.sample(True, bags=False)
                self.assertIsNotNone(capture.latest)
                h.step(pressed=a)
                self.assertEqual(h.user32.mouse_left_downs(), 0)
                h.now += .12
                capture.sample(True, bags=False)
                h.step(pressed=a)
                for _ in range(12):
                    h.step(pressed=a)
                self.assertEqual(h.user32.mouse_left_downs(), 1)
                self.assertEqual(h.user32.mouse_left_ups(), 1)
                capture.sample(False)
                h.step(pressed=a, dt=.25)
                self.assertNotIn(VK["F"], h.user32.key_downs())
                self.assertNotIn(VK["SPACE"], h.user32.key_downs())
                h.step()
                h.step(pressed=a)
                self.assertIn(VK["F"], h.user32.key_downs())
                self.assertIn(VK["SPACE"], h.user32.key_downs())
                self.assertEqual(h.user32.mouse_left_downs(), 1)
                h.advance_idle()
                h.step(rt=.85)
                h.advance_idle(20)
                self.assertEqual(h.user32.mouse_left_downs(), 2)
                self.assertEqual(h.user32.mouse_left_ups(), 2)

    def test_held_interaction_and_changed_target_never_click(self):
        bounds = (0, 0, 1100, 688)
        a = frozenset({Button.SOUTH})
        with (tempfile.TemporaryDirectory() as root, _Harness(Path(root)) as h,
              patch("gamepad.menu_navigation.foreground_game_client", return_value=bounds),
              patch("gamepad.daemon.foreground_game_client", return_value=bounds),
              patch("PIL.ImageGrab.grab", return_value=image_for_dialog(0)) as grab):
            h.step(pressed=a)
            for _ in range(4):
                h.now += .12
                h.daemon.menu_capture.sample(True, bags=False)
                h.step(pressed=a)
            h.step()
            h.step(pressed=a)
            grab.return_value = image_for_dialog(2)
            for _ in range(4):
                h.now += .12
                h.daemon.menu_capture.sample(True, bags=False)
                h.step()
            self.assertEqual(h.user32.mouse_left_downs(), 0)


class ServiceRestart(unittest.TestCase):
    def server(self):
        hub = Hub()
        server = serve(hub, 0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return hub, server.server_address[1]

    def test_lookup_only_shares_discovery_with_local_workbenches(self):
        hub, port = self.server()
        origin = "http://127.0.0.1:8765"
        with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as client:
            for endpoint, source, expected in (("discover", origin, origin), ("state", origin, None),
                                                ("discover", "https://example.com", None)):
                client.request("GET", "/api/"+endpoint, headers={"Origin":source})
                response = client.getresponse()
                self.assertEqual(response.getheader("Access-Control-Allow-Origin"), expected)
                data = json.loads(response.read())
                if endpoint == "discover":
                    self.assertEqual(data["port"], port)
                    self.assertNotIn("config", data)

    def test_health_alone_and_stale_mapping_cannot_be_reused(self):
        hub, port = self.server()
        with patch.object(hub, "snapshot", return_value={"enabled": None}):
            self.assertFalse(app._probe_petitpad(port))
        hub.last_tick = time.monotonic() - 20
        self.assertFalse(app._probe_petitpad(port))
        hub.last_tick = time.monotonic()
        self.assertTrue(app._probe_petitpad(port))
        hub.request_shutdown()
        self.assertFalse(app._probe_petitpad(port))

    def test_reopen_waits_for_exit_and_lock(self):
        info = {"pid": 123, "port": 8765}
        lock = Mock()
        lock.acquire.side_effect = [False, False, True]
        with (patch.object(app, "read_instance_info", return_value=info),
              patch.object(app, "_find_running_petitpad_port", return_value=None),
              patch.object(app, "request_tray_exit", return_value=True) as request,
              patch.object(app, "_log_startup_note"), patch.object(app.time, "sleep")):
            self.assertTrue(app._reuse_or_recover(lock, 8765, interactive=True))
            request.assert_called_once_with(123)
            self.assertEqual(lock.acquire.call_count, 3)

    def test_replacement_or_other_owner_never_forced(self):
        lock = Mock()
        lock.acquire.return_value = False
        with (patch.object(app, "read_instance_info", return_value={"pid": 456, "port": 8765}),
              patch.object(app, "request_tray_exit") as request):
            self.assertFalse(app._recover_instance(lock, {"pid":123,"port":8765}))
            request.assert_not_called()

    def test_second_probe_recovers_transient_without_exit(self):
        with (patch.object(app, "read_instance_info", return_value={"pid":123,"port":8766}),
              patch.object(app, "_find_running_petitpad_port", side_effect=[None, 8766]),
              patch.object(app, "_LAST_PROBE_BUILD", app.build_fingerprint()),
              patch.object(app, "_open_app_window") as opened,
              patch.object(app, "request_tray_exit") as request, patch.object(app.time, "sleep")):
            self.assertIsNone(app._reuse_or_recover(Mock(), 8765, interactive=True))
            request.assert_not_called()
            opened.assert_called_once_with("http://127.0.0.1:8766/")
