import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gamepad.menu_navigation import MenuCapture, MenuFrame, MenuLayout, MenuSelection, detect_layout
from gamepad.bindings import BindingStore
from gamepad.daemon import Daemon
from gamepad.engine import Command
from gamepad.menu_detection import detect_bag_scroll_edge
from gamepad.model import Button, Device, Kind, Reading


class MenuNavigationTests(unittest.TestCase):
    def test_dialog_requires_option_rows(self):
        image = Image.new("RGB", (550, 344), (70, 136, 177))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((140, 250, 410, 338), radius=25, fill=(236, 234, 212))
        self.assertEqual(detect_layout(image), MenuLayout("dialog", ()))
        draw.polygon(((271, 334), (279, 334), (275, 339)), fill=(244, 221, 114))
        self.assertEqual(detect_layout(image).kind, "dialog_continue")
        for y in (187, 212):
            draw.rounded_rectangle((367, y, 444, y+19), radius=8, fill=(53, 46, 42))
            draw.rectangle((380, y+7, 423, y+11), fill=(174, 162, 125))
            draw.line((378, y+9, 433, y+9), fill=(174, 162, 125))
            draw.point((467, y+8), fill=(53, 46, 42))
        layout = detect_layout(image)
        self.assertEqual(layout.kind, "dialog")
        self.assertEqual(len(layout.rows), 2)

    def test_bag_requires_repeated_grid_and_header(self):
        image = Image.new("RGB", (550, 344), (70, 136, 177))
        draw = ImageDraw.Draw(image)
        draw.rectangle((365, 0, 549, 343), fill=(229, 225, 203))
        draw.rounded_rectangle((454, 4, 504, 20), radius=6, fill=(53, 46, 42))
        self.assertIsNone(detect_layout(image))
        for y in (44, 73, 102, 132, 161, 190, 219, 249, 278):
            for x in (403, 432, 462, 492):
                draw.ellipse((x-11, y-11, x+11, y+11), outline=(220, 216, 194), width=2)
        for y in (109, 135, 160, 185, 210, 235):
            draw.ellipse((515, y-10, 535, y+10), fill=(211, 205, 183))
        layout = detect_layout(image)
        self.assertEqual(layout.kind, "bag")
        self.assertEqual(tuple(map(len, layout.rows)), (4,) * 9)
        self.assertEqual(len(layout.categories), 6)

        draw.rounded_rectangle((245, 60, 383, 220), radius=28, fill=(229, 225, 203))
        for y in (210, 234, 258, 282):
            draw.rounded_rectangle((285, y, 370, y+20), radius=9, fill=(53, 46, 42))
            draw.rectangle((308, y+7, 345, y+11), fill=(203, 190, 154))
        popup = detect_layout(image)
        self.assertEqual(popup.kind, "bag_item")
        self.assertEqual(len(popup.rows), 4)
        self.assertEqual(len(popup.grid_rows), 9)
        self.assertEqual(len(popup.categories), 6)

    def test_open_item_retains_grid_focus_and_right_returns_from_details(self):
        bounds = (0, 0, 1100, 688)
        details = (((324, 220),), ((324, 245),))
        grid = (((403, 190), (432, 190)), ((403, 220), (432, 220)), ((403, 250), (432, 250)))
        frame = MenuFrame(bounds, (550, 344), MenuLayout("bag_item", details, grid_rows=grid), 9.9)
        selection = MenuSelection()
        empty = frozenset()
        down, left, right = (frozenset({key}) for key in (Button.DPAD_DOWN, Button.DPAD_LEFT, Button.DPAD_RIGHT))
        self.assertEqual(selection.step(frame, empty, False, 10, (807, 381)), (None, False, 0))
        self.assertEqual(selection.step(frame, down, False, 10.1, (807, 381), sync_cursor=True),
                         ((807, 441), False, 0))
        self.assertEqual(selection.step(frame, down, False, 10.15, (649, 441), sync_cursor=True),
                         ((807, 501), False, 0))
        self.assertEqual(selection.step(frame, left, False, 10.2, (807, 441), sync_cursor=True),
                         ((649, 441), False, 0))
        self.assertEqual(selection.step(frame, down, False, 10.3, (649, 441), sync_cursor=True),
                         ((649, 491), False, 0))
        highlighted = MenuFrame(bounds, frame.size, MenuLayout("bag_item", (), grid_rows=grid), 10.35)
        self.assertEqual(selection.step(highlighted, right, False, 10.4, (649, 491), sync_cursor=True),
                         ((807, 501), False, 0))

    def test_confirm_waits_for_a_new_frame_and_does_not_repeat(self):
        selection = MenuSelection()
        bounds = (0, 0, 1100, 688)
        layout = MenuLayout("dialog", (((405, 196),), ((412, 221),)))
        frame = MenuFrame(bounds, (550, 344), layout, 9.9)
        self.assertEqual(selection.step(frame, frozenset(), True, 10, (810, 390)), (None, False, 0))
        self.assertEqual(selection.step(frame, frozenset(), False, 10.04, (810, 390)), (None, False, 0))
        later = MenuFrame(bounds, (550, 344), layout, 10.08)
        self.assertEqual(selection.step(later, frozenset(), False, 10.1, (810, 390)), ((811, 393), True, 0))
        self.assertEqual(selection.step(later, frozenset(), False, 10.12, (810, 390)), (None, False, 0))

    def test_scrolled_bag_finds_the_later_rows_at_their_shifted_centers(self):
        image = Image.new("RGB", (550, 344), (70, 136, 177))
        draw = ImageDraw.Draw(image)
        draw.rectangle((365, 0, 549, 343), fill=(229, 225, 203))
        draw.rounded_rectangle((454, 4, 504, 20), radius=6, fill=(53, 46, 42))
        shifted_rows = (34, 63, 92, 122, 151, 180, 209, 239, 268, 297)
        for y in shifted_rows:
            for x in (403, 432, 462, 492):
                draw.ellipse((x-11, y-11, x+11, y+11), outline=(220, 216, 194), width=2)
        layout = detect_layout(image)
        self.assertEqual(layout.kind, "bag")
        self.assertEqual(len(layout.rows), len(shifted_rows))
        for row, y in zip(layout.rows, shifted_rows):
            self.assertTrue(all(abs(cy-y) <= 3 for _, cy in row), row)
        prior = MenuLayout("bag", tuple(tuple((x, y) for x in (403, 432, 462, 492))
                                       for y in (44, 73, 102, 132, 161, 190, 219, 249, 278)))
        quick_edge = detect_bag_scroll_edge(image, prior, 1)
        self.assertEqual(len(quick_edge), 4)
        self.assertTrue(all(abs(y-297) <= 3 for _, y in quick_edge), quick_edge)

    def test_new_geometry_cancels_pending_confirm(self):
        selection = MenuSelection()
        layout = MenuLayout("bag", (((403, 44), (433, 44)),))
        before = MenuFrame((0, 0, 1100, 688), (550, 344), layout, 9.9)
        self.assertEqual(
            selection.step(before, frozenset({Button.DPAD_RIGHT}), False, 10, (806, 88)),
            ((867, 89), False, 0),
        )
        selection.step(before, frozenset(), True, 10.08, (867, 89))
        moved = MenuFrame((20, 0, 1120, 688), (550, 344), layout, 10.12)
        self.assertEqual(selection.step(moved, frozenset(), False, 10.2, (867, 89)), (None, False, 0))

    def test_delayed_capture_can_confirm_but_an_expired_press_cannot(self):
        bounds = (0, 0, 1100, 688)
        layout = MenuLayout("bag", (((403, 44),),))
        for arrival, expected in ((10.42, True), (10.71, False)):
            with self.subTest(arrival=arrival):
                selection = MenuSelection()
                prior = MenuFrame(bounds, (550, 344), layout, 9.9)
                selection.step(prior, frozenset(), True, 10, (806, 88))
                later = MenuFrame(bounds, (550, 344), layout, arrival-.08)
                _, clicked, _ = selection.step(later, frozenset(), False, arrival, (806, 88))
                self.assertEqual(clicked, expected)

    def test_bag_scroll_only_at_grid_edge_and_blocks_stale_confirm(self):
        selection = MenuSelection()
        layout = MenuLayout("bag", (((403, 44),), ((403, 74),)))
        frame = MenuFrame((0, 0, 1100, 688), (550, 344), layout, 9.9)
        down = frozenset({Button.DPAD_DOWN})
        self.assertEqual(selection.step(frame, down, False, 10, (806, 88)), ((807, 149), False, 0))
        self.assertEqual(selection.step(frame, down, False, 10.2, (807, 149)), ((807, 149), False, -1))
        self.assertEqual(selection.step(frame, frozenset(), True, 10.5, (807, 149)), (None, False, 0))
        later = MenuFrame(frame.bounds, frame.size, layout, 10.55)
        self.assertEqual(selection.step(later, frozenset(), False, 10.6, (807, 149)), (None, False, 0))

    def test_bag_scroll_reanchors_at_the_new_visible_edge_without_clicking(self):
        selection = MenuSelection()
        before = MenuFrame((0, 0, 1100, 688), (550, 344),
                           MenuLayout("bag", (((403, 44),), ((403, 74),))), 9.9)
        down = frozenset({Button.DPAD_DOWN})
        self.assertEqual(selection.step(before, down, False, 10, (807, 149)), ((807, 149), False, -1))
        quick = MenuFrame(before.bounds, before.size, MenuLayout("bag", (((403, 93),),)), 10.08)
        self.assertEqual(selection.preview_scroll_position(quick, 10.09, fast=True), (807, 187))
        unchanged = MenuFrame(before.bounds, before.size, before.layout, 10.22)
        self.assertEqual(selection.step(unchanged, frozenset(), False, 10.25, (0, 0)), (None, False, 0))
        after = MenuFrame(before.bounds, before.size,
                          MenuLayout("bag", (((403, 34),), ((403, 64),), ((403, 94),))), 10.31)
        self.assertEqual(selection.preview_scroll_position(after, 10.34), (807, 189))
        self.assertIsNone(selection.preview_scroll_position(after, 10.35))
        self.assertEqual(selection.step(after, frozenset(), False, 10.35, (0, 0)), ((807, 189), False, 0))
        self.assertEqual(selection.step(after, down, False, 10.5, (0, 0)), ((807, 189), False, -1))

    def test_mouse_reposition_sets_the_next_bag_navigation_origin(self):
        selection = MenuSelection()
        layout = MenuLayout("bag", (((403, 44),), ((403, 74),), ((403, 104),)))
        frame = MenuFrame((0, 0, 1100, 688), (550, 344), layout, 9.9)
        selection.step(frame, frozenset(), False, 10, (807, 209))
        down = frozenset({Button.DPAD_DOWN})
        self.assertEqual(selection.step(frame, down, False, 10.1, (807, 89), sync_cursor=True),
                         ((807, 149), False, 0))

    def test_long_b_exits_menu_once_without_clicking_scene_button(self):
        bounds = (0, 0, 1100, 688)
        frame = MenuFrame(bounds, (550, 344), MenuLayout("dialog", (((405, 196),),)), 9.9)
        with TemporaryDirectory() as directory:
            daemon = Daemon(store=BindingStore(Path(directory)/"bindings.json"))
            daemon.engine.config.menu_navigation = True
            daemon.menu_capture.bag_seen = daemon.menu_capture.latest = frame
            daemon._menu_armed = True
            east = frozenset({Button.EAST})
            # 长按 B 的场景点击在菜单内被清空；短按 B 发一次 Esc 并退出接管。
            tapped, menu_click = daemon._route_menu_input(
                Command(pressed=east), {"context_exit"}, {"phone"}, 10.0
            )
            self.assertIn("close_ui", tapped)
            self.assertNotIn("context_exit", tapped)
            self.assertFalse(menu_click)
            self.assertFalse(daemon._menu_consuming)
            self.assertTrue(daemon._menu_b_exit_latched)
            # 同一次长按不重复退出。
            daemon.menu_capture.bag_seen = daemon.menu_capture.latest = frame
            daemon._menu_armed = True
            tapped, _ = daemon._route_menu_input(
                Command(pressed=east), set(), {"phone"}, 10.02
            )
            self.assertNotIn("close_ui", tapped)
            # 菜单消失后保持长按，不得在探索帧再退出一次。
            daemon.menu_capture.bag_seen = daemon.menu_capture.latest = None
            tapped, _ = daemon._route_menu_input(Command(pressed=east), set(), {"phone"}, 10.03)
            self.assertNotIn("phone", tapped)
            # 松开后可再次退出，默认短按 close_ui 发一次 Esc。
            daemon._route_menu_input(Command(), set(), set(), 10.04)
            self.assertFalse(daemon._menu_b_exit_latched)
            daemon.menu_capture.bag_seen = daemon.menu_capture.latest = frame
            daemon._menu_armed = True
            tapped, _ = daemon._route_menu_input(Command(), {"context_exit"}, set(), 10.05)
            self.assertFalse(tapped)
            tapped, _ = daemon._route_menu_input(Command(), {"close_ui"}, set(), 10.06)
            self.assertIn("close_ui", tapped)

    def test_unstable_bag_keeps_gameplay_actions_suppressed_without_clicking(self):
        bounds = (0, 0, 1100, 688)
        frame = MenuFrame(bounds, (550, 344), MenuLayout("bag", (((403, 44),),)), 9.9)
        with TemporaryDirectory() as directory:
            daemon = Daemon(store=BindingStore(Path(directory)/"bindings.json"))
            daemon.engine.config.menu_navigation = True
            daemon.menu_capture.bag_seen = daemon.menu_capture.latest = frame
            with patch("gamepad.daemon.cursor_pos", return_value=(807, 89)), patch("gamepad.daemon.USER32") as user32:
                daemon._route_menu_input(Command(), set(), set(), 10.0)
                self.assertEqual(daemon._route_menu_input(Command(), {"confirm_click"}, set(), 10.02), (set(), False))
                daemon.menu_capture.latest = None
                daemon.menu_capture.bag_seen = MenuFrame(bounds, frame.size, MenuLayout("bag", ()), 10.26)
                down = frozenset({Button.DPAD_DOWN})
                held = {"meal"}
                self.assertEqual(
                    daemon._route_menu_input(Command(pressed=down, just_pressed=down), {"confirm_click"}, held, 11.45),
                    (set(), False),
                )
                self.assertEqual(held, set())
                daemon.menu_capture.latest = MenuFrame(bounds, frame.size, frame.layout, 11.49)
                self.assertEqual(daemon._route_menu_input(Command(), set(), set(), 11.51), (set(), False))
                user32.SetCursorPos.assert_not_called()
                daemon.menu_capture.bag_seen = daemon.menu_capture.latest = None
                held = {"meal"}
                self.assertEqual(daemon._route_menu_input(Command(), set(), held, 12.2), (set(), False))
                self.assertEqual(held, {"meal"})

    def test_capture_clears_bag_presence_after_two_captured_absences(self):
        capture = MenuCapture()
        bounds = (0, 0, 550, 344)
        bag = MenuLayout("bag", (((403, 44),),))
        image = Image.new("RGB", (550, 344))
        with patch("gamepad.menu_navigation.foreground_game_client", return_value=bounds), \
                patch("PIL.ImageGrab.grab", return_value=image), \
                patch("gamepad.menu_navigation.detect_layout", side_effect=(bag, None, None)):
            capture.sample(True)
            self.assertIsNotNone(capture.bag_seen)
            capture.sample(True)
            self.assertIsNotNone(capture.bag_seen)
            self.assertIsNone(capture.latest)
            capture.sample(True)
            self.assertIsNone(capture.bag_seen)

    def test_bag_direction_waits_briefly_for_a_verified_grid(self):
        bounds = (0, 0, 1100, 688)
        layout = MenuLayout("bag", (((403, 44),), ((403, 74),)))
        frame = MenuFrame(bounds, (550, 344), layout, 9.9)
        with TemporaryDirectory() as directory:
            daemon = Daemon(store=BindingStore(Path(directory)/"bindings.json"))
            daemon.engine.config.menu_navigation = True
            daemon.menu_capture.latest = daemon.menu_capture.bag_seen = frame
            with patch("gamepad.daemon.foreground_game_client", return_value=bounds), \
                    patch("gamepad.daemon.cursor_pos", return_value=(807, 89)), \
                    patch("gamepad.daemon.USER32") as user32:
                daemon._route_menu_input(Command(), set(), set(), 10)
                daemon.menu_capture.latest = None
                down = frozenset({Button.DPAD_DOWN})
                daemon._route_menu_input(Command(pressed=down, just_pressed=down), set(), {"meal"}, 10.1)
                user32.SetCursorPos.assert_not_called()
                daemon.menu_capture.latest = MenuFrame(bounds, frame.size, layout, 10.2)
                daemon._route_menu_input(Command(), set(), set(), 10.25)
                user32.SetCursorPos.assert_called_once_with(807, 149)

    def test_category_navigation_and_single_confirmation(self):
        selection = MenuSelection()
        layout = MenuLayout("bag", (((490, 110),),), ((525, 109), (525, 135)))
        bounds = (0, 0, 1100, 688)
        frame = MenuFrame(bounds, (550, 344), layout, 9.9)
        right, down, left = (frozenset({button}) for button in (Button.DPAD_RIGHT, Button.DPAD_DOWN, Button.DPAD_LEFT))
        self.assertEqual(selection.step(frame, right, False, 10, (980, 220)), ((1051, 219), False, 0))
        self.assertEqual(selection.step(frame, down, False, 10.1, (0, 0)), ((1051, 271), False, 0))
        self.assertEqual(selection.step(frame, down, False, 10.2, (0, 0)), ((1051, 271), False, 0))
        self.assertEqual(selection.step(frame, frozenset(), True, 10.3, (0, 0)), (None, False, 0))
        later = MenuFrame(bounds, frame.size, layout, 10.4)
        self.assertEqual(selection.step(later, frozenset(), False, 10.45, (0, 0)), ((1051, 271), True, 0))
        fresh = MenuFrame(bounds, frame.size, layout, 10.8)
        self.assertEqual(selection.step(fresh, left, False, 10.85, (0, 0)), ((981, 221), False, 0))

    def test_item_keyboard_digits_focus_an_action_without_clicking(self):
        bounds = (0, 0, 1100, 688)
        layout = MenuLayout("bag_item", (((325, 220),), ((325, 245),), ((325, 270),)))
        selection = MenuSelection()
        frame = MenuFrame(bounds, (550, 344), layout, 9.9)
        selection.step(frame, frozenset(), False, 10, (650, 440))
        digit = frozenset({2})
        self.assertEqual(selection.step(frame, frozenset(), False, 10.1, (0, 0), digits=digit),
                         ((651, 491), False, 0))
        self.assertEqual(selection.step(frame, frozenset(), False, 10.2, (0, 0), digits=digit),
                         (None, False, 0))
        self.assertEqual(selection.step(frame, frozenset(), False, 10.25, (0, 0), digits=frozenset({9})),
                         (None, False, 0))
        self.assertEqual(selection.step(frame, frozenset(), True, 10.3, (0, 0)), (None, False, 0))
        fresh = MenuFrame(bounds, frame.size, layout, 10.35)
        self.assertEqual(selection.step(fresh, frozenset(), False, 10.4, (0, 0)), ((651, 491), True, 0))

    def test_plain_dialog_only_confirms_when_the_continue_marker_is_still_present(self):
        layout = MenuLayout("dialog_continue", (((275, 336),),))
        bounds = (0, 0, 1100, 688)
        before = MenuFrame(bounds, (550, 344), layout, 9.9)
        selection = MenuSelection()
        self.assertEqual(
            selection.step(before, frozenset({Button.DPAD_DOWN}), False, 10, (0, 0)), (None, False, 0),
        )
        self.assertEqual(selection.step(before, frozenset(), True, 10.02, (0, 0)), (None, False, 0))
        refreshed = MenuFrame(bounds, before.size, layout, 10.09)
        self.assertEqual(selection.step(refreshed, frozenset(), False, 10.1, (0, 0)), ((551, 673), True, 0))
        selection.reset()
        selection.step(before, frozenset(), True, 10.02, (0, 0))
        choices = MenuFrame(bounds, before.size, MenuLayout("dialog", (((406, 196),),)), 10.09)
        self.assertEqual(selection.step(choices, frozenset(), False, 10.1, (0, 0)), (None, False, 0))

    def test_daemon_only_emits_left_click_on_isolated_menu_confirm(self):
        bounds = (0, 0, 1100, 688)
        layout = MenuLayout("dialog", (((405, 196),), ((412, 221),)))
        with TemporaryDirectory() as directory, patch("gamepad.daemon.game_status", return_value={}):
            daemon = Daemon(store=BindingStore(Path(directory)/"bindings.json"))
            daemon.devices = [Device(0, Kind.XBOX, "Fixture")]
            daemon.engine.config.menu_navigation = True
            daemon.manager.read = Mock(return_value=Reading(connected=True))
            daemon.sink = Mock(active=True, last_send_ok=True)
            daemon.menu_capture.latest = MenuFrame(bounds, (550, 344), layout, 9.9)
            with patch("gamepad.daemon.time.monotonic") as clock, patch(
                "gamepad.daemon.foreground_game_client", return_value=bounds
            ), patch("gamepad.daemon.cursor_pos", return_value=(810, 390)), patch("gamepad.daemon.USER32") as user32:
                clock.return_value = 10.0
                daemon.step(.01)
                daemon.manager.read.return_value = Reading(
                    connected=True, pressed=frozenset({Button.SOUTH}),
                )
                clock.return_value = 10.05
                daemon.step(.01)
                self.assertFalse(daemon.sink.apply_actions.call_args.kwargs["touch_left_tap"])
                daemon.menu_capture.latest = MenuFrame(bounds, (550, 344), layout, 10.08)
                clock.return_value = 10.1
                daemon.step(.01)
                output = daemon.sink.apply_actions.call_args.kwargs
                self.assertTrue(output["touch_left_tap"])
                self.assertFalse(output["allow_any_window"])
                self.assertEqual(output["held_actions"], set())
                self.assertEqual(output["tapped_actions"], frozenset())
                user32.SetCursorPos.assert_called_once_with(811, 393)
                daemon.menu_capture.latest = MenuFrame(
                    bounds, (550, 344), MenuLayout("dialog", ()), 10.2,
                )
                daemon.manager.read.return_value = Reading(connected=True)
                clock.return_value = 10.21
                daemon.step(.01)
                daemon.manager.read.return_value = Reading(
                    connected=True, pressed=frozenset({Button.SOUTH}),
                )
                clock.return_value = 10.24
                daemon.step(.01)
                output = daemon.sink.apply_actions.call_args.kwargs
                self.assertFalse(output["touch_left_tap"])
                self.assertFalse(output["held_actions"])
                self.assertFalse(output["tapped_actions"])

                daemon.menu_capture.latest = MenuFrame(
                    bounds, (550, 344), MenuLayout("bag", (((403, 44),),)), 10.4,
                )
                daemon.manager.read.return_value = Reading(connected=True)
                clock.return_value = 10.41
                daemon.step(.01)
                daemon.manager.read.return_value = Reading(
                    connected=True, pressed=frozenset({Button.DPAD_DOWN}),
                )
                clock.return_value = 10.45
                daemon.step(.01)
                output = daemon.sink.apply_actions.call_args.kwargs
                self.assertEqual(output["tapped_actions"], frozenset({"wheel_down"}))
                self.assertFalse(output["touch_left_tap"])
                self.assertFalse(output["allow_any_window"])


if __name__ == "__main__":
    unittest.main()
