"""Reproductions from the 2.0.8 review, using only isolated input and HTTP endpoints."""
from contextlib import contextmanager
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
from gamepad.instance_lock import workbench_routes
from gamepad.menu_detection import detect_dialog
from gamepad.menu_selection import MenuFrame, MenuLayout
from gamepad.model import Button, Reading, Device, Kind
from gamepad.sink import VK
from gamepad.ui import serve
from test_entry_and_switch_rumble import make_reader
from test_v207_pipeline import BASS, DLL, FISH, HIT, Pipeline, SILENCE, SOUNDS
from test_v208_dialog_recovery import image_for_dialog
from test_xbox_chat_regression import _Harness

bounds = (0, 0, 1100, 688)
a = frozenset({Button.SOUTH})


@contextmanager
def harness():
    with (tempfile.TemporaryDirectory() as root, _Harness(Path(root), name='BETOP Kunpeng 20') as h,
          patch('gamepad.daemon.foreground_game_client', return_value=bounds),
          patch('gamepad.menu_navigation.foreground_game_client', return_value=bounds)):
        yield h


def frame(h, rows=2):
    layout = detect_dialog(image_for_dialog(rows))
    h.daemon.menu_capture.latest = MenuFrame(bounds, (550, 344), layout, h.now)


def tick(p, actions=(), mag=0, menu=False, pcm=SILENCE):
    p.now += .01
    svc = p.svc
    svc.audio.pcm = pcm
    game = dict(game_running=True, game_pid=123, foreground=True)
    with patch("gamepad.feedback_service.time.perf_counter", return_value=p.now):
        svc.publish(p.reader, game, frozenset(actions), mag > 0, False, menu, move_mag=mag)
        svc._tick(p.now)
    out = svc.writer.desired[1]
    return max(out.direct_motors or (out.left, out.right))


