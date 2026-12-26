"""Input continuity under concurrent driver I/O. No hardware calls."""
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gamepad import sink
from gamepad.devices import GamepadManager, XInputBackend
from gamepad.feedback_device import Output, RESET, Writer
from gamepad.hid_native import NativeHidReader
from gamepad.model import Device, Kind
from test_v207_pipeline import BASS, DLL, HIT, Pipeline, VirtualXInput
from test_xbox_chat_regression import _Harness


class MotionIsolation(unittest.TestCase):
    def setUp(self):
        self.backend = XInputBackend()
        self.dll = self.backend.dll = VirtualXInput()
        self.backend.available = True
        self.manager = GamepadManager(self.backend, SimpleNamespace(available=False))
        self.dev = Device(0, Kind.XBOX, "Xbox", session_key="active")

    def during_block(self, run, check):
        entered, release = threading.Event(), threading.Event()

        def block(*args):
            entered.set()
            release.wait(2)
            return True

        worker = threading.Thread(target=run, args=(block,))
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            check()
            self.assertTrue(worker.is_alive())
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())

    def test_keepalive_skips_busy_output_and_accepts_release(self):
        pad = NativeHidReader("bth-test", 0x054c, 0x0ce6, "DualSense", input_len=78, output_len=78)
        pad._handle, pad.connected = 42, True
        pad._k32 = lambda: None
        frame = bytearray(78)
        frame[0], frame[9] = 0x31, 8
        frame[2:6] = bytes([128, 20, 255, 128])
        pad._handle_frame(bytes(frame))
        self.assertGreater(pad.read().right_x, .9)

        def hold(block):
            with pad._output_lock:
                block()

        def recenter():
            pad._maybe_keepalive()
            frame[4] = 128
            pad._handle_frame(bytes(frame))
            self.assertLess(abs(pad.read().right_x), .01)
            self.assertEqual(pad.keepalives_sent, 0)

        self.during_block(hold, recenter)
        pad._write_raw = lambda *_: True
        pad._maybe_keepalive()
        self.assertEqual(pad.keepalives_sent, 1)

    def test_other_reader_close_allows_input_and_feedback_lookup(self):
        def scan(block):
            self.manager._hid_readers["retiring"] = SimpleNamespace(close=block)
            self.manager.scan(pads=[])

        def poll():
            self.assertTrue(self.manager.read(self.dev).connected)
            self.assertTrue(self.manager.feedback_reader(self.dev).feedback_ready)

        self.during_block(scan, poll)

    def test_key_io_does_not_block_pacer_or_hide_key_failure(self):
        output = sink.InputSink()
        output._pacer_thread = threading.current_thread()
        api = SimpleNamespace()

        def key(block):
            def send(_, ptr, size):
                if ptr._obj.type == sink.INPUT_KEYBOARD:
                    block()
                    return 0
                return 1
            api.SendInput = send
            output._send(sink.INPUT(type=sink.INPUT_KEYBOARD))

        with patch.object(sink, "USER32", api):
            self.during_block(key, lambda: self.assertTrue(output._move(7, 0)))
            self.assertTrue(output._move(7, 0))
        self.assertFalse(output.last_send_ok)
        self.assertEqual(output.send_stats()["accepted"], 2)
        self.assertEqual(output.send_stats()["rejected"], 1)

    def test_gap_freezes_drives_but_allows_zero_without_resetting_generation(self):
        reader = self.manager.feedback_reader(self.dev)
        writer = Writer()
        drive = Output(.4, .3)
        self.assertTrue(reader.write_output(drive))
        generation = reader.connection_generation
        self.dll.fail_next_read = True
        self.assertFalse(self.manager.read(self.dev).connected)
        self.assertTrue(reader.feedback_ready)
        self.assertFalse(reader.write_output(drive))
        writer.set(reader, drive)
        self.assertEqual(writer.desired[1], RESET)
        self.assertTrue(reader.write_output(RESET))
        self.assertEqual(self.dll.writes[-1], (0, 0, 0))
        self.assertTrue(self.manager.read(self.dev).connected)
        self.assertEqual(reader.connection_generation, generation)
        self.assertTrue(reader.write_output(drive))
        self.dll.fail_next_read = True
        self.manager.read(self.dev)
        self.manager.note_slot_gap(self.dev, expired=True)
        self.assertFalse(reader.feedback_ready)
        self.manager.read(self.dev)
        self.assertGreater(reader.connection_generation, generation)

    @unittest.skipUnless(DLL.exists(), "build PetitAudio first")
    def test_phase_aligned_drops_keep_capture_and_footsteps_running(self):
        original = self.dll.XInputGetState

        def moving(slot, ptr):
            result = original(slot, ptr)
            ptr._obj.Gamepad.sThumbLY = 26000
            ptr._obj.Gamepad.sThumbRX = 32767
            return result

        self.dll.XInputGetState = moving
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as harness:
            daemon = harness.daemon
            daemon.manager = self.manager
            svc = daemon.feedback = Pipeline(Path(tmp) / "fb").svc
            svc.audio.capture = Mock()
            nonzero = 0
            # At 600 Hz, every 12th input sample falls on a feedback tick.
            with patch("gamepad.feedback_service.time.perf_counter", lambda: harness.now):
                for i in range(1, 1801):
                    if i % 5 == 0:
                        self.dll.fail_next_read = i % 60 == 0
                        harness.now = 100 + i / 600 - 1 / 120
                        harness.step()
                    if i % 6 == 0:
                        harness.now = 100 + i / 600
                        svc.audio.pcm = HIT if (i // 6) % 29 == 0 else BASS
                        svc._tick(harness.now)
                        state = svc.writer.desired[1]
                        if i % 60 == 0:
                            self.assertEqual(state, RESET)
                        nonzero += bool(state.left or state.right)
            svc.audio.capture.assert_called_once()
            self.assertGreater(nonzero, 0)
            self.assertGreater(svc.detector.gait, 0)
            daemon.feedback = None

    def test_slot_replacement_revokes_old_writer_and_stale_stop(self):
        def scan(path):
            return self.manager.scan(pads=[dict(vid=0x045e, pid=0x028e, path=path)])[0]

        old = self.manager.feedback_reader(scan("pad-a"))
        old.write_output(Output(.2))
        generation = self.backend._rumble_gen[0]
        new = self.manager.feedback_reader(scan("pad-b"))
        self.assertIsNot(new, old)
        self.assertFalse(old.write_output(Output(.3)))
        self.assertTrue(new.write_output(Output(.45)))
        self.assertFalse(self.backend.stop_rumble(0, expected_gen=generation))
        self.assertNotEqual(self.dll.writes[-1], (0, 0, 0))
        self.assertTrue(self.backend.stop_rumble(0))
        self.assertEqual(self.dll.writes[-1], (0, 0, 0))

    def test_motor_overlap_only_for_same_poll_slot_and_target_with_hard_deadline(self):
        output = sink.InputSink()
        windows = {1: (100., None)}
        with patch.object(sink.time, "perf_counter", return_value=100.):
            output.set_look_velocity(500., 0.)
            output.begin_motor_poll(windows, 0)
            target = output._pacer_target
            self.assertFalse(output._waiting_on_motor(target, 100.05))
            windows[0] = (100., 100.01)
            self.assertFalse(output._waiting_on_motor(target, 100.05))
            windows[0] = (100.01, None)
            self.assertTrue(output._waiting_on_motor(target, 100.05))
            self.assertFalse(output._waiting_on_motor(target, 100.071))
            output.set_look_velocity(0., 0.)
            self.assertFalse(output._waiting_on_motor(output._pacer_target, 100.05))
            output.end_motor_poll()
            self.assertFalse(output._waiting_on_motor(target, 100.05))
            output.set_look_velocity(500., 0., allow_any_window=True)
            output.begin_motor_poll(windows, 0)
            self.assertFalse(output._waiting_on_motor(output._pacer_target, 100.05))
