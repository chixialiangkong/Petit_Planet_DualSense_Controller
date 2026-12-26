"""Comprehensive regression suite for PetitPad V2.0.8 final stability fixes (Issues 1-6).

All tests use isolated temporary directories and intercepted Win32/HTTP layers;
no physical desktop input, real game process, or user config file is touched.
"""
from __future__ import annotations

from http.client import HTTPConnection
import json
import random
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from gamepad import __main__ as app
from gamepad.daemon import Hub
from gamepad.menu_detection import detect_dialog
from gamepad.model import Button, Device, Kind, Reading
from gamepad.sink import VK
from gamepad.ui import serve
import test_v207_pipeline as pipeline
from test_v208_audit_replay import scenery
from test_v208_dialog_recovery import image_for_dialog
from test_v208_final import sample
from test_v208_meal_recovery import press, timeline
from test_v209_stability import a, harness, tick


class Issue1MovingDialogueTests(unittest.TestCase):
    """Issue 1: Entering dialogue while moving / stick not centered must confirm cleanly."""

    def test_move_on_same_frame_as_a_confirms_dialogue_without_jump_or_interact(self):
        for with_rt in (False, True):
            with self.subTest(with_rt=with_rt), harness() as h:
                h.daemon._menu_running = True
                h.step()
                sample(h, scenery())
                for i in range(84):
                    if i >= 20 and (i - 20) % 14 == 0:
                        sample(h, image_for_dialog(2))
                    h.step(
                        pressed=a if i < 6 else frozenset(),
                        rt=0.95 if (with_rt and i < 10) else 0.0,
                        ly=1.0 if i < 7 else 0.0,
                    )
                self.assertEqual(h.user32.mouse_left_downs(), 1)
                self.assertEqual(h.user32.mouse_left_ups(), 1)
                self.assertTrue(h.user32.cursor_positions)
                self.assertFalse({VK["F"], VK["SPACE"]} & set(h.user32.key_downs()))

    def test_returning_stick_enters_dialogue_and_confirms(self):
        """Stick actively returning toward center (e.g. 1.0 -> 0.5 -> 0.35 -> 0) still confirms."""
        with harness() as h:
            h.daemon._menu_running = True
            h.step()
            sample(h, scenery())
            # Walk steadily for 10 frames, then stick decays as player stops to talk
            for _ in range(10):
                h.step(ly=1.0)
            h.step(ly=0.55)
            for i in range(84):
                if i >= 20 and (i - 20) % 14 == 0:
                    sample(h, image_for_dialog(2))
                ly = 0.35 if i < 4 else 0.0
                h.step(pressed=a if i < 5 else frozenset(), ly=ly)
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertEqual(h.user32.mouse_left_ups(), 1)
            self.assertTrue(h.user32.cursor_positions)
            self.assertFalse({VK["F"], VK["SPACE"]} & set(h.user32.key_downs()))

    def test_stationary_early_negative_frames_3_and_5_still_confirm(self):
        for neg_frame in (3, 5):
            with self.subTest(neg_frame=neg_frame), harness() as h:
                h.daemon._menu_running = True
                h.step()
                sample(h, scenery())
                for i in range(84):
                    if i == neg_frame:
                        sample(h, scenery())
                    if i >= 20 and (i - 20) % 14 == 0:
                        sample(h, image_for_dialog(2))
                    h.step(pressed=a if i < 6 else frozenset())
                self.assertEqual(h.user32.mouse_left_downs(), 1)
                self.assertEqual(h.user32.mouse_left_ups(), 1)
                self.assertTrue(h.user32.cursor_positions)
                self.assertFalse({VK["F"], VK["SPACE"]} & set(h.user32.key_downs()))

    def test_sustained_running_jump_remains_immediate_across_rates(self):
        for hz in (30, 60, 90, 120, 144, 240):
            with self.subTest(hz=hz):
                out = timeline(range(5, 11), range(15, 23), range(1, 15), (20,), hz)
                self.assertEqual(out["F"], [5, 11])
                self.assertEqual(out["SPACE"], [5, 11])
                self.assertEqual(out["W"], [1, 15])
                self.assertEqual(out["RT"][0], 15)

    def test_eight_resolutions_and_scenery_false_positive_rejection(self):
        resolutions = (
            (1280, 720), (1920, 1080), (2560, 1440), (2560, 1080),
            (3440, 1440), (3840, 1080), (3840, 2160), (1024, 768),
        )
        for w, h_px in resolutions:
            for rows in (0, 1, 2):
                im = image_for_dialog(rows).resize((w, h_px))
                with harness() as h:
                    sample(h, im)
                    cand = h.daemon.menu_capture.dialog_candidate
                    self.assertIsNotNone(cand, (w, h_px, rows))
                    self.assertEqual(len(cand.layout.rows), max(1, rows))
            # Ordinary scenery with pale ground rectangle must never match as dialogue
            scene = Image.new("RGB", (w, h_px), (61, 170, 130))
            ImageDraw.Draw(scene).rectangle(
                (int(w * 0.25), int(h_px * 0.72), int(w * 0.75), int(h_px * 0.96)),
                fill=(235, 229, 210),
            )
            with harness() as h:
                sample(h, scene)
                self.assertIsNone(h.daemon.menu_capture.dialog_candidate)
                self.assertIsNone(h.daemon.menu_capture.bubble)

    def test_priority_capture_wakes_immediately_on_a_press(self):
        with harness() as h:
            h.daemon._menu_running = True
            h.step()
            sample(h, scenery())
            h.daemon._menu_wake.clear()
            h.step(pressed=a)
            self.assertTrue(h.daemon._menu_wake.is_set())