class DialogEdges(unittest.TestCase):
    def test_first_capture_confirm_requires_same_target(self):
        for rows in (0, 1, 2):
            with harness() as h, patch('PIL.ImageGrab.grab', return_value=image_for_dialog(2)) as grab:
                cap = h.daemon.menu_capture
                cap.sample(True, bags=False)
                h.step(pressed=a)
                self.assertEqual(h.user32.mouse_left_downs(), 0)
                h.now += .12
                grab.return_value = image_for_dialog(rows)
                cap.sample(True, bags=False)
                h.advance_idle()
                self.assertEqual(h.user32.mouse_left_downs(), int(rows == 2))
                self.assertNotIn(VK['F'], h.user32.key_downs())
                self.assertNotIn(VK['SPACE'], h.user32.key_downs())

    def test_hold_started_during_exit_needs_release(self):
        for press in (dict(rt=.9), dict(pressed=a)):
            with harness() as h:
                frame(h)
                h.step()
                h.daemon.menu_capture.latest = None
                for _ in range(36):
                    h.step(**press)
                self.assertFalse(h.daemon._menu_consuming)
                self.assertEqual(h.user32.mouse_left_downs(), 0)
                self.assertNotIn(VK['F'], h.user32.key_downs())
                self.assertNotIn(VK['SPACE'], h.user32.key_downs())
                h.advance_idle()
                h.step(pressed=a, ly=1)
                h.advance_idle(20)
                h.step(rt=.9)
                h.advance_idle(20)
                self.assertTrue({VK['W'], VK['F'], VK['SPACE']} <= set(h.user32.key_downs()))
                self.assertEqual(h.user32.mouse_left_downs(), 1)
                self.assertEqual(h.user32.mouse_left_ups(), 1)

    def test_scenery_and_square_label_are_not_choices(self):
        for bubble in (False, True):
            image = Image.new('RGB',(550,344),(235,229,210))
            draw = ImageDraw.Draw(image)
            if bubble:
                draw.rectangle((0,0,549,343),fill=(70,136,177))
                draw.rounded_rectangle((140,250,410,338),radius=25,fill=(236,234,212))
            draw.rectangle((350,170,427,189),fill=(58,49,40))
            draw.rectangle((365,177,397,181),fill=(228,222,204))
            self.assertIsNone(detect_dialog(image))
        for factor in (.90,1.08):
            self.assertTrue(detect_dialog(image_for_dialog(0).point(lambda value: value*factor)).rows)

    def test_bag_failures_and_age_each_release_movement(self):
        with (harness() as h, patch('PIL.ImageGrab.grab', return_value=image_for_dialog(1)) as grab,
              patch('gamepad.menu_navigation.detect_layout',return_value=MenuLayout('bag',(((410,90),),)))):
            h.daemon.engine.config.menu_navigation = True
            cap = h.daemon.menu_capture
            cap.sample(True)
            old = cap.bag_seen
            h.step()
            self.assertTrue(h.daemon._menu_consuming)
            grab.side_effect = OSError()
            for _ in range(2):
                cap.sample(True)
                h.step(dt=.12)
            self.assertIsNone(cap.bag_seen)
            h.step(ly=1,dt=.25)
            self.assertFalse(h.daemon._menu_consuming)
            cap.bag_seen = old
            h.now += 300
            h.step(ly=1)
            self.assertFalse(h.daemon._menu_consuming)
            self.assertIn(VK['W'], h.user32.key_downs())

    def test_physical_mouse_exit_does_not_reinterpret_held_a(self):
        with harness() as h:
            h.step(pressed=frozenset({Button.R3}))
            h.step()
            self.assertTrue(h.daemon._mouse_mode)
            h.step(pressed=a)
            h.daemon.input_mode.note_raw_kbm_event(is_hardware=True,kind='mouse',dx=25)
            for _ in range(24):
                h.step(pressed=a)
            self.assertFalse(h.daemon._mouse_mode)
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertNotIn(VK['F'], h.user32.key_downs())
            self.assertNotIn(VK['SPACE'], h.user32.key_downs())
            h.step()
            h.step(pressed=a)
            self.assertIn(VK['SPACE'], h.user32.key_downs())

    def test_fast_navigation_and_confirm(self):
        with harness() as h:
            frame(h)
            h.step()
            h.step(pressed=a)
            h.now += .1
            frame(h)
            h.step()
            first = h.user32.cursor_positions[-1]
            self.assertEqual(h.user32.mouse_left_downs(),1)
            h.step(pressed=a | {Button.DPAD_UP})
            h.now += .12
            frame(h)
            # A skipped input interval may delay the first button-up. Allow
            # the next press its required gap and verify both full pulses.
            h.advance_idle(18)
            self.assertEqual(h.user32.mouse_left_ups(),2)
            self.assertEqual(h.user32.mouse_left_downs(),2)
            self.assertLess(h.user32.cursor_positions[-1][1],first[1])


