"""PetitPad 单元测试：全功能键位与组合键解析、DualSense 触控板双模、原生 HID、多协议发现与本地服务。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gamepad import __version__  # noqa: E402
from gamepad.bindings import (  # noqa: E402
    ACTION_CATALOG,
    BindingStore,
    ChordResolver,
    DEFAULT_BINDINGS,
    normalize_chord,
)
from gamepad.daemon import Daemon, Hub  # noqa: E402
from gamepad.devices import discover, pair_slots  # noqa: E402
from gamepad.engine import Engine, EngineConfig, apply_deadzone  # noqa: E402
from gamepad.hid_native import (  # noqa: E402
    parse_dualshock4_report,
    parse_dualsense_report,
    parse_hid_report,
    parse_switch_pro_report,
    supports_native_hid,
)
from gamepad.model import Button, Kind, Reading  # noqa: E402
from gamepad.profiles import PROFILES, classify, classify_detail, profile_for  # noqa: E402
from gamepad.sink import InputSink  # noqa: E402
from gamepad.touchpad import TouchpadProcessor  # noqa: E402
from gamepad.ui import serve  # noqa: E402


class ProfileTests(unittest.TestCase):
    def test_face_labels_follow_vendor(self):
        self.assertEqual(profile_for(Kind.XBOX).face_labels(), ["A", "B", "X", "Y"])
        self.assertEqual(profile_for(Kind.PLAYSTATION).face_labels(), ["×", "○", "□", "△"])
        self.assertEqual(profile_for(Kind.SWITCH).face_labels(), ["B", "A", "Y", "X"])
        self.assertEqual(profile_for(Kind.GENERIC).face_labels(), ["A", "B", "X", "Y"])

    def test_shoulder_and_trigger_naming(self):
        self.assertEqual(profile_for(Kind.XBOX).glyph(Button.L2).label, "LT")
        self.assertEqual(profile_for(Kind.PLAYSTATION).glyph(Button.L2).label, "L2")
        self.assertEqual(profile_for(Kind.SWITCH).glyph(Button.R2).label, "ZR")
        self.assertEqual(profile_for(Kind.SWITCH).glyph(Button.START).label, "+")

    def test_all_four_profiles_exist(self):
        self.assertEqual(set(PROFILES), {Kind.XBOX, Kind.PLAYSTATION, Kind.SWITCH, Kind.GENERIC})

    def test_classify_vendor_ids(self):
        self.assertEqual(classify(0x054C, 0x0CE6, "")[0], Kind.PLAYSTATION)
        self.assertEqual(classify(0x054C, 0x05C4, "")[1], "DualShock 4 无线控制器")
        self.assertEqual(classify(0x057E, 0x2009, "")[0], Kind.SWITCH)
        self.assertEqual(classify(0x057E, 0x2007, "")[1], "Joy-Con (R)")
        self.assertEqual(classify(0x045E, 0x0B13, "Xbox Wireless Controller")[0], Kind.XBOX)

    def test_classify_third_party_and_domestic_group_under_xbox(self):
        for vid, pid, raw_name, expected_brand in (
            (0x2DC8, 0x0000, "8BitDo Pro 2", "八位堂 8BitDo"),
            (0x0000, 0x0000, "BETOP 北通手柄", "北通 BETOP"),
            (0x0000, 0x0000, "Flydigi Direwolf 4", "飞智 Flydigi"),
            (0x0000, 0x0000, "Flydigi 飞智 八爪鱼", "飞智 Flydigi"),
            (0x3537, 0x0001, "GameSir Cyclone 2", "盖世小鸡 GameSir"),
            (0x352D, 0x0001, "BIGBIG WON Rainbow 2", "墨将 BIGBIG WON"),
            (0x31E3, 0x0001, "GuliKit KK3 Max", "谷粒 GuliKit"),
        ):
            kind, name, vendor, domestic = classify_detail(vid, pid, raw_name)
            self.assertEqual(kind, Kind.XBOX)
            self.assertEqual(name, raw_name)
            self.assertEqual(vendor, expected_brand)
            self.assertTrue(domestic)

        self.assertEqual(classify(0x0000, 0x0000, "Nintendo Switch Pro Controller")[0], Kind.SWITCH)
        self.assertEqual(classify(0x054C, 0x0CE6, "DualSense Wireless Controller")[0], Kind.PLAYSTATION)


class NativeHidParserTests(unittest.TestCase):
    def test_supports_native_hid_table(self):
        self.assertTrue(supports_native_hid(0x054C, 0x0CE6))
        self.assertTrue(supports_native_hid(0x054C, 0x09CC))
        self.assertTrue(supports_native_hid(0x057E, 0x2009))
        self.assertFalse(supports_native_hid(0x045E, 0x0B13))

    def test_dualsense_usb_report_with_touchpad_and_click(self):
        pkt = bytearray(64)
        pkt[0] = 0x01
        pkt[1] = 255
        pkt[2] = 0
        pkt[3] = 128
        pkt[4] = 128
        pkt[5] = 204
        pkt[6] = 51
        pkt[8] = 0x20 | 0x06
        pkt[9] = 0x01 | 0x20
        pkt[10] = 0x01 | 0x02  # PS + Touchpad click
        # Touchpad finger 0 active (bit7=0, id=5), x=960 (~0.5), y=540 (~0.5)
        x_raw, y_raw = 960, 540
        pkt[33] = 0x05
        pkt[34] = x_raw & 0xFF
        pkt[35] = ((x_raw >> 8) & 0x0F) | ((y_raw & 0x0F) << 4)
        pkt[36] = (y_raw >> 4) & 0xFF
        pkt[37] = 0x80  # finger 1 untouched
        pkt[53] = 0x08
        res = parse_dualsense_report(bytes(pkt))
        self.assertIsNotNone(res)
        reading, battery = res
        self.assertEqual(reading.kind, Kind.PLAYSTATION)
        self.assertIn(Button.SOUTH, reading.pressed)
        self.assertIn(Button.TOUCHPAD, reading.pressed)
        self.assertTrue(reading.touch_active)
        self.assertEqual(reading.touch_id, 5)
        self.assertAlmostEqual(reading.touch_x, 0.5, places=2)
        self.assertAlmostEqual(reading.touch_y, 0.5, places=2)
        self.assertFalse(reading.touch2_active)
        self.assertEqual(battery, 85)

    def test_dualsense_bluetooth_report_with_touchpad(self):
        pkt = bytearray(78)
        pkt[0] = 0x31
        pkt[2] = 0
        pkt[3] = 255
        pkt[4] = 128
        pkt[5] = 128
        pkt[6] = 255
        pkt[7] = 0
        pkt[9] = 0x80 | 0x00
        pkt[10] = 0x02
        pkt[11] = 0x02  # Touchpad click
        x_raw, y_raw = 1919, 0
        pkt[34] = 0x09  # active finger 0, id 9
        pkt[35] = x_raw & 0xFF
        pkt[36] = ((x_raw >> 8) & 0x0F) | ((y_raw & 0x0F) << 4)
        pkt[37] = (y_raw >> 4) & 0xFF
        pkt[54] = 0x06
        res = parse_hid_report(0x054C, 0x0CE6, bytes(pkt))
        self.assertIsNotNone(res)
        reading, battery = res
        self.assertIn(Button.NORTH, reading.pressed)
        self.assertIn(Button.TOUCHPAD, reading.pressed)
        self.assertTrue(reading.touch_active)
        self.assertAlmostEqual(reading.touch_x, 1.0, places=2)
        self.assertAlmostEqual(reading.touch_y, 0.0, places=2)
        self.assertEqual(battery, 65)

    def test_dualshock4_usb_report_parsing(self):
        pkt = bytearray(64)
        pkt[0] = 0x01
        pkt[1] = 128
        pkt[2] = 128
        pkt[3] = 255
        pkt[4] = 0
        pkt[5] = 0x40 | 0x02
        pkt[6] = 0x10
        pkt[7] = 0x02  # touchpad click
        pkt[8] = 128
        pkt[9] = 255
        res = parse_dualshock4_report(bytes(pkt))
        self.assertIsNotNone(res)
        reading, _ = res
        self.assertIn(Button.EAST, reading.pressed)
        self.assertIn(Button.TOUCHPAD, reading.pressed)

    def test_switch_pro_full_0x30_and_simple_0x3f_parsing(self):
        pkt30 = bytearray(49)
        pkt30[0] = 0x30
        pkt30[2] = 0x60
        pkt30[3] = 0x08 | 0x80
        pkt30[4] = 0x02 | 0x10
        pkt30[5] = 0x02 | 0x40
        pkt30[6], pkt30[7], pkt30[8] = 0x00, 0x08, 0x80
        pkt30[9], pkt30[10], pkt30[11] = 0x00, 0x08, 0x80
        res30 = parse_switch_pro_report(bytes(pkt30))
        self.assertIsNotNone(res30)
        reading, battery = res30
        self.assertEqual(reading.kind, Kind.SWITCH)
        self.assertIn(Button.EAST, reading.pressed)
        self.assertEqual(battery, 75)

        pkt3f = bytearray(12)
        pkt3f[0] = 0x3F
        pkt3f[1] = 0x01 | 0x10
        pkt3f[3] = 0x04
        pkt3f[4:6] = (65535).to_bytes(2, "little")
        pkt3f[6:8] = (32768).to_bytes(2, "little")
        pkt3f[8:10] = (32768).to_bytes(2, "little")
        pkt3f[10:12] = (32768).to_bytes(2, "little")
        res3f = parse_hid_report(0x057E, 0x2009, bytes(pkt3f))
        self.assertIsNotNone(res3f)
        self.assertIn(Button.SOUTH, res3f[0].pressed)


class BindingsAndChordTests(unittest.TestCase):
    def test_all_20_petit_planet_actions_have_defaults(self):
        self.assertEqual(len(ACTION_CATALOG), 20)
        for spec in ACTION_CATALOG:
            self.assertTrue(DEFAULT_BINDINGS[spec.id])

    def test_chord_suppresses_plain_key_and_modifier_solo_tap(self):
        resolver = ChordResolver()
        # 1) 单按十字键上 -> 触发地图 (map)
        f1 = resolver.step(frozenset({Button.DPAD_UP}), DEFAULT_BINDINGS)
        self.assertIn("map", f1.tapped_actions)
        self.assertNotIn("starbay", f1.tapped_actions)
        resolver.step(frozenset(), DEFAULT_BINDINGS)

        # 2) 按住 LB/L1，再按十字键上 -> 仅触发星湾 (starbay)，绝不触发 map
        f2 = resolver.step(frozenset({Button.L1}), DEFAULT_BINDINGS)
        self.assertEqual(f2.tapped_actions, frozenset())
        f3 = resolver.step(frozenset({Button.L1, Button.DPAD_UP}), DEFAULT_BINDINGS)
        self.assertIn("starbay", f3.tapped_actions)
        self.assertNotIn("map", f3.tapped_actions)

        # 3) 先松开 LB/L1、十字键上仍按着 -> 绝不误触 map，也不触发 LB 单按 stow_tool
        f4 = resolver.step(frozenset({Button.DPAD_UP}), DEFAULT_BINDINGS)
        self.assertEqual(f4.tapped_actions, frozenset())
        f5 = resolver.step(frozenset(), DEFAULT_BINDINGS)
        self.assertEqual(f5.tapped_actions, frozenset())

        # 4) 单独短按并松开 LB/L1（期间未按其他键）-> 触发快速收起工具 (stow_tool)
        resolver.step(frozenset({Button.L1}), DEFAULT_BINDINGS)
        f6 = resolver.step(frozenset(), DEFAULT_BINDINGS)
        self.assertIn("stow_tool", f6.tapped_actions)

    def test_binding_store_persists_resolves_conflicts_and_resets(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bindings.json"
            store = BindingStore(path=path)
            self.assertEqual(normalize_chord("L1 + DPAD_UP"), "l1+dpad_up")
            # 把 starbay 改成 dpad_up（原 map 的键位），应自动解除 map 冲突并落盘
            store.update({"starbay": "dpad_up"}, {"up": "guidebook"})
            self.assertEqual(store.bindings["starbay"], "dpad_up")
            self.assertEqual(store.bindings["map"], "")
            self.assertEqual(store.touchpad_swipes["up"], "guidebook")

            reloaded = BindingStore(path=path)
            self.assertEqual(reloaded.bindings["starbay"], "dpad_up")
            self.assertEqual(reloaded.touchpad_swipes["up"], "guidebook")

            reloaded.reset()
            self.assertEqual(reloaded.bindings["starbay"], "l1+dpad_up")
            self.assertEqual(reloaded.bindings["map"], "dpad_up")


class TouchpadTests(unittest.TestCase):
    def test_four_way_ghost_of_tsushima_swipes(self):
        tp = TouchpadProcessor()
        self.assertEqual(tp.mode, "gesture")
        # 上滑 (y: 0.7 -> 0.4) -> 触发一次 up，持续上滑不重复连发
        tp.step(Reading(connected=True, touch_active=True, touch_x=0.5, touch_y=0.7, touch_id=1), now=1.0)
        ev = tp.step(Reading(connected=True, touch_active=True, touch_x=0.5, touch_y=0.4, touch_id=1), now=1.05)
        self.assertEqual(ev.swipe, "up")
        ev2 = tp.step(Reading(connected=True, touch_active=True, touch_x=0.5, touch_y=0.2, touch_id=1), now=1.10)
        self.assertEqual(ev2.swipe, "")
        tp.step(Reading(connected=True, touch_active=False), now=1.15)

        # 左滑 (x: 0.7 -> 0.35) -> 触发 left
        tp.step(Reading(connected=True, touch_active=True, touch_x=0.7, touch_y=0.5, touch_id=2), now=1.2)
        ev3 = tp.step(Reading(connected=True, touch_active=True, touch_x=0.35, touch_y=0.5, touch_id=2), now=1.25)
        self.assertEqual(ev3.swipe, "left")

    def test_click_toggles_mouse_mode_and_split_left_right_taps(self):
        tp = TouchpadProcessor()
        # 物理按下触控板 -> 切入鼠标模式
        ev = tp.step(Reading(connected=True, pressed=frozenset({Button.TOUCHPAD})), now=2.0)
        self.assertEqual(ev.mode, "mouse")
        self.assertTrue(ev.mode_changed)
        tp.step(Reading(connected=True), now=2.05)

        # 单指滑动 -> 输出鼠标位移，抬手时不误判成轻点
        tp.step(Reading(connected=True, touch_active=True, touch_x=0.3, touch_y=0.5, touch_id=10), now=2.1)
        move_ev = tp.step(Reading(connected=True, touch_active=True, touch_x=0.45, touch_y=0.55, touch_id=10), now=2.15)
        self.assertGreater(move_ev.mouse_dx, 50.0)
        self.assertGreater(move_ev.mouse_dy, 10.0)
        lift_after_drag = tp.step(Reading(connected=True, touch_active=False), now=2.2)
        self.assertFalse(lift_after_drag.mouse_left_tap)
        self.assertFalse(lift_after_drag.mouse_right_tap)

        # 轻点左半触控板 (x=0.25) -> 鼠标左键点击
        tp.step(Reading(connected=True, touch_active=True, touch_x=0.25, touch_y=0.5, touch_id=11), now=2.5)
        tap_l = tp.step(Reading(connected=True, touch_active=False), now=2.58)
        self.assertTrue(tap_l.mouse_left_tap)
        self.assertFalse(tap_l.mouse_right_tap)

        # 轻点右半触控板 (x=0.78) -> 鼠标右键点击
        tp.step(Reading(connected=True, touch_active=True, touch_x=0.78, touch_y=0.5, touch_id=12), now=2.7)
        tap_r = tp.step(Reading(connected=True, touch_active=False), now=2.78)
        self.assertTrue(tap_r.mouse_right_tap)
        self.assertFalse(tap_r.mouse_left_tap)

        # 再次物理按下触控板 -> 切回快捷手势模式
        back = tp.step(Reading(connected=True, pressed=frozenset({Button.TOUCHPAD})), now=3.0)
        self.assertEqual(back.mode, "gesture")
        self.assertTrue(back.mode_changed)


class EngineTests(unittest.TestCase):
    def test_deadzone_stretches_to_edge(self):
        self.assertEqual(apply_deadzone(0.1, 0.18), 0.0)
        self.assertAlmostEqual(apply_deadzone(1.0, 0.18), 1.0)
        self.assertLess(apply_deadzone(0.5, 0.18), 0.5)
        self.assertAlmostEqual(apply_deadzone(-1.0, 0.18), -1.0)

    def test_edges_are_reported_once(self):
        engine = Engine()
        first = engine.step(Reading(connected=True, pressed=frozenset({Button.SOUTH})))
        self.assertEqual(first.just_pressed, frozenset({Button.SOUTH}))
        second = engine.step(Reading(connected=True, pressed=frozenset({Button.SOUTH})))
        self.assertEqual(second.just_pressed, frozenset())
        third = engine.step(Reading(connected=True))
        self.assertEqual(third.just_released, frozenset({Button.SOUTH}))

    def test_trigger_becomes_button_and_stick_sprint(self):
        command = Engine().step(Reading(connected=True, left_trigger=0.8, left_y=0.95))
        self.assertIn(Button.L2, command.pressed)
        self.assertTrue(command.sprint)

    def test_disconnect_releases_everything(self):
        engine = Engine()
        engine.step(Reading(connected=True, pressed=frozenset({Button.NORTH})))
        command = engine.step(Reading(connected=False))
        self.assertEqual(command.just_released, frozenset({Button.NORTH}))

    def test_config_sensitivity_invert_and_nintendo_confirm_swap(self):
        cfg = EngineConfig(look_sensitivity=1.5, invert_y=True, nintendo_confirm_east=True)
        engine = Engine(config=cfg)
        cmd = engine.step(
            Reading(connected=True, kind=Kind.SWITCH, pressed=frozenset({Button.EAST}), right_y=1.0)
        )
        self.assertIn(Button.SOUTH, cmd.pressed)
        self.assertNotIn(Button.EAST, cmd.pressed)
        self.assertAlmostEqual(cmd.look_y, -1.5, places=2)

    def test_sink_non_blocking_tap_pulse_releases_after_window(self):
        sink = InputSink()
        sent_events: list[tuple[str, int | str, bool]] = []
        sink._key = lambda vk, down: sent_events.append(("key", vk, down))
        sink._mouse_button = lambda which, down: sent_events.append(("mouse", which, down))
        sink._move = lambda dx, dy: None

        sink.apply_actions(
            move_x=0, move_y=0, look_x=0, look_y=0,
            held_actions=frozenset({"tool_wheel"}),
            tapped_actions=frozenset({"sprint"}),
            allow_any_window=True, now=10.0,
        )
        # Tab 按住，鼠标右键点按脉冲按下
        self.assertIn(("key", 0x09, True), sent_events)
        self.assertIn(("mouse", "right", True), sent_events)

        # 60ms 后点按脉冲自动释放，按住键松开后也释放
        sink.apply_actions(
            move_x=0, move_y=0, look_x=0, look_y=0,
            held_actions=frozenset(),
            tapped_actions=frozenset(),
            allow_any_window=True, now=10.06,
        )
        self.assertIn(("mouse", "right", False), sent_events)
        self.assertIn(("key", 0x09, False), sent_events)


class DeviceTests(unittest.TestCase):
    def test_sony_and_nintendo_pads_are_paired_first(self):
        pads = [
            {"vid": 0x045E, "pid": 0x0B12, "product": "Xbox Controller"},
            {"vid": 0x054C, "pid": 0x0CE6, "product": "DualSense"},
        ]
        pairs = pair_slots([0, 1], pads)
        self.assertEqual(pairs[0]["vid"], 0x045E)
        self.assertEqual(pairs[1]["vid"], 0x054C)

    def test_unmatched_slots_get_best_effort_pairing(self):
        pairs = pair_slots([2], [{"vid": 0x054C, "pid": 0x0CE6, "product": "Wireless Controller"}])
        self.assertEqual(pairs[2]["vid"], 0x054C)

    def test_no_slots_and_no_hid_means_no_devices(self):
        class EmptyBackend:
            def state(self, index):
                return None

        self.assertEqual(discover(EmptyBackend(), hid_pads=[]), [])

    def test_native_hid_dualsense_and_switch_discovered_without_xinput(self):
        class EmptyBackend:
            def state(self, index):
                return None

        pads = [
            {"vid": 0x054C, "pid": 0x0CE6, "product": "Wireless Controller", "path": r"\\?\hid#ds5"},
            {"vid": 0x057E, "pid": 0x2009, "product": "Pro Controller", "path": r"\\?\hid#pro"},
        ]
        devices = discover(EmptyBackend(), hid_pads=pads)
        self.assertEqual(len(devices), 2)
        self.assertEqual(devices[0].kind, Kind.PLAYSTATION)
        self.assertTrue(devices[0].native_hid)
        self.assertEqual(devices[1].kind, Kind.SWITCH)
        self.assertTrue(devices[1].native_hid)


class DaemonAndApiTests(unittest.TestCase):
    def test_ui_server_supports_custom_bindings_capture_and_touchpad_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BindingStore(path=Path(tmp) / "bindings.json")
            hub = Hub()
            daemon = Daemon(hub=hub, fps=60, store=store)
            server = serve(hub, port=0)
            port = server.server_address[1]
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as resp:
                    body = resp.read().decode("utf-8")
                self.assertIn("window.__BOOT__=", body)
                self.assertNotIn("<!--BOOT-->", body)

                def _post(endpoint: str, data: dict) -> dict:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}{endpoint}",
                        data=json.dumps(data).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                self.assertFalse(_post("/api/toggle", {"enabled": False})["enabled"])
                self.assertFalse(daemon.enabled)
                cfg_res = _post("/api/config", {"touchpad_sensitivity": 1.4, "auto_alt_mouse_mode": True})
                self.assertEqual(cfg_res["config"]["touchpad_sensitivity"], 1.4)
                self.assertTrue(daemon.engine.config.auto_alt_mouse_mode)

                bind_res = _post("/api/bindings", {"bindings": {"starbay": "r1+dpad_left"}, "touchpad_swipes": {"up": "starbay"}})
                self.assertEqual(bind_res["bindings"]["starbay"], "r1+dpad_left")
                self.assertEqual(bind_res["touchpad_swipes"]["up"], "starbay")

                self.assertEqual(_post("/api/touchpad/mode", {"mode": "mouse"})["mode"], "mouse")
                self.assertTrue(_post("/api/capture", {"active": True})["capture_active"])
                self.assertFalse(_post("/api/capture", {"active": False})["capture_active"])

                rst = _post("/api/bindings/reset", {})
                self.assertEqual(rst["bindings"]["starbay"], "l1+dpad_up")
                self.assertIn("devices", _post("/api/rescan", {}))
                self.assertIn("ok", _post("/api/rumble", {"strength": 0.3}))
                self.assertFalse(hub.stop_event.is_set())
                self.assertTrue(_post("/api/shutdown", {})["ok"])
                self.assertTrue(hub.stop_event.wait(timeout=2.0))
            finally:
                server.shutdown()
                server.server_close()


class AssetTests(unittest.TestCase):
    def test_ui_has_three_native_controller_illustrations(self):
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        for token in ("XBOX_BODY", "PS_BODY", "SWITCH_BODY", "psSymbol", "pressedRing", "<!--BOOT-->"):
            self.assertIn(token, html)
        for symbol in ("triangle", "circle", "square", "cross"):
            self.assertIn(symbol, html)
        self.assertIn("color-scheme:light", html)
        self.assertNotIn("MaaPetit", html)

    def test_no_legacy_automation_files_left(self):
        skip = {".venv", "build", "dist", "__pycache__"}
        files = {
            p.name
            for p in ROOT.rglob("*")
            if p.is_file() and not (skip & set(p.relative_to(ROOT).parts))
        }
        for legacy in ("interface.json", "Fishing.json", "Cooking.json", "Presets.json",
                       "beacon_nav.py", "claim_tasks.py"):
            self.assertNotIn(legacy, files)

    def test_version_is_set(self):
        self.assertTrue(__version__)


if __name__ == "__main__":
    unittest.main(verbosity=2)