class Issue2FastYBuildAndChatSkewTests(unittest.TestCase):
    """Issue 2: Fast Y -> D-pad Down must never emit Z or drop tool 2; Y before LB skew."""

    def test_fast_y_then_dpad_down_opens_build_and_selects_tool_2_without_meal(self):
        with harness() as h:
            start = len(h.user32.events)
            for i in range(40):
                if i < 2:
                    btns = frozenset({Button.NORTH})
                elif 2 <= i < 14:
                    btns = frozenset({Button.DPAD_DOWN})
                else:
                    btns = frozenset()
                h.step(pressed=btns)
            downs = [e["vk"] for e in h.user32.events[start:] if e["kind"] == "key" and e["down"]]
            self.assertEqual(downs, [VK["K"], VK["2"]])
            self.assertNotIn(VK["Z"], downs)
            self.assertTrue(h.daemon._build_mode)

    def test_fast_y_then_single_frame_dpad_down_tap_still_selects_tool_2(self):
        with harness() as h:
            start = len(h.user32.events)
            for i in range(30):
                if i < 2:
                    btns = frozenset({Button.NORTH})
                elif i == 2:
                    btns = frozenset({Button.DPAD_DOWN})
                else:
                    btns = frozenset()
                h.step(pressed=btns)
            downs = [e["vk"] for e in h.user32.events[start:] if e["kind"] == "key" and e["down"]]
            self.assertEqual(downs, [VK["K"], VK["2"]])
            self.assertNotIn(VK["Z"], downs)
            self.assertTrue(h.daemon._build_mode)

    def test_y_leading_lb_across_full_skew_matrix_never_opens_both_build_and_chat(self):
        skews_ms = (0, 8, 16, 25, 33, 40, 49, 50, 51, 58, 60, 80, 100, 120, 150, 200, 300)
        for ms in skews_ms:
            with self.subTest(lead_ms=ms), harness() as h:
                lead_frames = round(ms * 120 / 1000)
                start = len(h.user32.events)
                for i in range(lead_frames + 30):
                    if i < lead_frames:
                        btns = frozenset({Button.NORTH})
                    elif i < lead_frames + 8:
                        btns = frozenset({Button.NORTH, Button.L1})
                    else:
                        btns = frozenset()
                    h.step(pressed=btns)
                downs = [e["vk"] for e in h.user32.events[start:] if e["kind"] == "key" and e["down"]]
                # Must NEVER emit both K and ENTER from one Y press!
                self.assertFalse(VK["K"] in downs and VK["ENTER"] in downs, (ms, downs))
                if ms <= 80:
                    self.assertIn(VK["ENTER"], downs, ms)
                    self.assertNotIn(VK["K"], downs, ms)
                    self.assertFalse(h.daemon._build_mode, ms)
                    self.assertEqual(press(h, Button.DPAD_DOWN), [VK["Z"]])
                else:
                    self.assertIn(VK["K"], downs, ms)
                    self.assertNotIn(VK["ENTER"], downs, ms)
                    self.assertTrue(h.daemon._build_mode, ms)

    def test_lb_leading_y_and_different_release_orders(self):
        for release_order in ("lb_first", "y_first", "together"):
            with self.subTest(release_order=release_order), harness() as h:
                start = len(h.user32.events)
                for i in range(40):
                    if i < 4:
                        btns = frozenset({Button.L1})
                    elif i < 10:
                        btns = frozenset({Button.L1, Button.NORTH})
                    elif i < 14 and release_order == "lb_first":
                        btns = frozenset({Button.NORTH})
                    elif i < 14 and release_order == "y_first":
                        btns = frozenset({Button.L1})
                    else:
                        btns = frozenset()
                    h.step(pressed=btns)
                downs = [e["vk"] for e in h.user32.events[start:] if e["kind"] == "key" and e["down"]]
                self.assertIn(VK["ENTER"], downs)
                self.assertNotIn(VK["K"], downs)
                self.assertFalse(h.daemon._build_mode)

    def test_k_send_failure_and_focus_loss_cancel_staged_build_actions(self):
        # Permanent K failure -> never enters build mode and never emits 2
        with harness() as h:
            original = h.user32.SendInput
            def fail_k(*args):
                original(*args)
                if h.user32.events[-1].get("vk") == VK["K"]:
                    return 0
                return 1
            h.user32.SendInput = fail_k
            for i in range(40):
                if i < 2:
                    btns = frozenset({Button.NORTH})
                elif i == 2:
                    btns = frozenset({Button.DPAD_DOWN})
                else:
                    btns = frozenset()
                h.step(pressed=btns)
            self.assertFalse(h.daemon._build_mode)
            self.assertNotIn(VK["2"], h.user32.key_downs())

        # Focus loss during Y pending -> clears staged buttons cleanly
        with harness() as h:
            h.step(pressed=frozenset({Button.NORTH}))
            h.user32.foreground_ok = False
            h.step(pressed=frozenset({Button.DPAD_DOWN}))
            h.user32.foreground_ok = True
            h.advance_idle(20)
            self.assertFalse(h.daemon._build_mode)
            self.assertNotIn(VK["K"], h.user32.key_downs())
            self.assertNotIn(VK["2"], h.user32.key_downs())
            self.assertNotIn(VK["Z"], h.user32.key_downs())

    def test_simultaneous_frame0_y_and_dpad_down_opens_build_and_selects_tool_2(self):
        with harness() as h:
            start = len(h.user32.events)
            for i in range(30):
                if i == 0:
                    btns = frozenset({Button.NORTH, Button.DPAD_DOWN})
                elif 1 <= i < 10:
                    btns = frozenset({Button.DPAD_DOWN})
                else:
                    btns = frozenset()
                h.step(pressed=btns)
            downs = [e["vk"] for e in h.user32.events[start:] if e["kind"] == "key" and e["down"]]
            self.assertEqual(downs, [VK["K"], VK["2"]])
            self.assertNotIn(VK["Z"], downs)
            self.assertTrue(h.daemon._build_mode)

    def test_y_release_immediate_counterexample_vs_held_grace(self):
        # Releasing Y after 1 frame fires K immediately without waiting 85ms!
        with harness() as h:
            h.step(pressed=frozenset({Button.NORTH}))
            self.assertNotIn(VK["K"], h.user32.key_downs())
            h.step(pressed=frozenset())
            self.assertIn(VK["K"], h.user32.key_downs())
            self.assertTrue(h.daemon._build_mode)


