"""Driver and mouse calls remain simulated throughout these lifecycle tests."""
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gamepad import bounded_io
from gamepad.devices import GamepadManager, XInputBackend, discover
from gamepad.sink import InputSink
from test_xbox_chat_regression import _Harness


class SessionLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.started = threading.Event()
        self.resume = threading.Event()
        self.writes = []
        self.xi = XInputBackend()
        self.xi.available = True
        self.xi.dll = SimpleNamespace(XInputSetState=self.motor)
        self.xi._rumbling.add(0)

    def motor(self, slot, ptr):
        self.writes.append((slot, ptr._obj.wLeftMotorSpeed))
        self.started.set()
        self.resume.wait(4)
        return 0

    def tearDown(self):
        self.resume.set()
        until = time.perf_counter() + 1
        while bounded_io.global_stuck_thread_count() and time.perf_counter() < until:
            time.sleep(.005)
        self.xi.close()

    def test_restart_does_not_hold_op_lock_or_wait_indefinitely(self):
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root)) as h, \
                patch.object(GamepadManager, "scan", return_value=[]):
            d = h.daemon
            d.manager = GamepadManager(self.xi)
            results = []
            task = threading.Thread(target=lambda: results.append(d.restart_mapping_service()))
            task.start()
            try:
                self.assertTrue(self.started.wait(1))
                self.assertTrue(d._op_lock.acquire(timeout=.08))
                d._op_lock.release()
                self.assertFalse(d.restart_mapping_service()["ok"])
                task.join(.8)
                self.assertFalse(task.is_alive())
                self.assertTrue(results[0]["ok"])
                self.assertFalse(results[0]["stop_confirmed"])
                self.assertEqual(self.writes, [(0, 0)])
                self.assertFalse(d._restarting)
            finally:
                self.resume.set()
                task.join(1)
                d.manager.close()

    def test_concurrent_stops_share_slot_and_respect_global_capacity(self):
        self.xi._rumbling.add(1)
        with patch.object(bounded_io, "GLOBAL_MAX_STUCK_THREADS", 1):
            tasks = [threading.Thread(target=self.xi.stop_rumble_bounded,
                                      args=(0,), kwargs={"timeout": .04}) for _ in range(14)]
            for t in tasks:
                t.start()
            self.assertTrue(self.started.wait(1))
            self.assertFalse(self.xi.stop_rumble_bounded(1, timeout=.01))
            for t in tasks:
                t.join(1)
                self.assertFalse(t.is_alive())
            self.assertEqual(bounded_io.global_stuck_thread_count(), 1)
            self.assertFalse(self.xi.stop_rumble_bounded(1, timeout=.01))
            self.assertFalse(self.xi.set_motors(0, 1, 0))
            self.assertEqual(self.writes, [(0, 0)])
            self.resume.set()
            until = time.perf_counter() + 1
            while bounded_io.global_stuck_thread_count() and time.perf_counter() < until:
                time.sleep(.005)
            self.assertTrue(self.xi.stop_rumble_bounded(1))
            self.assertEqual(self.writes[-1], (1, 0))

    def test_stale_stop_cannot_cancel_new_generation(self):
        self.resume.set()
        self.assertTrue(self.xi.set_motors(0, .5, 0))
        self.assertFalse(self.xi.stop_rumble_bounded(0, expected_gen=0))
        self.assertEqual(len(self.writes), 1)
        self.assertTrue(self.xi.stop_rumble_bounded(0))
        self.assertEqual(self.writes[-1], (0, 0))

    def test_stuck_pacers_have_a_ceiling_and_return_capacity(self):
        sink = InputSink()
        def blocked_move(x, y):
            self.started.set()
            self.resume.wait(5)
            return True
        sink._move = blocked_move
        try:
            for n in (1, 2):
                self.started.clear()
                sink.start_look_pacer()
                sink.set_look_velocity(1400, 0, allow_any_window=True)
                self.assertTrue(self.started.wait(1))
                sink.stop_look_pacer()
                self.assertEqual(bounded_io.global_stuck_thread_count(), n)
            sink.start_look_pacer()
            self.assertFalse(sink.pacer_active)
            with patch.object(sink, "_move") as move:
                sink.apply_actions(move_x=0, move_y=0, look_x=1, look_y=0,
                                   held_actions=frozenset(), tapped_actions=frozenset(),
                                   allow_any_window=True, dt=1/120)
                move.assert_not_called()
            self.resume.set()
            for old in sink._pacer_old_threads:
                old.join(1)
            sink.start_look_pacer()
            self.assertTrue(sink.pacer_active)
            self.assertEqual(bounded_io.global_stuck_thread_count(), 0)
        finally:
            self.resume.set()
            sink.stop_look_pacer()

    def test_discovery_to_manual_selection_across_swap(self):
        backend = SimpleNamespace(state=lambda i: object() if i < 2 else None)
        def scan(order, previous=()):
            pads = [dict(vid=0x20bc, pid=0x5190, product="BTP-KP20", serial=serial,
                         path=f"hid#vid_20bc&pid_5190&ig_{i:02x}#{serial}")
                    for i, serial in enumerate(order)]
            return discover(backend, hid_pads=pads[::-1],
                            previous_slots={d.index: d for d in previous})
        first = scan("AB")
        swapped = scan("BA", first)
        self.assertEqual([d.serial for d in swapped], ["B", "A"])
        self.assertEqual([d.connection_mode for d in swapped], ["unconfirmed"] * 2)
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root)) as h:
            d = h.daemon
            d._apply_scanned_devices_locked(first)
            self.assertTrue(d.select_device(first[0].device_id, manual=True))
            d._apply_scanned_devices_locked(swapped)
            self.assertEqual((d._device().serial, d._device().index), ("A", 1))
            self.assertTrue(d._device_manually_selected)
            d._apply_scanned_devices_locked(scan("BA", swapped))
            self.assertEqual(d._device().serial, "A")


    def test_manager_retires_old_motor_timer_and_adapter_on_slot_replacement(self):
        self.resume.set()
        self.xi.dll.XInputGetState = lambda slot, ptr: 0 if slot == 0 else 1167
        manager = GamepadManager(self.xi, SimpleNamespace(available=False))
        def scan(serial):
            return manager.scan(pads=[dict(vid=0x20bc, pid=0x5190, product="BTP-KP20",
                                            serial=serial, path="hid#ig_00#" + serial)])[0]
        try:
            old = manager.feedback_reader(scan("AAA"))
            self.assertTrue(self.xi.set_motors(0, .7, .2))
            generation = self.xi._rumble_gen[0]
            new = manager.feedback_reader(scan("BBB"))
            self.assertFalse(old.connected)
            self.assertIsNot(old, new)
            self.assertFalse(self.xi.stop_rumble(0, expected_gen=generation, force=True))
            self.assertTrue(self.xi.set_motors(0, .7, .2))
            self.assertEqual(len(self.writes), 2)
            self.assertEqual(self.writes[0], self.writes[1])
        finally:
            manager.close()

    def test_busy_scan_cannot_freeze_mapping_or_queue_a_restart(self):
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root)) as h:
            d = h.daemon
            before = d.manager
            with d._scan_lock:
                self.assertFalse(d.restart_mapping_service()["ok"])
                self.assertFalse(d._restarting)
                self.assertIs(d.manager, before)
                h.step()