class Recovery(unittest.TestCase):
    def test_streaming_reader_missing_first_frame_or_blocked(self):
        for packet in (None,0xff,0x30):
            reader = make_reader(0x2009)
            reader._opened_at = 100
            if packet is not None:
                reader._handle_frame(bytes([packet])+bytes(63))
            reader._last_valid_at = 110 if packet == 0x30 else 0
            reader._last_packet_at = 110 if packet else 0
            reader._read_heartbeat = 110 if packet == 0x30 else 199
            reader.read_timeouts = 1 if packet == 0x30 else 500
            self.assertFalse(reader.input_stalled(101))
            self.assertTrue(reader.input_stalled(200))

    def test_manual_selection_requires_invalid_data_and_active_alternative(self):
        with harness() as h:
            h.daemon.devices.append(Device(index=1,kind=Kind.XBOX,name='Working',transport='xinput'))
            h.daemon.select_device(h.device.device_id)
            valid, active = True, True
            h.daemon.manager.read = lambda dev: Reading(connected=True,data_ok=bool(dev.index or valid),
                pressed=a if dev.index and active else frozenset())
            for valid, active, expected in ((True,True,0),(False,False,0),(False,True,1)):
                for _ in range(22):
                    h.step(dt=.1)
                self.assertEqual(h.daemon._device().index,expected)

    def test_slow_state_and_stalled_mapping(self):
        hub = Hub()
        server = serve(hub,0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_port
        original = hub.snapshot
        with patch.object(hub,'snapshot',side_effect=lambda: (time.sleep(.85),original())[1]):
            self.assertTrue(app._probe_petitpad(port))
        hub.last_tick = time.monotonic()-9
        for path, status in [('health',200),('state',503),('discover',503)]:
            conn = HTTPConnection('127.0.0.1',port,timeout=2)
            self.addCleanup(conn.close)
            conn.request('GET','/api/'+path)
            response = conn.getresponse()
            self.assertEqual(response.status,status)
            if path=='health':
                self.assertEqual(json.loads(response.read())['mapping'],'stalled')
        hub.last_tick = time.monotonic()
        self.assertTrue(app._probe_petitpad(port))

    def test_only_requested_shutdown_can_use_bounded_fallback(self):
        hub, finished = Mock(), Mock()
        finished.wait.side_effect = [False,False]
        with (patch.object(app.sys,'frozen',True,create=True), patch.object(app.os,'_exit') as finish,
              patch.object(app,'_log_startup_note'),patch.object(app.threading,'Thread') as worker):
            app._watch_shutdown(hub,finished)
            hub.stop_event.wait.assert_called_once()
            for call in worker.call_args_list:
                call.kwargs['target']()
            hub.owner.feedback.stop.assert_called_once_with(emergency=True)
            hub.owner.sink.release_all_bounded.assert_called_once()
            finish.assert_called_once_with(1)

    def test_waits_beyond_six_seconds_for_old_lock(self):
        info = dict(pid=123,port=8765)
        lock = Mock()
        lock.acquire.side_effect = [False]*120+[True]
        with (patch.object(app,'read_instance_info',return_value=info),
              patch.object(app,'request_tray_exit',return_value=True),
              patch.object(app,'_log_startup_note'),patch.object(app.time,'sleep')):
            self.assertTrue(app._recover_instance(lock,info))

    def test_port_history_includes_previous_ephemeral_port(self):
        with tempfile.TemporaryDirectory() as root:
            key,_ = workbench_routes(57271,Path(root))
            self.assertEqual(workbench_routes(8766,Path(root)),(key,[8766,57271]))

    @unittest.skipUnless(DLL.exists(), 'build PetitAudio first')
    def test_short_menu_does_not_cancel_fishing_via_publish(self):
        for length in (0,21,26,55):
            with tempfile.TemporaryDirectory() as root:
                p = Pipeline(Path(root),enabled=FISH)
                values = [tick(p,('use_tool',) if 5<=i<40 or 185<=i<239 else (),
                          menu=100<=i<100+length,pcm=SOUNDS.get(i,SILENCE)) for i in range(255)]
                self.assertEqual(max(values[154:197])>0,length<45)
                self.assertEqual(max(values[197:])>0,length<45)


    @unittest.skipUnless(DLL.exists(), 'build PetitAudio first')
    def test_movement_muted_immediately_and_resumes_in_all_modes(self):
        for mode in ('controller', 'mixed', 'smart', 'audio'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as root:
                p = Pipeline(Path(root), mode)
                for menu in (False, True, False):
                    peaks = [tick(p, mag=.82, menu=menu, pcm=HIT if i % 40 == 25 else BASS)
                             for i in range(100)]
                    self.assertEqual(max(peaks) > 0, not menu)

    def test_declining_recovery_keeps_healthy_mapper(self):
        info = dict(pid=123, port=8766, build_id='exe-test')
        with (patch.object(app, 'read_instance_info', return_value=info),
              patch.object(app, '_find_running_petitpad_port', return_value=None),
              patch.object(app, '_mapping_status', return_value='running'),
              patch.object(app, '_probe_petitpad', return_value=False),
              patch.object(app.ctypes.windll.user32, 'MessageBoxW', return_value=7),
              patch.object(app, 'request_tray_exit') as request,
              patch.object(app, '_open_app_window') as opened, patch.object(app.time, 'sleep')):
            self.assertIsNone(app._reuse_or_recover(Mock(), 8766, interactive=True))
            request.assert_not_called()
            opened.assert_called_once_with('http://127.0.0.1:8766/')