class Issue3And4TimingAndOrderingTests(unittest.TestCase):
    """Issues 3 & 4: Consecutive RT/A monotonicity, gap preservation, and cross-action separation."""

    def test_consecutive_rt_monotonic_across_queue_empty_boundary(self):
        starts = []
        gaps = []
        for second in range(20, 62):
            out = timeline(range(8), [*range(8), *range(second, second + 10)], captures=(14, 28))
            rt = out["RT"]
            self.assertEqual(len(rt), 4, (second, rt))
            # Duration preserved (11 frames with trigger_release_frames=2)
            self.assertEqual(rt[1] - rt[0], 11, (second, rt))
            self.assertEqual(rt[3] - rt[2], 11, (second, rt))
            gap = rt[2] - rt[1]
            self.assertGreaterEqual(gap, 9, f"gap collapsed at second={second}: {rt}")
            starts.append(rt[2])
            gaps.append(gap)
        # Monotonicity: pressing later must NEVER execute earlier!
        for idx in range(1, len(starts)):
            self.assertGreaterEqual(
                starts[idx], starts[idx - 1],
                f"inversion at second={20+idx}: {starts[idx]} < {starts[idx-1]}",
            )
        # Must catch back up to zero delay well before second=61
        self.assertEqual(starts[-1], 61)

    def test_consecutive_a_monotonic_across_queue_empty_boundary(self):
        starts = []
        for second in range(16, 48):
            out = timeline([*range(6), *range(second, second + 6)], captures=(14, 28))
            f_edges = out["F"]
            self.assertEqual(len(f_edges), 4, (second, f_edges))
            self.assertEqual(f_edges[1] - f_edges[0], 6, (second, f_edges))
            self.assertEqual(f_edges[3] - f_edges[2], 6, (second, f_edges))
            self.assertGreaterEqual(f_edges[2] - f_edges[1], 6, (second, f_edges))
            starts.append(f_edges[2])
        for idx in range(1, len(starts)):
            self.assertGreaterEqual(starts[idx], starts[idx - 1])

    def test_a_before_walk_does_not_overlap_subsequent_movement(self):
        out = timeline(range(6), walk=range(10, 18), captures=(14,))
        self.assertEqual(out["W"], [10, 18])
        # Already-released stationary A must not re-trigger on top of W
        if out["F"]:
            # If emitted at all, must never overlap [10, 18)
            self.assertTrue(out["F"][1] <= 10 or out["F"][0] >= 18, out)
        self.assertEqual(out["F"], out["SPACE"])

    def test_a_before_rt_keeps_strict_separation_without_overlap(self):
        for rt_start in (12, 16, 20, 21, 25):
            with self.subTest(rt_start=rt_start):
                out = timeline(range(6), rt=range(rt_start, rt_start + 8), captures=(14,))
                self.assertEqual(out["F"], [14, 20])
                self.assertEqual(out["SPACE"], [14, 20])
                self.assertEqual(len(out["RT"]), 2)
                # Strictly separated: RT must start AFTER A releases (frame 20), zero overlap!
                self.assertGreater(out["RT"][0], out["F"][1], (rt_start, out))
                self.assertEqual(out["RT"][1] - out["RT"][0], 11, (rt_start, out))

    def test_simultaneous_a_and_rt_keeps_overlap_and_durations(self):
        out = timeline(range(6), rt=range(0, 10), captures=(14,))
        self.assertEqual(out["F"], [14, 20])
        self.assertEqual(out["SPACE"], [14, 20])
        self.assertEqual(out["RT"][0], 14)
        self.assertGreater(min(out["F"][1], out["RT"][1]), max(out["F"][0], out["RT"][0]))

    def test_seeded_random_combinations_preserve_ordering_and_no_stuck_keys(self):
        rng = random.Random(2082026)
        for trial in range(120):
            hz = rng.choice((60, 120, 240))
            a_start = rng.randint(0, 8)
            a_len = rng.randint(2, 10)
            rt_start = rng.randint(0, 25)
            rt_len = rng.randint(3, 12)
            cap1 = rng.randint(10, 18)
            out = timeline(
                range(a_start, a_start + a_len),
                rt=range(rt_start, rt_start + rt_len),
                captures=(cap1, cap1 + 14),
                hz=hz,
            )
            # No stuck keys or mouse buttons (every down has a matching up)
            for key in ("F", "SPACE", "W", "RT"):
                self.assertEqual(len(out[key]) % 2, 0, (trial, key, out))
            # If A ended strictly before RT started, emitted F must end before RT starts
            if a_start + a_len < rt_start and len(out["F"]) == 2 and len(out["RT"]) == 2:
                self.assertLessEqual(out["F"][1], out["RT"][0], (trial, a_start, a_len, rt_start, out))
            # If A and RT physically overlapped, emitted F and RT must still overlap
            if max(a_start, rt_start) < min(a_start + a_len, rt_start + rt_len) and len(out["F"]) == 2 and len(out["RT"]) == 2:
                self.assertLess(max(out["F"][0], out["RT"][0]), min(out["F"][1], out["RT"][1]), (trial, out))


