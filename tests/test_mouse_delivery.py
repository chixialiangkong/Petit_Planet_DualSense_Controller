import ctypes
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gamepad import sink


class MouseDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.api = SimpleNamespace(GetForegroundWindow=Mock(return_value=23),
                                   SendInput=Mock(return_value=1), MapVirtualKeyW=lambda *args: 30)
        self.enterContext(patch.object(sink, "USER32", self.api))
        self.s = sink.InputSink()
        self.bounds = (0, 0, 800, 600)
        self.fg = self.enterContext(patch.object(sink, "foreground_game_client", return_value=self.bounds))
        self.cursor = self.enterContext(patch.object(sink, "cursor_pos", return_value=(30, 40)))

    def failed_click(self):
        s = self.s
        self.enterContext(patch.object(s, "_move_absolute", return_value=True))
        self.enterContext(patch.object(s, "cursor_visible", return_value=False))
        self.enterContext(patch.object(sink, "resolve_context_button_pos", return_value=(30, 40)))
        self.button = self.enterContext(patch.object(s, "_mouse_button", side_effect=[False, True, True]))
        self.frame(9.9, "context_exit")
        s.cursor_visible.return_value = True
        self.frame(10)

    def check_cancelled(self, ts=10.01):
        self.s._advance_context_alt_job(ts)
        self.s._sync_mouse_clicks("left", ts, False)
        self.assertEqual(self.button.call_count, 1)
        self.assertEqual(self.s._left_clicks_pending, 0)
        self.assertIsNone(self.s._context_alt_job)

    def test_move_window(self):
        self.failed_click()
        self.fg.return_value = (100, 0, 800, 600)
        self.cursor.return_value = (500, 500)
        self.check_cancelled()

    def test_replace_window_same_rect(self):
        self.failed_click()
        self.api.GetForegroundWindow.return_value = 45
        self.check_cancelled()

    def test_release_alt(self):
        self.failed_click()
        self.s.release_alt(now=10.01)
        self.check_cancelled()

    def test_chat(self):
        self.failed_click()
        self.s._schedule_enter_pulse((sink.VK["ENTER"],), 10.01, alt_requested=True)
        self.check_cancelled()

    def test_expiry(self):
        self.failed_click()
        self.check_cancelled(11)

    def test_retry_then_release(self):
        self.failed_click()
        self.s._sync_mouse_clicks("left", 10.01, False)
        self.s.release_alt(now=10.02)
        self.s._sync_mouse_clicks("left", 11, False)
        self.button.assert_called_with("left", False)
        self.assertFalse(self.s._left)

    def test_duplicate_and_normal(self):
        self.failed_click()
        self.s._click_context_button(ts=10.01)
        self.s._queue_mouse_click("left", 10.0)
        self.s.release_alt(now=10.02)
        self.assertEqual(self.s._left_clicks_pending, 1)

    def test_key_cannot_recover_look(self):
        self.api.SendInput.return_value = 0
        self.s._send(sink.INPUT(type=sink.INPUT_MOUSE), update_status=False)
        self.api.SendInput.return_value = 1
        self.s._key(65, True)
        self.assertFalse(self.s.effective_send_ok)
        self.s._move(1, 1)
        self.assertTrue(self.s.effective_send_ok)
        self.assertTrue(self.s.send_stats()["look_channel"]["ok"])

    def test_button_failure_is_independent(self):
        def reject(*args):
            ctypes.set_last_error(5)
            return 0
        self.api.SendInput.side_effect = reject
        self.s._mouse_button("left", True)
        self.api.SendInput.side_effect = None
        self.s._key(65, True)
        self.s._mouse_button("right", True)
        self.assertFalse(self.s.effective_send_ok)
        self.assertEqual(self.s.effective_last_error, 5)
        self.s._mouse_button("left", True)
        self.assertTrue(self.s.effective_send_ok)
        self.assertEqual(self.s.send_stats()["key_channel"]["accepted"], 1)

    def test_visible_cursor_stale_before_first_send(self):
        with patch.object(self.s, "cursor_visible", return_value=True), \
                patch.object(self.s, "_move_absolute", return_value=True), \
                patch.object(sink, "resolve_context_button_pos", return_value=(30, 40)):
            self.s._click_context_button(ts=1)
            self.s._sync_mouse_clicks("left", 1.26, False)
        self.api.SendInput.assert_not_called()
        self.assertEqual(self.s._left_clicks_pending, 0)

    def test_zero_error_and_recovery_in_report(self):
        from gamepad.diagnostics_export import build_diagnostic_text

        self.api.SendInput.return_value = 0
        self.s._mouse_button("left", True)
        self.api.SendInput.return_value = 1
        self.s._move(1, 0)
        stats = self.s.send_stats()
        self.assertFalse(stats["ok"])
        self.assertEqual(stats["active_error"], 0)
        self.assertIn("鼠标左键 成功/失败/正常: 0/1/False", build_diagnostic_text({"send_stats": stats}))
        self.s._mouse_button("left", True)
        stats = self.s.send_stats()
        self.assertTrue(stats["ok"])
        self.assertEqual((stats["accepted"], stats["rejected"]), (2, 1))

    def frame(self, ts, *taps, **kw):
        self.s.apply_actions(move_x=0, move_y=0, look_x=0, look_y=0, now=ts,
                             tapped_actions=frozenset(taps), held_actions=frozenset(),
                             allow_any_window=True, **kw)

    def test_click_waiting_behind_release_expires(self):
        for which, action in (("left", "confirm_click"), ("right", "sprint")):
            with self.subTest(which=which), patch.object(self.s, "_mouse_button", return_value=True) as button:
                self.frame(1, action)
                self.frame(1.01, action)
                button.return_value = False
                self.frame(1.1)
                button.return_value = True
                self.frame(6)
                self.frame(6.05)
                self.assertEqual([c.args for c in button.call_args_list if c.args[1]], [(which, True)])
                self.s.release_all()

    def test_context_never_unlocks(self):
        with patch.object(self.s, "cursor_visible", return_value=False), patch.object(
                self.s, "_move_absolute", return_value=True) as move:
            self.frame(1, "context_exit")
            for i in range(1, 60):
                self.frame(1+i/120)
            move.assert_not_called()
            self.assertIsNone(self.s._context_alt_job)
            self.assertNotIn(sink.VK["LALT"], self.s._keys)

    def test_old_worker_cannot_fall_back_to_sync(self):
        self.s._pacer_tls.gen = self.s._pacer_gen - 1
        try:
            self.assertFalse(self.s._move(1, 1))
            self.api.SendInput.assert_not_called()
        finally:
            self.s._pacer_tls.gen = None

    def test_relocked_cursor_cancels_retry(self):
        self.failed_click()
        self.s.cursor_visible.return_value = False
        self.check_cancelled()

    def test_menu_retry_rejects_moved_pointer(self):
        self.api.SendInput.return_value = 0
        self.frame(1, touch_left_tap=True, menu_click=True)
        self.cursor.return_value = (100, 200)
        self.api.SendInput.return_value = 1
        self.frame(1.01)
        self.assertEqual(self.api.SendInput.call_count, 1)
        self.assertFalse(self.s.frame_clicks)

    def test_ordinary_retry_rejects_replaced_window(self):
        self.api.SendInput.return_value = 0
        self.frame(1, "sprint")
        self.api.GetForegroundWindow.return_value = 42
        self.api.SendInput.return_value = 1
        self.frame(1.01)
        self.assertEqual(self.api.SendInput.call_count, 1)

    def test_blocked_positioning_cannot_extend_deadline(self):
        with patch.object(self.s, "cursor_visible", return_value=True), patch.object(
                sink, "resolve_context_button_pos", return_value=(30, 40)), patch.object(
                sink.time, "monotonic", return_value=1) as clock:
            def slow_move(*args):
                clock.return_value = 2
                return True
            with patch.object(self.s, "_move_absolute", side_effect=slow_move):
                self.frame(1, "context_exit")
            self.api.SendInput.assert_not_called()

    def test_menu_feedback_only_on_actual_down(self):
        import tempfile
        from pathlib import Path
        from test_xbox_chat_regression import _Harness

        with tempfile.TemporaryDirectory() as root, _Harness(Path(root)) as h:
            d = h.daemon
            d.feedback = Mock(active_rumble_level=0.)
            d.manager.feedback_reader = lambda dev: object()
            d.sink._left_click_released_at = h.now
            with patch.object(d, "_route_menu_input", side_effect=[(set(), True), (set(), False)]):
                h.step()
                self.assertNotIn("confirm_click", d.feedback.publish.call_args.args[2])
                self.assertNotIn("confirm_click", d.hub.snapshot()["active_actions"])
                h.step(dt=.04)
                self.assertIn("confirm_click", d.feedback.publish.call_args.args[2])
                self.assertIn("confirm_click", d.hub.snapshot()["active_actions"])

    def test_stuck_release_cannot_hold_temporary_alt_forever(self):
        self.failed_click()
        self.button.side_effect = [True, False, True]
        self.frame(10.01)
        self.frame(10.5)
        self.assertNotIn(sink.VK["LALT"], self.s._keys)
        self.assertIsNone(self.s._context_alt_job)
        self.assertTrue(self.s._left)
        self.frame(10.6)
        self.assertFalse(self.s._left)
        self.button.assert_called_with("left", False)
