"""WinMM regression cases use synthetic JOYINFOEX and isolated configuration."""
import ctypes
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from gamepad.daemon import Daemon
from gamepad.devices import GamepadManager, WinMMBackend, JOYCAPSW, JOYINFOEX
from gamepad.diagnostics_export import build_diagnostic_text
from gamepad.engine import ConfigStore, Engine, EngineConfig
from gamepad.model import Device, Reading, Button, Kind
from gamepad.ui import serve


class WinMMTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "winmm-axes.json"
        self.dev = Device(0, Kind.XBOX, "Twin USB Joystick", vid=0x20BC, pid=0x5500, transport="winmm")
        self.caps = JOYCAPSW(wCaps=0x1f, szPname=self.dev.name)
        self.raw = JOYINFOEX(dwPOV=65535)
        for a in "XYZRUV":
            setattr(self.caps, f"w{a}max", 65535)
            setattr(self.raw, f"dw{a}pos", 32767)
        self.pad = WinMMBackend()
        self.pad.axes.load(self.path)
        self.pad.probe = lambda _: self.raw
        self.pad.caps = lambda _: self.caps

    def read(self, count=1):
        for _ in range(count):
            r = self.pad.read(0, device=self.dev)
        return r

    def configure(self, op, layout=None):
        self.pad.axes.update(0, self.pad.axes.sessions[0].token, op, layout)

    @unittest.skipUnless(sys.platform == "win32", "Windows ABI")
    def test_caps_matches_windows_sdk(self):
        self.assertEqual(ctypes.sizeof(JOYCAPSW), 728)
        self.assertEqual(JOYCAPSW.wCaps.offset, 128)

    def test_20bc_5500_original_no_caps_frame_no_movement(self):
        self.caps = None
        self.raw.dwUpos = self.raw.dwPOV = 0
        self.raw.dwButtons = 1
        engine = Engine(EngineConfig())
        for _ in range(120):
            reading = self.read()
            self.assertEqual(reading.pressed, {Button.SOUTH})
            cmd = engine.step(reading, 1/120)
            self.assertEqual((cmd.move_x, cmd.move_y, cmd.look_x, cmd.look_y), (0,0,0,0))
            self.assertEqual(reading.left_trigger, 0)
        self.assertEqual(reading.winmm_axes["options"], [])

    def test_missing_u_and_pov_flags_do_not_create_input(self):
        self.caps.wCaps = 2
        self.raw.dwPOV = self.raw.dwUpos = 0
        r = self.read(5)
        self.assertFalse(r.pressed)
        self.assertFalse(r.winmm_axes["rightReady"])
        self.caps.wCaps = 0x10
        self.assertIn(Button.DPAD_UP, self.read().pressed)
        self.assertNotIn("V", self.read().winmm_axes["ranges"])

    def test_20bc_5500_held_on_connection_and_reconnect(self):
        self.caps.wCaps = 3
        self.raw.dwRpos = self.raw.dwXpos = 0
        r = self.read(60)
        self.assertEqual((r.left_x,r.right_y,r.left_trigger), (0,0,0))
        self.raw.dwXpos = self.raw.dwRpos = 32767
        self.assertEqual(self.read(3).winmm_axes["pair"], "ZR")
        self.raw.dwRpos = 0
        self.raw.dwZpos = 65535
        r = self.read()
        self.assertEqual((r.right_x, r.right_y, r.left_trigger), (1,1,0))
        prev = self.raw
        self.raw = None
        self.assertFalse(self.read().connected)
        self.raw = prev
        self.assertEqual(self.read().right_y, 0)

    def test_managed_gap_requires_same_session_layout_and_short_interval(self):
        for case in ("single", "repeat", "late", "swap", "layout"):
            with self.subTest(case=case), patch("gamepad.winmm_axes.time.monotonic") as clock:
                self.dev.session_key = case
                self.caps.wCaps = 6
                clock.return_value = 10.
                self.raw.dwRpos = self.raw.dwYpos = 32767
                self.read(3)
                self.raw.dwRpos, self.raw.dwYpos = 65535, 7000
                self.assertEqual(self.read().right_x, 1)
                raw, self.raw = self.raw, None
                self.assertFalse(self.read(2 if case == "repeat" else 1).connected)
                self.raw = raw
                clock.return_value += .05 if case == "late" else .017
                if case == "swap":
                    self.dev.session_key = "new"
                if case == "layout":
                    self.caps.wCaps = 7
                resumed = self.read()
                self.assertEqual(resumed.right_x, 1 if case == "single" else 0)
                self.assertEqual(resumed.left_y > .5, case == "single")

    def test_unusable_or_out_of_range_axis_disarms(self):
        self.caps.wCaps = 6
        self.read(3)
        self.raw.dwUpos = 65536
        self.assertFalse(self.read().winmm_axes["rightReady"])
        self.raw.dwUpos = 0
        self.assertEqual(self.read().right_y, 0)
        self.caps.wUmax = 1
        self.assertFalse(self.read().winmm_axes["options"])

    def test_auto_and_manual_layouts(self):
        for mask, pair in [(6,"RU"),(3,"ZR"),(12,"UV"),(5,"ZU"),(10,"RV"),(9,"ZV")]:
            self.caps.wCaps = mask
            self.assertEqual(self.read(3).winmm_axes["pair"], pair)
            self.configure("layout", pair[::-1])
            self.read(3)
            setattr(self.raw,"dw"+pair[0]+"pos",65535)
            self.assertEqual(self.read().right_y,-1)
            setattr(self.raw,"dw"+pair[0]+"pos",32767)
            self.configure("layout","off")
            self.assertFalse(self.read(3).winmm_axes["rightReady"])
            with self.assertRaises(ValueError):
                self.configure("layout","ZZ")

    def test_disabled_zr_stick_does_not_become_trigger(self):
        self.caps.wCaps = 3
        self.read(3)
        self.configure("layout", "off")
        self.raw.dwZpos = 0
        self.read()
        self.raw.dwZpos = 65535
        self.assertEqual(self.read().left_trigger, 0)

    def test_manual_zr_then_off_keeps_z_out_of_trigger_after_reload(self):
        self.read(3)
        self.configure("layout", "ZR")
        self.configure("layout", "off")
        self.pad.axes.sessions.clear()
        self.pad.axes.load(self.path)
        self.raw.dwZpos = 0
        self.read()
        self.raw.dwZpos = 65535
        self.assertEqual(self.read().left_trigger, 0)

    def test_z_trigger_not_armed_until_released(self):
        self.caps.wCaps = 7
        self.raw.dwZpos = 65535
        self.assertEqual(self.read().left_trigger, 0)
        self.raw.dwZpos = 0
        self.read()
        self.raw.dwZpos = 65535
        self.assertEqual(self.read().left_trigger, 1)

    def test_stuck_right_edge_stops_until_neutral(self):
        self.read(3)
        self.raw.dwRpos = 16384
        self.raw.dwUpos = 0
        with patch("gamepad.winmm_axes.time.monotonic", side_effect=[10,14,15.1,21]):
            self.assertEqual(self.read().right_y, 1)
            self.assertEqual(self.read().right_y, 1)
            r = self.read()
            self.assertTrue(r.winmm_axes["frozen"])
            self.assertEqual((r.right_x, r.right_y), (0,0))
            self.assertEqual(self.read().right_y,0)
        self.raw.dwRpos = self.raw.dwUpos = 32767
        self.assertTrue(self.read(3).winmm_axes["rightReady"])
        self.raw.dwUpos = 65535
        self.assertEqual(self.read().right_y, -1)

    def test_continuous_moving_stick_not_frozen(self):
        self.read(3)
        self.raw.dwRpos = 65535
        with patch("gamepad.winmm_axes.time.monotonic", side_effect=range(20)):
            for n in range(20):
                self.raw.dwUpos = 20000 + n*1000
                self.assertEqual(self.read().right_x,1)

    def test_calibration_persists_and_isolated_by_slot(self):
        self.raw.dwUpos = 38000
        with patch("gamepad.winmm_axes.time.monotonic", side_effect=[i*.04 for i in range(12)]):
            self.read(11)
            self.configure("calibrate")
        other = WinMMBackend()
        other.axes.load(self.path)
        other.probe = self.pad.probe
        other.caps = self.pad.caps
        self.assertFalse(other.read(1,device=self.dev).winmm_axes["centers"])
        self.pad = other
        r = self.read(3)
        self.assertEqual(r.winmm_axes["centers"]["U"],38000)
        self.assertEqual(r.right_y,0)
        self.raw.dwUpos = 65535
        self.assertEqual(self.read().right_y,-1)
        self.configure("reset")
        self.assertEqual(json.loads(self.path.read_text()),{})

    def test_calibration_rejects_movement_endpoints_and_stale_tokens(self):
        for value in (38000,65535):
            with patch("gamepad.winmm_axes.time.monotonic", side_effect=[i*.04 for i in range(12)]):
                self.raw.dwUpos = value
                self.read(10)
                if value == 38000:
                    self.raw.dwUpos = 32767
                self.read()
                with self.assertRaises(ValueError):
                    self.configure("calibrate")
        with self.assertRaises(ValueError):
            self.pad.axes.update(0,"wrong","reset",None)
        self.assertFalse(self.path.exists())

    def test_paused_diagnostics_and_api(self):
        d = Daemon(config_store=ConfigStore(self.path.with_name("config.json")))
        d.manager = GamepadManager(xinput=Mock(),winmm=self.pad)
        d.devices = [self.dev]
        d._refresh_game_status = lambda _: {}
        d.sink = Mock(active=False,last_send_ok=True)
        d.sink.wheel_stats.return_value = {}
        d.set_enabled(False)
        d.step(1/120)
        d.sink.apply_actions.assert_not_called()
        state = d.hub.snapshot()
        diag = state["reading"]["winmm_axes"]
        report = build_diagnostic_text(state)
        self.assertIn("U 原始值 32767", report)
        self.assertNotIn(diag["token"], report)
        server = serve(d.hub,0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        conn = HTTPConnection(*server.server_address,timeout=3)
        self.addCleanup(conn.close)
        for token, status in [("wrong",400),(diag["token"],200)]:
            conn.request("POST","/api/winmm/axes",json.dumps(dict(
                token=token,device=self.dev.device_id,op="layout",layout="VU")),
                {"Content-Type":"application/json"})
            res = conn.getresponse()
            self.assertEqual(res.status,status)
            res.read()
        self.assertEqual(self.read().winmm_axes["pair"], "VU")

    def test_xinput_and_native_hid_skip_winmm(self):
        mgr = GamepadManager(xinput=Mock(),winmm=self.pad)
        sample = Reading(connected=True,right_x=1,right_y=1)
        mgr.xinput.read.return_value = sample
        self.assertIs(mgr.read(Device(0,Kind.XBOX,"Xbox")),sample)
        hid = Mock(connected=True,frames_received=1,transport="hid-usb",battery=80)
        hid.diag_snapshot.return_value = {}
        hid.read.return_value = sample
        mgr._hid_readers["unit"] = hid
        for kind in (Kind.PLAYSTATION, Kind.SWITCH):
            self.assertIs(mgr.read(Device(0,kind,"native",native_hid=True,path="unit")),sample)
        self.assertNotIn("winmm_axes", sample.as_dict())
        self.assertFalse(self.pad.axes.sessions)