class Issue5MealAndBuildModeTests(unittest.TestCase):
    """Issue 5: Accurate build exit, diagonal D-pad protection, and reliable meal Z."""

    def test_cursor_visible_build_clicks_only_exit_when_cursor_hides(self):
        with harness() as h:
            d = h.daemon
            h.user32.cursor_visible_flag = True
            event = d.input_mode.note_raw_kbm_event
            self.assertEqual(press(h, Button.NORTH), [VK["K"]])
            self.assertTrue(d._build_mode)

            # Clicking corner buttons or canvas while cursor remains visible MUST NOT exit build mode
            for pt in ((35, 40), (1050, 55), (550, 450), (1080, 26)):
                with patch("gamepad.daemon.cursor_pos", return_value=pt):
                    event(is_hardware=True, kind="mouse", button_flags=1)
                h.advance_idle(5)
                self.assertTrue(d._build_mode, pt)
                self.assertEqual(press(h, Button.DPAD_DOWN), [VK["2"]], pt)

            # Clicking actual close button at (1000, 40) where game hides cursor -> exits build mode!
            with patch("gamepad.daemon.cursor_pos", return_value=(1000, 40)):
                event(is_hardware=True, kind="mouse", button_flags=1)
            h.step()
            h.user32.cursor_visible_flag = False
            h.step()
            self.assertFalse(d._build_mode)
            self.assertEqual(press(h, Button.DPAD_DOWN), [VK["Z"]])

    def test_physical_k_and_esc_and_dialog_and_game_restart_exit_build_mode(self):
        with harness() as h:
            d = h.daemon
            event = d.input_mode.note_raw_kbm_event

            # Physical K exits build mode
            self.assertEqual(press(h, Button.NORTH), [VK["K"]])
            self.assertTrue(d._build_mode)
            event(is_hardware=True, kind="keyboard", vkey=VK["K"])
            self.assertEqual(press(h, Button.DPAD_DOWN), [VK["Z"]])
            self.assertFalse(d._build_mode)

            # Physical ESC exits build mode
            self.assertEqual(press(h, Button.NORTH), [VK["K"]])
            event(is_hardware=True, kind="keyboard", vkey=VK["ESC"])
            self.assertEqual(press(h, Button.DPAD_DOWN), [VK["Z"]])
            self.assertFalse(d._build_mode)

            # Verified NPC dialogue clears stale build mode
            self.assertEqual(press(h, Button.NORTH), [VK["K"]])
            self.assertTrue(d._build_mode)
            sample(h, image_for_dialog(2))
            h.now += 0.12
            sample(h, image_for_dialog(2))
            h.step()
            self.assertFalse(d._build_mode)
            sample(h, scenery())
            h.advance_idle(30)
            self.assertEqual(press(h, Button.DPAD_DOWN), [VK["Z"]])

            # Game process exit clears stale build mode
            self.assertEqual(press(h, Button.NORTH), [VK["K"]])
            self.assertTrue(d._build_mode)
            d._refresh_game_status = lambda _now: {"game_running": False, "game_pid": 0, "foreground": False, "uipi_blocked": False}
            h.step()
            self.assertFalse(d._build_mode)
            self.assertFalse(d.hub.snapshot()["build_mode"])

    def test_short_and_long_diagonal_down_left_and_down_right_suppress_side_triggers(self):
        with harness() as h:
            # Short diagonal DOWN+LEFT (6 frames) -> ONLY Z, never T
            self.assertEqual(press(h, Button.DPAD_DOWN, Button.DPAD_LEFT, length=6), [VK["Z"]])
            self.assertFalse(h.daemon._build_mode)

            # Rocking DOWN -> DOWN+LEFT -> LEFT (1 frame tail) -> ONLY Z, never T
            start = len(h.user32.events)
            for i in range(25):
                if i < 4:
                    btns = frozenset({Button.DPAD_DOWN})
                elif i < 8:
                    btns = frozenset({Button.DPAD_DOWN, Button.DPAD_LEFT})
                elif i == 8:
                    btns = frozenset({Button.DPAD_LEFT})
                else:
                    btns = frozenset()
                h.step(pressed=btns)
            downs = [e["vk"] for e in h.user32.events[start:] if e["kind"] == "key" and e["down"]]
            self.assertEqual(downs, [VK["Z"]])

            # Diagonal DOWN+RIGHT -> ONLY Z, never C
            self.assertEqual(press(h, Button.DPAD_DOWN, Button.DPAD_RIGHT, length=6), [VK["Z"]])

            # Pure short LEFT still sends T; pure long LEFT still toggles build; pure RIGHT sends C
            self.assertEqual(press(h, Button.DPAD_LEFT, length=6), [VK["T"]])
            self.assertEqual(press(h, Button.DPAD_RIGHT, length=6), [VK["C"]])
            press(h, Button.DPAD_LEFT, length=55)
            self.assertTrue(h.daemon._build_mode)
            press(h, Button.DPAD_LEFT, length=55)
            self.assertFalse(h.daemon._build_mode)

    def test_pause_and_alt_tab_preserve_real_build_mode_and_publish_state(self):
        with harness() as h:
            d = h.daemon
            press(h, Button.NORTH)
            self.assertTrue(d._build_mode)
            # Alt-tab (game still running, not foreground)
            h.user32.foreground_ok = False
            h.advance_idle(10)
            self.assertTrue(d._build_mode)
            self.assertTrue(d.hub.snapshot()["build_mode"])
            # Pause & resume
            d.set_enabled(False)
            h.step()
            self.assertTrue(d.hub.snapshot()["build_mode"])
            d.set_enabled(True)
            h.user32.foreground_ok = True
            h.advance_idle(5)
            self.assertTrue(d._build_mode)
            self.assertEqual(press(h, Button.DPAD_DOWN), [VK["2"]])


