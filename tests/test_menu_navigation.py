import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gamepad.menu_navigation import MenuFrame, MenuLayout, MenuSelection, detect_layout
from gamepad.bindings import BindingStore
from gamepad.daemon import Daemon
from gamepad.model import Button, Device, Kind, Reading


class MenuNavigationTests(unittest.TestCase):
    def test_dialog_requires_option_rows(self):
        image = Image.new("RGB", (550, 344), (70, 136, 177))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((140, 250, 410, 338), radius=25, fill=(236, 234, 212))
        self.assertEqual(detect_layout(image), MenuLayout("dialog", ()))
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
        layout = detect_layout(image)
        self.assertEqual(layout.kind, "bag")
        self.assertEqual(tuple(map(len, layout.rows)), (4,) * 9)

    def test_confirm_waits_for_a_new_frame_and_does_not_repeat(self):
        selection = MenuSelection()
        bounds = (0, 0, 1100, 688)
        layout = MenuLayout("dialog", (((405, 196),), ((412, 221),)))
        frame = MenuFrame(bounds, (550, 344), layout, 9.9)
        self.assertEqual(selection.step(frame, frozenset(), True, 10, (810, 390)), (None, False))
        self.assertEqual(selection.step(frame, frozenset(), False, 10.04, (810, 390)), (None, False))
        later = MenuFrame(bounds, (550, 344), layout, 10.08)
        self.assertEqual(selection.step(later, frozenset(), False, 10.1, (810, 390)), ((811, 393), True))
        self.assertEqual(selection.step(later, frozenset(), False, 10.12, (810, 390)), (None, False))

    def test_new_geometry_cancels_pending_confirm(self):
        selection = MenuSelection()
        layout = MenuLayout("bag", (((403, 44), (433, 44)),))
        before = MenuFrame((0, 0, 1100, 688), (550, 344), layout, 9.9)
        point, click = selection.step(before, frozenset({Button.DPAD_RIGHT}), False, 10, (806, 88))
        self.assertEqual((point, click), ((867, 89), False))
        selection.step(before, frozenset(), True, 10.08, (867, 89))
        moved = MenuFrame((20, 0, 1120, 688), (550, 344), layout, 10.12)
        self.assertEqual(selection.step(moved, frozenset(), False, 10.2, (867, 89)), (None, False))

    def test_delayed_capture_can_confirm_but_an_expired_press_cannot(self):
        bounds = (0, 0, 1100, 688)
        layout = MenuLayout("bag", (((403, 44),),))
        for arrival, expected in ((10.42, True), (10.71, False)):
            with self.subTest(arrival=arrival):
                selection = MenuSelection()
                prior = MenuFrame(bounds, (550, 344), layout, 9.9)
                selection.step(prior, frozenset(), True, 10, (806, 88))
                later = MenuFrame(bounds, (550, 344), layout, arrival-.08)
                _, clicked = selection.step(later, frozenset(), False, arrival, (806, 88))
                self.assertEqual(clicked, expected)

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


if __name__ == "__main__":
    unittest.main()
