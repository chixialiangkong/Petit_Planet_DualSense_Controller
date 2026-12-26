import ctypes
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from gamepad import switch2
from gamepad.devices import XInputFeedbackAdapter, _xinput_motor_scale, discover
from gamepad.feedback_config import Presets
from gamepad.feedback_device import Output, Writer
from gamepad.feedback_service import FeedbackService
from gamepad.hid_native import NativeHidReader, SWITCH_PRO_NEUTRAL_RUMBLE, parse_hid_report
from gamepad.model import Button, Kind
from gamepad.profiles import classify_detail


def make_reader(pid, *, bluetooth=False, length=64):
    reader = NativeHidReader("bth" if bluetooth else "usb", 0x057e, pid, "Pro",
                             input_len=64, output_len=length)
    reader._handle = 42
    reader.connected = True
    reader._write_raw = Mock(return_value=True)
    return reader


class EntryControllerTests(unittest.TestCase):
    def test_six_models_and_generic_xbox(self):
        for names in (("DuneFox", "飞智沙漠狐"), ("Direwolf 4", "冰原狼4"),
                      ("Vader-5S", "飞智黑武士 5s"), ("BTP-KP50C", "北通鲲鹏"),
                      ("Nova Lite 2", "Nova 2 Lite", "启明星2"), ("Super Nova", "超新星")):
            for raw in names:
                with self.subTest(name=raw):
                    kind, name, _, domestic = classify_detail(0x045e, 0x028e, raw)
                    self.assertTrue(domestic)
                    self.assertEqual(kind, Kind.XBOX)
                    self.assertTrue(XInputFeedbackAdapter(Mock(), 0, name).auto_boost)
        for vid, pid in ((0x37d7, 0x2414), (0x37d7, 0x2801), (0x20bc, 0x514a), (0x3537, 0x100f)):
            name = classify_detail(vid, pid, "Xbox 360 Controller")[1]
            self.assertTrue(XInputFeedbackAdapter(Mock(), 0, name).auto_boost)
        for name in ("Xbox Controller", "Flydigi Apex 5", "Vader 4", "Nova Lite"):
            self.assertFalse(XInputFeedbackAdapter(Mock(), 0, name).auto_boost)
        self.assertEqual(classify_detail(0x2f24, 0, "")[2], "盖世小鸡 GameSir")
        self.assertFalse(classify_detail(0x24c6, 0x5300, "Xbox")[3])

    def test_boost_curve_and_saved_override(self):
        for level in (0, .01, .45, .6):
            self.assertEqual(_xinput_motor_scale(level), _xinput_motor_scale(level, boost=True))
        self.assertGreater(_xinput_motor_scale(.06, boost=True), _xinput_motor_scale(.06))
        with tempfile.TemporaryDirectory() as tmp:
            preset = Presets(Path(tmp))
            with self.assertRaises(ValueError):
                preset.update({"xinputCurve": "unknown"})
            preset.update({"xinputCurve": "boost"})
            self.assertEqual(Presets(Path(tmp)).config["xinputCurve"], "boost")

    def test_real_service_auto_and_forced_curve(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = Mock(available=True)
            adapter = XInputFeedbackAdapter(backend, 3, "飞智沙漠狐")
            svc = FeedbackService(Presets(Path(tmp)), audio_factory=Mock(side_effect=OSError))
            svc.start()
            try:
                svc.publish(adapter, {}, (), False, False, False)
                speeds = []
                for curve in ("auto", "linear", "boost"):
                    svc.command("save", {"config": {"xinputCurve": curve}})
                    backend.set_motors.reset_mock()
                    svc.command("motorRight", {"strength": .14})
                    deadline = time.monotonic() + 1
                    while time.monotonic() < deadline:
                        hits = [c.args for c in backend.set_motors.call_args_list if c.args[2]]
                        if hits:
                            break
                        time.sleep(.005)
                    self.assertTrue(hits)
                    self.assertEqual(hits[0][:2], (3, 0))
                    speeds.append(hits[0][2])
                self.assertGreater(speeds[0], speeds[1])
                self.assertEqual(speeds[0], speeds[2])
            finally:
                svc.close()
            self.assertEqual(backend.set_motors.call_args.args, (3, 0, 0))


class NintendoTests(unittest.TestCase):
    def test_native_pads_not_consumed_by_an_unrelated_virtual_slot(self):
        backend = Mock()
        backend.state.side_effect = lambda index: object() if index == 0 else None
        backend.activity.return_value = 0
        devices = discover(backend, hid_pads=[
            dict(vid=0x057e, pid=pid, path=str(pid)) for pid in (0x2009, 0x2069)
        ])
        self.assertEqual([(d.native_hid, d.pid) for d in devices],
                         [(False, 0), (True, 0x2009), (True, 0x2069)])

    def test_switch_bt_learns_accepted_report_length_and_stops(self):
        reader = make_reader(0x2009, bluetooth=True)
        reader._write_raw.side_effect = lambda handle, packet: len(packet) == 49
        reader._init_device(42)
        reader._handle_frame(b"\x30" + bytes(63))  # 真实输入报告是启震前提
        self.assertTrue(reader.switch_feedback_ready)
        self.assertNotIn("80-02", reader.handshake_results)
        reader._write_raw.reset_mock()
        self.assertTrue(reader.write_output(Output(.22, 0)))
        self.assertTrue(reader.clear_feedback())
        hit, stop = [call.args[1] for call in reader._write_raw.call_args_list]
        self.assertEqual(len(hit), 49)
        self.assertNotEqual(hit[2:6], SWITCH_PRO_NEUTRAL_RUMBLE)
        self.assertEqual(hit[6:10], SWITCH_PRO_NEUTRAL_RUMBLE)
        self.assertEqual(stop[2:10], SWITCH_PRO_NEUTRAL_RUMBLE * 2)

    def test_switch2_requires_winusb_and_real_input(self):
        reader = make_reader(0x2069)
        reader._init_device(42)
        reader._write_raw.assert_not_called()
        self.assertFalse(reader.switch_feedback_ready)
        reader._handle_frame(b"\x09" + bytes(63))
        self.assertFalse(reader.write_output(Output(.12)))
        reader.handshake_results["winusb"] = True
        self.assertEqual(reader.feedback_kind, "switch2_pro")
        self.assertTrue(reader.write_output(Output(0., .31)))
        self.assertTrue(reader.clear_feedback())
        hit, stop = [call.args[1] for call in reader._write_raw.call_args_list]
        self.assertEqual(hit[0], 2)
        self.assertEqual(len(hit), 64)
        self.assertEqual(hit[2:7], stop[2:7])
        self.assertNotEqual(hit[18:23], stop[18:23])
        self.assertEqual(stop, switch2.rumble_packet(0., 0., 1))
        self.assertEqual(stop[2:7], bytes.fromhex("87 01 20 11 00"))
        self.assertEqual(switch2.rumble_packet(1., 0., 16), switch2.rumble_packet(.45, 0., 0))
        reader._writable = False
        self.assertFalse(reader.feedback_ready)
        bt = make_reader(0x2069, bluetooth=True)
        bt._handle_frame(b"\x09" + bytes(63))
        self.assertFalse(bt.feedback_ready)

    def test_switch2_report_layouts_do_not_leak_to_original_pro(self):
        data = bytearray(64)
        data[0] = 9
        data[3:6] = bytes((0x21, 0x48, 0x02))
        data[6:12] = bytes.fromhex("00 08 80 00 08 80")
        expected = {Button.SOUTH, Button.R2, Button.DPAD_UP, Button.BACK, Button.SHARE}
        reading, _ = parse_hid_report(0x057e, 0x2069, data)
        self.assertEqual(reading.pressed, expected)
        self.assertEqual((reading.right_trigger, reading.left_x, reading.right_y), (1., 0., 0.))
        self.assertIsNone(parse_hid_report(0x057e, 0x2069, data[:11]))
        self.assertIsNone(parse_hid_report(0x057e, 0x2009, data))
        data[0] = 5
        data[5:8] = bytes((0x84, 0x21, 0x02))
        data[11:17] = bytes.fromhex("00 08 80 00 08 80")
        self.assertEqual(parse_hid_report(0x057e, 0x2069, data)[0].pressed, expected)

    def test_both_generations_refresh_then_stop_without_repeating_neutral(self):
        for pid in (0x2009, 0x2069):
            reader = make_reader(pid)
            if pid == 0x2069:
                reader.handshake_results["winusb"] = True
                reader._handle_frame(b"\x09" + bytes(63))
            else:
                self.assertFalse(reader.switch_feedback_ready)
                reader._init_device(42)
                reader._handle_frame(b"\x30" + bytes(63))
                reader._write_raw.reset_mock()
            writer = Writer()
            writer.thread.start()
            try:
                for _ in range(20):
                    writer.set(reader, Output(.2, 0))
                    time.sleep(.01)
                writer.set()
                time.sleep(.07)
                writes = [c.args[1] for c in reader._write_raw.call_args_list]
                self.assertGreaterEqual(len(writes), 4)
                self.assertNotEqual(writes[1][2:7], writes[-1][2:7])
                self.assertEqual(writes[0][2:7], writes[-1][2:7])
                time.sleep(.06)
                self.assertEqual(len(writes), reader._write_raw.call_count)
            finally:
                writer.close()

    def test_winusb_short_transfers_and_cancel(self):
        usb = Mock()
        def write(handle, pipe, data, size, count, overlap):
            self.assertEqual(pipe, 2)
            self.assertEqual(size, 8 + data[5])
            ctypes.cast(count, ctypes.POINTER(ctypes.c_ulong))[0] = size
            return True
        usb.WinUsb_WritePipe.side_effect = write
        stop = threading.Event()
        self.assertTrue(switch2._initialize(usb, 1, stop))
        sent = [c.args[2] for c in usb.WinUsb_WritePipe.call_args_list]
        self.assertIn(bytes.fromhex("01 91 00 01 00 00 00 00"), sent)
        self.assertEqual(sent[-2][8], 9)
        self.assertEqual(sent[-1][3], 13)
        stop.set()
        self.assertFalse(switch2._initialize(usb, 1, stop))
        self.assertEqual(len(sent), usb.WinUsb_WritePipe.call_count)
        stop.clear()
        usb.WinUsb_WritePipe.side_effect = None
        self.assertFalse(switch2._initialize(usb, 1, stop))

    def test_winusb_matches_composite_parent_only(self):
        paths = [switch2._USB_PREFIX + key for key in ("first", "second")]
        cm = Mock()
        def size(out, *args):
            out._obj.value = 300
            return 0
        def interfaces(guid, device, buffer, *args):
            for index, char in enumerate("\0".join(paths)):
                buffer[index] = char
            return 0
        cm.CM_Get_Device_Interface_List_SizeW.side_effect = size
        cm.CM_Get_Device_Interface_ListW.side_effect = interfaces
        with patch.object(ctypes, "WinDLL", create=True, return_value=cm), \
             patch.object(switch2, "_parent", side_effect=[12, 9, 12]):
            self.assertEqual(switch2._command_path("hid"), paths[1])

    def test_winusb_releases_both_handles_when_initialization_fails(self):
        kernel = Mock()
        kernel.CreateFileW.return_value = 0x123456789
        usb = Mock()
        usb.WinUsb_WritePipe.return_value = False
        with patch.object(switch2.sys, "platform", "win32"), \
             patch.object(switch2, "_command_path", return_value="device"), \
             patch.object(ctypes, "WinDLL", create=True, return_value=usb):
            self.assertFalse(switch2.start_usb("hid", kernel, threading.Event()))
        usb.WinUsb_Free.assert_called_once()
        kernel.CloseHandle.assert_called_once_with(0x123456789)