class Issue6DriverStallCleanupTests(unittest.TestCase):
    """Issue 6: Unplugging or switching controller after driver timeout must clear driver_stalled."""

    def test_xinput_timeout_then_unplug_clears_stall_and_health_then_replug_recovers(self):
        t = pipeline.InputPipelineTests()
        t.setUp()
        gate = threading.Event()
        server = serve(t.d.hub, 0)
        try:
            t.h.store.update({"use_tool": "r2", "tool_wheel": "l2"})
            t.scan("BETOP Kunpeng 20")
            original = t.dll.XInputGetState
            t.tick(0, 210, count=20)

            def blocked(index, ptr):
                result = original(index, ptr)
                gate.wait(5)
                return result

            t.dll.XInputGetState = blocked
            t.tick(0, 0)
            self.assertTrue(t.d.hub.snapshot()["driver_stalled"])
            self.assertIsNotNone(t.d.hub.driver_delay_since)
            self.assertEqual(t.edges(), [2, 4])

            # Unblock and simulate device physically unplugged
            t.dll.XInputGetState = lambda index, ptr: 1167
            gate.set()
            workers = t.d.manager.xinput._polls[t.dll.slot]._workers
            self.assertLessEqual(len(workers), 2)
            self.assertTrue(all(w.done.wait(1) for w in workers))

            with t.d._op_lock:
                devices = t.d.manager.scan(pads=[])
                t.d._apply_probe_locked(devices)
            self.assertEqual(len(t.d.devices), 0)
            self.assertFalse(t.d.hub.snapshot()["driver_stalled"])
            self.assertIsNone(t.d.hub.driver_delay_since)

            # Advance 25s with no device connected -> must stay False and health io_stalled=False
            t.h.now += 25.0
            t.d.step(1 / 120)
            t.d.hub.last_tick = time.monotonic()
            self.assertFalse(t.d.hub.snapshot()["driver_stalled"])
            self.assertIsNone(t.d.hub.driver_delay_since)

            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
            try:
                conn.request("GET", "/api/health")
                resp = conn.getresponse()
                data = json.loads(resp.read())
                self.assertEqual(resp.status, 200)
                self.assertFalse(data["io_stalled"])
            finally:
                conn.close()

            # Replug device -> auto-recovers input
            t.dll.XInputGetState = original
            t.scan("BETOP Kunpeng 20")
            t.tick(0, 210, count=20)
            t.tick(0, 0, count=20)
            self.assertEqual(t.edges(), [2, 4, 2, 4])
            self.assertFalse(t.d.hub.snapshot()["driver_stalled"])
        finally:
            gate.set()
            server.shutdown()
            server.server_close()
            t.doCleanups()

    def test_device_switch_clears_previous_device_stall_state(self):
        with harness() as h:
            d = h.daemon
            dev2 = Device(index=1, kind=Kind.XBOX, name="Xbox Pad 2", transport="xinput")
            d.devices.append(dev2)
            d._driver_stalled = True
            d.hub.driver_delay_since = h.now - 20.0
            d.hub.publish(driver_stalled=True)
            self.assertTrue(d.select_device(dev2.device_id))
            self.assertFalse(d._driver_stalled)
            self.assertIsNone(d.hub.driver_delay_since)
            self.assertFalse(d.hub.snapshot()["driver_stalled"])


if __name__ == "__main__":
    unittest.main()
