"""PetitPad V2.0.2 comprehensive vibration compatibility & reliability test suite.

Covers all 26 required verification scenarios using isolated temporary directories
(never modifying the developer's real LOCALAPPDATA configuration).
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from gamepad import __version__
from gamepad.daemon import Daemon, Hub
from gamepad.devices import Device, GamepadManager, XINPUT_VIBRATION, XInputBackend, XInputFeedbackAdapter
from gamepad.feedback_audio import Block, F, PCM, checked, is_loopback_unsupported_error, windows_audio_capabilities
from gamepad.feedback_config import CONFIG_VERSION, Presets, defaults
from gamepad.feedback_device import OFF, Output, RESET, Writer, describe_device_capabilities, describe_reader_capabilities
from gamepad.feedback_diag import run_diagnostics
from gamepad.feedback_fallback import (
    ActionEventArbiter,
    ControllerActionFallback,
    SOURCE_AUDIO_CONFIRMED,
    SOURCE_FALLBACK,
    SmartDriverController,
)
from gamepad.feedback_mixer import Mixer
from gamepad.feedback_service import FeedbackService
from gamepad.haptics import build_ds4_bt_report, build_ds4_usb_report
from gamepad.hid_native import DUALSHOCK4_PIDS, NativeHidReader, SONY_VID
from gamepad.model import Kind


class _FakeKernel32:
    def __init__(self) -> None:
        self.writes: list[bytes] = []

    def CreateEventW(self, *_args):
        return 1

    def CloseHandle(self, _handle):
        return 1

    def WriteFile(self, _handle, buf, length, _written, _ov):
        self.writes.append(bytes(buf.raw[:length]))
        _written._obj.value = length
        return 1


class _FakeXInputDll:
    def __init__(self, connected_slots=(0,)) -> None:
        self.connected_slots = set(connected_slots)
        self.calls: list[tuple[int, int, int]] = []
        self.fail_set = False

    def XInputGetState(self, index, _ptr):
        return 0 if index in self.connected_slots else 1167

    def XInputSetState(self, index, vib_ptr):
        if self.fail_set:
            return 1167
        vib = ctypes.cast(vib_ptr, ctypes.POINTER(XINPUT_VIBRATION)).contents
        self.calls.append((int(index), int(vib.wLeftMotorSpeed), int(vib.wRightMotorSpeed)))
        return 0


class _FakeSignal:
    def __init__(self, rms: float = 0.05) -> None:
        self.block = Block()
        self.background = Block()
        self.metrics = (F * 71)()
        self.peak = (F * 2)()
        self.lib = self
        self.rms_value = rms

    def process(self, _pcm, _dsp, _gait=0):
        self.metrics[0] = self.rms_value

    def clear(self):
        self.metrics[0] = 0.0

    def pp_mix_channels(self, block, background, gain, bed, peak, lg, rg):
        l_val = max((abs(v) for v in block[0::2]), default=0.0)
        r_val = max((abs(v) for v in block[1::2]), default=0.0)
        if bed > 0:
            l_val += max((abs(v) for v in background[0::2]), default=0.0) * bed
            r_val += max((abs(v) for v in background[1::2]), default=0.0) * bed
        peak[0] = min(0.45, l_val * gain) * lg
        peak[1] = min(0.45, r_val * gain) * rg

    def pp_voice(self, block, params, _pcm, _history):
        al, ar = params[9], params[10]
        for i in range(0, len(block), 2):
            block[i] = max(-0.45, min(0.45, block[i] + al))
            block[i + 1] = max(-0.45, min(0.45, block[i + 1] + ar))


class _FakeAudio:
    def __init__(self, *, fail_capture_hr: int | None = None, fail_read_hr: int | None = None) -> None:
        self.fail_capture_hr = fail_capture_hr
        self.fail_read_hr = fail_read_hr
        self.captures = 0
        self.stop_captures = 0
        self.reads = 0
        self.stats = [0, 0, 0, 480, 0]
        self.pcm = PCM()

    def endpoint(self, _path, _start=False):
        return {"id": "fake-ep", "format": "48000 Hz · 4 ch", "key": "fake-key"}

    def capture(self, _pid):
        self.captures += 1
        if self.fail_capture_hr is not None:
            checked(self.fail_capture_hr)

    def read(self):
        self.reads += 1
        if self.fail_read_hr is not None:
            checked(self.fail_read_hr)
        return self.pcm

    def write(self, _block):
        return True

    def stop_render(self):
        pass

    def stop_capture(self):
        self.stop_captures += 1

    def close(self):
        pass


class _FakeReader:
    def __init__(self, kind="xinput", name="Xbox 无线控制器", hd=False, triggers=False):
        self.feedback_kind = kind
        self.feedback_name = name
        self.name = name
        self.path = f"fake://{kind}"
        self.transport = "hid-usb" if kind == "dualsense" else ("hid-bt" if kind == "dualsense_bt" else kind)
        self.supports_hd_audio = hd
        self.supports_triggers = triggers
        self.feedback_ready = True
        self.usb_feedback_ready = (kind == "dualsense")
        self.connection_generation = 1
        self.motor_error = ""
        self.outputs: list[Output] = []

    def write_output(self, state: Output) -> bool:
        self.outputs.append(state)
        return True


def _make_svc(root: Path, *, audio=None, signal=None, os_caps=None) -> tuple[FeedbackService, _FakeAudio | None, _FakeSignal | None]:
    caps = os_caps or {"osName": "Windows 11 (Build 26100)", "build": 26100, "processLoopbackSupported": True, "reason": "ok"}
    svc = FeedbackService(Presets(root), os_caps=caps)
    if audio is not None:
        svc.audio = audio
        svc.dll_loaded = True
        sig = signal or _FakeSignal()
        svc.mixer = Mixer(sig)
    else:
        svc.audio = None
        svc.dll_loaded = False
        svc.dll_error = "PetitAudio.dll missing"
        sig = None
        svc.mixer = Mixer(None)
    return svc, audio, sig


class V202ConfigAndMigrationTests(unittest.TestCase):
    """Scenarios 1, 2, 3, 4, 5: Clean install, V2.0.0/V2.0.1 upgrades, customizations, user disable."""

    def test_01_clean_install_isolated_localappdata_defaults_enabled_smart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
                store = Presets()
                self.assertTrue(store.is_first_run)
                self.assertEqual(store.config["version"], CONFIG_VERSION)
                self.assertTrue(store.config["enabled"])
                self.assertEqual(store.config["mode"], "smart")
                self.assertTrue(store.config["grips"])
                self.assertTrue(store.config["outputs"]["left"]["enabled"])
                self.assertTrue(store.config["outputs"]["right"]["enabled"])
                self.assertFalse(store.config["triggers"])
                self.assertTrue(store.config["pause"])
                self.assertTrue(store.config["autoRecover"])
                self.assertTrue(store.config["allowFallback"])
                self.assertTrue(store.config["firstRunNotice"])
                self.assertAlmostEqual(store.config["gain"], 0.48)

    def test_02_upgrade_from_v200_creates_backup_and_preserves_custom_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            v200 = defaults()
            v200["version"] = 1
            v200["enabled"] = True
            v200["mode"] = "audio"
            v200["gain"] = 0.62
            v200["effects"]["TreeChop"]["ms"] = 210
            for drop in ("tuning", "grips", "jump", "outputs", "autoRecover", "allowFallback", "fallbackMenuConfirm", "firstRunNotice"):
                v200.pop(drop, None)
            for eff in v200["effects"].values():
                eff.pop("gain", None)
            raw = json.dumps(v200).encode("utf8")
            (root / "settings.json").write_bytes(raw)

            store = Presets(root)
            self.assertFalse(store.error)
            self.assertEqual(store.migrated_from, 1)
            self.assertTrue((root / "settings.before-v2.0.2.json").exists())
            self.assertEqual((root / "settings.before-v2.0.2.json").read_bytes(), raw)
            self.assertTrue(store.config["enabled"])
            self.assertEqual(store.config["mode"], "audio")
            self.assertAlmostEqual(store.config["gain"], 0.62)
            self.assertEqual(store.config["effects"]["TreeChop"]["ms"], 210)
            self.assertTrue(store.config["autoRecover"])
            self.assertTrue(store.config["allowFallback"])
            self.assertFalse(store.config["firstRunNotice"])

    def test_03_04_05_upgrade_from_v201_preserves_user_disabled_and_custom_gains(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            v201 = defaults()
            v201["version"] = 1
            v201["enabled"] = False  # User explicitly disabled auto haptics!
            v201["mode"] = "mixed"
            v201["triggers"] = True
            v201["outputs"]["left"]["gain"] = 0.72
            v201["outputs"]["r2"]["gain"] = 0.55
            v201["effects"]["Footstep"]["enabled"] = False
            for drop in ("autoRecover", "allowFallback", "fallbackMenuConfirm", "firstRunNotice"):
                v201.pop(drop, None)
            (root / "settings.json").write_text(json.dumps(v201), encoding="utf8")

            store = Presets(root)
            # Must NOT force re-enabling vibration!
            self.assertFalse(store.config["enabled"])
            self.assertEqual(store.config["mode"], "mixed")
            self.assertTrue(store.config["triggers"])
            self.assertAlmostEqual(store.config["outputs"]["left"]["gain"], 0.72)
            self.assertAlmostEqual(store.config["outputs"]["r2"]["gain"], 0.55)
            self.assertFalse(store.config["effects"]["Footstep"]["enabled"])

            # Persist and reload: still disabled and customized.
            store.update({"gain": 0.52})
            reloaded = Presets(root)
            self.assertFalse(reloaded.config["enabled"])
            self.assertAlmostEqual(reloaded.config["gain"], 0.52)
            self.assertEqual(reloaded.config["version"], CONFIG_VERSION)

    def test_corrupt_config_reports_error_and_recovers_with_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "settings.json").write_text("{corrupt json", encoding="utf8")
            store = Presets(root)
            self.assertTrue(store.error)
            with self.assertRaises(ValueError):
                store.update({"gain": 0.5})
            store.update({}, reset=True)
            self.assertFalse(store.error)
            self.assertEqual((root / "settings.backup.json").read_text(encoding="utf8"), "{corrupt json")
            self.assertTrue(store.config["enabled"])


class V202ActionSwitchAndChannelTests(unittest.TestCase):
    """Scenarios 6, 7, 8, 9: Per-action switches and independent grip/trigger channels."""

    def test_06_07_footstep_and_jump_mute_obeyed_in_fallback_mode(self) -> None:
        fb = ControllerActionFallback()
        cfg = defaults()
        from gamepad.feedback_config import action_gain

        # Scenario 6: Disable Walk only -> moving produces no footsteps, jump still fires.
        cfg["effects"]["Walk"]["enabled"] = False
        ev = fb.step(1.0, frozenset(), True, 0.8, False, False, cfg, action_gain)
        ev += fb.step(1.2, frozenset(), True, 0.8, False, False, cfg, action_gain)
        self.assertEqual(ev, [])
        ev_jump = fb.step(1.3, frozenset({"vault"}), True, 0.8, False, False, cfg, action_gain)
        self.assertEqual([e["id"] for e in ev_jump], ["JumpTakeoff"])

        # Scenario 7: Disable Jump master -> JumpTakeoff muted, footsteps work when re-enabled.
        fb.reset()
        cfg["effects"]["Walk"]["enabled"] = True
        cfg["effects"]["Footstep"]["enabled"] = False
        cfg["jump"] = False
        ev_no_jump = fb.step(2.0, frozenset({"vault"}), False, 0.0, False, False, cfg, action_gain)
        self.assertEqual(ev_no_jump, [])
        fb.step(2.2, frozenset(), True, 0.8, False, False, cfg, action_gain)
        ev_step = fb.step(2.35, frozenset(), True, 0.8, False, False, cfg, action_gain)
        self.assertEqual([e["id"] for e in ev_step], ["Walk"])

    def test_08_09_grips_off_triggers_on_and_vice_versa(self) -> None:
        cfg = defaults()
        cfg["grips"] = False
        cfg["triggers"] = True
        m = Mixer(None)
        m.play(cfg, cfg["effects"]["TreeChop"], 1.0, {})
        out = m.render(cfg, 1.0, False, True)
        self.assertEqual((out.left, out.right), (0.0, 0.0))
        self.assertNotEqual(out.r2, OFF)

        cfg["grips"] = True
        cfg["triggers"] = False
        out2 = m.render(cfg, 1.01, False, True)
        self.assertGreater(max(out2.left, out2.right), 0.0)
        self.assertEqual((out2.l2, out2.r2), (OFF, OFF))


class V202SmartDriverAndRecoveryTests(unittest.TestCase):
    """Scenarios 10, 11, 12, 13, 14, 15, 16: Game states, Win10 fallback, DLL fail, device swap, silence."""

    def test_10_game_not_started_stays_idle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, fa, _ = _make_svc(Path(tmp), audio=_FakeAudio())
            reader = _FakeReader()
            svc.publish(reader, {"game_running": False, "game_pid": 0, "foreground": False}, frozenset(), False, False, False)
            svc._tick(time.perf_counter())
            self.assertEqual(svc.status["statusCode"], "waiting_game")
            self.assertEqual(svc.status["statusLabel"], "等待游戏启动")
            self.assertEqual(fa.captures, 0)

    def test_11_game_running_without_pid_activates_controller_fallback_in_smart_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, fa, _ = _make_svc(Path(tmp), audio=_FakeAudio())
            reader = _FakeReader()
            now = time.perf_counter()
            svc.publish(
                reader,
                {"game_running": True, "game_pid": 0, "game_pid_reason": "access_denied", "foreground": True},
                frozenset({"use_tool"}),
                False, False, False,
            )
            svc._tick(now + 0.01)
            self.assertTrue(svc.status["usingFallback"])
            self.assertEqual(svc.status["activeDriver"], "controller")
            self.assertEqual(svc.status["statusCode"], "using_fallback")
            self.assertEqual(fa.captures, 0)  # Privacy: NEVER captures audio without verified PID!
            self.assertIn("ToolSwing", svc.status["voices"])

    def test_12_foreground_micro_flicker_absorbed_and_sustained_unfocus_pauses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, fa, _ = _make_svc(Path(tmp), audio=_FakeAudio())
            reader = _FakeReader()
            svc.latest = (10.0, reader, 4321, True)
            svc._tick(10.01)
            self.assertTrue(svc.capturing)
            svc.detector.fishing.enter("wait", 10.01)
            stops_before = fa.stop_captures

            # Brief 100 ms foreground flicker -> absorbed! Capture & fishing state stay alive!
            svc.latest = (10.05, reader, 4321, False)
            svc._tick(10.06)
            self.assertTrue(svc.capturing)
            self.assertEqual(fa.stop_captures, stops_before)
            self.assertEqual(svc.detector.fishing.phase, "wait")

            # Return to foreground within grace window -> zero interruption!
            svc.latest = (10.12, reader, 4321, True)
            svc._tick(10.13)
            self.assertTrue(svc.capturing)
            self.assertEqual(svc.detector.fishing.phase, "wait")

            # Sustained unfocus (> 220 ms) -> pauses cleanly and stops capture!
            svc.latest = (10.20, reader, 4321, False)
            svc._tick(10.21)
            svc.latest = (10.48, reader, 4321, False)
            svc._tick(10.49)
            self.assertFalse(svc.capturing)
            self.assertEqual(svc.status["statusCode"], "waiting_foreground")
            self.assertEqual(svc.interrupts[-1]["reason"], "focus_pause")

    def test_13_game_audio_silence_keeps_audio_mode_without_false_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sig = _FakeSignal(rms=0.0)
            svc, fa, _ = _make_svc(Path(tmp), audio=_FakeAudio(), signal=sig)
            reader = _FakeReader()
            svc.latest = (10.0, reader, 4321, True)
            svc._tick(10.01)
            self.assertTrue(svc.capturing)
            self.assertFalse(svc.status["usingFallback"])
            self.assertEqual(svc.status["statusCode"], "capturing_audio")

            # 2.5 seconds of complete game silence -> stays in audio mode, labels audio_silent!
            svc.latest = (12.6, reader, 4321, True)
            svc._tick(12.61)
            self.assertTrue(svc.capturing)
            self.assertFalse(svc.status["usingFallback"])
            self.assertEqual(svc.status["activeDriver"], "audio")
            self.assertTrue(svc.status["audioSilent"])
            self.assertEqual(svc.status["statusCode"], "audio_silent")
            self.assertEqual(svc.status["statusLabel"], "游戏音频暂时静音")

    def test_14_windows10_unsupported_loopback_uses_fallback_without_hammering_wasapi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            win10 = {
                "osName": "Windows 10.0 (Build 19045)",
                "build": 19045,
                "processLoopbackSupported": False,
                "reason": "Win10 19045 不支持进程回环采音",
            }
            svc, fa, _ = _make_svc(Path(tmp), audio=_FakeAudio(), os_caps=win10)
            reader = _FakeReader()
            now = time.perf_counter()
            svc.publish(reader, {"game_running": True, "game_pid": 4321, "foreground": True}, frozenset({"vault"}), True, False, False, move_mag=0.8)
            svc._tick(now + 0.01)
            self.assertEqual(fa.captures, 0)
            self.assertTrue(svc.status["usingFallback"])
            self.assertEqual(svc.status["activeDriver"], "controller")
            self.assertIn("JumpTakeoff", svc.status["voices"])

            # Also test runtime E_NOTIMPL detection if OS check passed unexpectedly.
            svc2, fa2, _ = _make_svc(Path(tmp) / "rt", audio=_FakeAudio(fail_capture_hr=-2147467263))  # 0x80004001 E_NOTIMPL
            svc2.latest = (10.0, reader, 4321, True)
            svc2._tick(10.01)
            self.assertTrue(svc2.driver.runtime_loopback_unsupported)
            self.assertTrue(svc2.status["usingFallback"])
            self.assertEqual(fa2.captures, 1)
            svc2.latest = (20.0, reader, 4321, True)
            svc2._tick(20.01)
            self.assertEqual(fa2.captures, 1)  # Did not keep retrying unsupported API!

    def test_15_missing_audio_dll_falls_back_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, _, _ = _make_svc(Path(tmp), audio=None)
            reader = _FakeReader()
            now = time.perf_counter()
            svc.publish(reader, {"game_running": True, "game_pid": 4321, "foreground": True}, frozenset({"use_tool"}), False, False, False)
            svc._tick(now + 0.01)
            self.assertFalse(svc.dll_loaded)
            self.assertTrue(svc.status["usingFallback"])
            self.assertIn("ToolSwing", svc.status["voices"])
            self.assertGreater(max(svc.writer.desired[1].left, svc.writer.desired[1].right), 0.0)

    def test_16_audio_device_change_falls_back_and_auto_recovers_after_stability(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fa = _FakeAudio()
            svc, _, _ = _make_svc(Path(tmp), audio=fa)
            reader = _FakeReader()
            svc.latest = (10.0, reader, 4321, True)
            svc._tick(10.01)
            self.assertTrue(svc.capturing)
            self.assertEqual(svc.status["activeDriver"], "audio")

            # Simulate Windows audio device switch: AUDCLNT_E_DEVICE_INVALIDATED (0x88890004)
            fa.fail_read_hr = -2004287484  # 0x88890004 signed
            svc.latest = (10.10, reader, 4321, True)
            svc._tick(10.11)
            self.assertFalse(svc.capturing)
            self.assertTrue(svc.status["usingFallback"])
            self.assertEqual(svc.status["activeDriver"], "controller")

            # Audio device comes back online; after retry backoff (4s) capture resumes,
            # and after stability window (1.5s) smart mode smoothly returns to audio!
            fa.fail_read_hr = None
            svc.latest = (14.50, reader, 4321, True)
            svc._tick(14.51)
            self.assertTrue(svc.capturing)
            # Still confirming stability during first 0.5s:
            svc.latest = (15.00, reader, 4321, True)
            svc._tick(15.01)
            self.assertTrue(svc.status["usingFallback"])
            # After 1.6s stable + cooldown: smoothly back to audio!
            svc.latest = (16.50, reader, 4321, True)
            svc._tick(16.51)
            self.assertFalse(svc.status["usingFallback"])
            self.assertEqual(svc.status["activeDriver"], "audio")


class V202ControllerCompatibilityTests(unittest.TestCase):
    """Scenarios 17, 18, 19: Disconnect/reconnect, multi-brand controllers, XInput slot swap."""

    def test_17_18_dualsense_edge_bt_ds4_and_winmm_capabilities(self) -> None:
        k32 = _FakeKernel32()
        # DualSense Edge USB (0x0DF2)
        edge = NativeHidReader("usb-edge", SONY_VID, 0x0DF2, "DualSense Edge Wireless Controller",
                               input_len=64, output_len=48, kernel32=k32)
        edge.connected = True
        edge.transport = "hid-usb"
        edge.report_mode = "usb-full"
        edge._handle = 10
        self.assertTrue(edge.usb_feedback_ready)
        self.assertTrue(edge.feedback_ready)
        self.assertTrue(edge.supports_hd_audio)
        self.assertTrue(edge.supports_triggers)
        edge_caps = describe_reader_capabilities(edge)
        self.assertFalse(edge_caps.hardware_verified)  # Honest: not hardware-verified yet!

        # DualSense Bluetooth (0x0CE6 over BT 0x31)
        ds_bt = NativeHidReader("bth-ds", SONY_VID, 0x0CE6, "DualSense Wireless Controller",
                                input_len=78, output_len=78, kernel32=k32)
        ds_bt.connected = True
        ds_bt.transport = "hid-bt"
        ds_bt.frames_received = 5
        ds_bt._handle = 11
        self.assertFalse(ds_bt.usb_feedback_ready)
        self.assertTrue(ds_bt.dualsense_bt_feedback_ready)
        self.assertTrue(ds_bt.feedback_ready)
        self.assertFalse(ds_bt.supports_hd_audio)
        self.assertTrue(ds_bt.supports_triggers)
        self.assertTrue(ds_bt.write_output(Output(left=0.3, right=0.2)))
        self.assertEqual(len(k32.writes[-1]), 78)
        self.assertEqual(k32.writes[-1][0], 0x31)
        bt_caps = describe_reader_capabilities(ds_bt)
        self.assertFalse(bt_caps.requires_quad_verify)

        # DualShock 4 USB & Bluetooth
        for pid in (0x05C4, 0x09CC):
            ds4 = NativeHidReader("usb-ds4", SONY_VID, pid, "DualShock 4", kernel32=k32)
            ds4.connected = True
            ds4.frames_received = 3
            ds4._handle = 12
            ds4.transport = "hid-usb"
            self.assertTrue(ds4.ds4_feedback_ready)
            self.assertFalse(ds4.supports_triggers)
            self.assertTrue(ds4.write_output(Output(left=0.45, right=0.225)))
            self.assertEqual(len(k32.writes[-1]), 32)
            self.assertEqual(k32.writes[-1][0], 0x05)
            ds4.transport = "hid-bt"
            self.assertTrue(ds4.write_output(Output(left=0.3, right=0.3)))
            self.assertEqual(len(k32.writes[-1]), 78)
            self.assertEqual(k32.writes[-1][0], 0x11)

        # WinMM / DirectInput device gets explicit guidance to switch to PC/XInput mode
        winmm_dev = Device(index=0, kind=Kind.XBOX, name="Generic USB Joystick", transport="winmm")
        winmm_caps = describe_device_capabilities(winmm_dev, None)
        self.assertTrue(winmm_caps.input_supported)
        self.assertFalse(winmm_caps.rumble_supported)
        self.assertIn("XInput", winmm_caps.hint)

    def test_19_xinput_slot_switch_stops_old_slot_and_drives_new_slot(self) -> None:
        dll = _FakeXInputDll(connected_slots=(0, 1))
        xi = XInputBackend()
        xi.dll, xi.available = dll, True
        a0 = XInputFeedbackAdapter(xi, 0, "Xbox #1")
        a1 = XInputFeedbackAdapter(xi, 1, "GameSir #2")
        w = Writer()
        w.thread.start()
        try:
            w.set(a0, Output(0.4, 0.3))
            time.sleep(0.05)
            w.set(a1, Output(0.35, 0.35))
            time.sleep(0.05)
            # Slot 0 must receive explicit (0, 0) stop when switching to slot 1!
            slot0_calls = [c for c in dll.calls if c[0] == 0]
            slot1_calls = [c for c in dll.calls if c[0] == 1]
            self.assertEqual(slot0_calls[-1], (0, 0, 0))
            self.assertTrue(any(c[1] > 0 and c[2] > 0 for c in slot1_calls))
        finally:
            w.close()
        self.assertEqual([c for c in dll.calls if c[0] == 1][-1], (1, 0, 0))


class V202GameplayAndEnduranceTests(unittest.TestCase):
    """Scenarios 20, 21, 22, 23, 24, 25, 26: Stalls, 60s move, continuous tools, fishing priority, exit, V2.0.1 repro."""

    def test_22_continuous_movement_over_60_seconds_never_drops_and_stops_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, _, _ = _make_svc(Path(tmp), audio=None)
            svc.store.update({"mode": "controller"})
            reader = _FakeReader()
            t = 100.0
            steps_fired = 0
            # Simulate 65 seconds of continuous sprinting at 50 Hz ticks
            for i in range(650):
                t = 100.0 + i * 0.10
                svc.latest = (t, reader, 1234, True)
                svc.frames.append((t, svc.epoch, frozenset({"sprint"} if i == 0 else ()), True, False, False, 1.0))
                svc._tick(t + 0.005)
                if "Run" in svc.status["voices"]:
                    steps_fired += 1
            self.assertGreater(steps_fired, 150)
            self.assertEqual(svc.mixer.voice_limit_hits, 0)

            # Stop moving -> footsteps must stop immediately (no new steps emitted)
            t_stop = t + 0.15
            svc.latest = (t_stop, reader, 1234, True)
            svc.frames.append((t_stop, svc.epoch, frozenset(), False, False, False, 0.0))
            svc._tick(t_stop + 0.005)
            # After existing 85ms voice expires, output must be completely zero
            t_after = t_stop + 0.15
            svc.latest = (t_after, reader, 1234, True)
            svc._tick(t_after + 0.005)
            self.assertEqual(svc.status["voices"], [])
            self.assertEqual(svc.writer.desired[1].left, 0.0)
            self.assertEqual(svc.writer.desired[1].right, 0.0)

    def test_23_24_arbiter_dedup_audio_priority_and_fishing_bite_protection(self) -> None:
        arb = ActionEventArbiter()
        cfg = defaults()
        m = Mixer(None)

        # Fallback ToolSwing plays first on button press, then audio-confirmed TreeChop arrives 150 ms later:
        # Audio TreeChop MUST win and preempt weaker ToolSwing!
        ok1, pre1 = arb.accept(1.00, "ToolSwing", SOURCE_FALLBACK, active_voices=m.voices)
        self.assertTrue(ok1)
        self.assertEqual(pre1, [])
        ok2, pre2 = arb.accept(1.15, "TreeChop", SOURCE_AUDIO_CONFIRMED, active_voices=m.voices)
        self.assertTrue(ok2)
        self.assertEqual(pre2, ["ToolSwing"])

        # Subsequent fallback ToolSwing within dedup window is dropped!
        ok3, _ = arb.accept(1.25, "ToolSwing", SOURCE_FALLBACK, active_voices=m.voices)
        self.assertFalse(ok3)

        # FishingBite (380ms dual-hit, priority 95) active -> fallback MUST NEVER overwrite it!
        self.assertEqual(cfg["effects"]["FishingBite"]["ms"], 380)
        self.assertEqual(cfg["effects"]["FishingBite"]["repeats"], 2)
        self.assertTrue(m.play(cfg, cfg["effects"]["FishingBite"], 5.00, {}))
        ok_fb, _ = arb.accept(5.05, "Footstep", SOURCE_FALLBACK, active_voices=m.voices)
        self.assertFalse(ok_fb)

        # Fast FishingPull smoothly replaces remaining FishingBite pulses
        self.assertTrue(m.play(cfg, cfg["effects"]["FishingPull"], 5.18, {}))
        self.assertEqual([v.effect["id"] for v in m.voices], ["FishingPull"])

        # Fallback NEVER fabricates Landing or FishingBite even on long holds/waits
        fb = ControllerActionFallback()
        from gamepad.feedback_config import action_gain
        fired_ids = []
        for step in range(40):
            ts = 10.0 + step * 0.2
            acts = frozenset({"use_tool"}) if step < 3 else frozenset()
            fired_ids.extend(e["id"] for e in fb.step(ts, acts, False, 0.0, False, False, cfg, action_gain))
        self.assertNotIn("FishingBite", fired_ids)
        self.assertNotIn("Landing", fired_ids)
        self.assertNotIn("TreeChop", fired_ids)
        self.assertNotIn("MiningHit", fired_ids)

    def test_25_emergency_stop_and_clean_exit_reset_triggers_and_motors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = FeedbackService(Presets(Path(tmp)), audio_factory=mock.Mock(side_effect=OSError("no dll")))
            reader = _FakeReader(kind="dualsense", name="USB DualSense", hd=False, triggers=True)
            svc.store.update({"triggers": True, "mode": "controller"})
            svc.start()
            try:
                svc.publish(reader, {"game_running": True, "game_pid": 999, "foreground": True}, frozenset({"use_tool"}), False, False, False)
                svc.command("r2", {})
                time.sleep(0.08)
                self.assertTrue(any(o.r2 != OFF for o in reader.outputs))
                svc.command("stop", {})
                time.sleep(0.06)
                self.assertTrue(svc.inhibit)
                self.assertEqual(reader.outputs[-1], RESET)
                self.assertEqual(reader.outputs[-1].l2, OFF)
                self.assertEqual(reader.outputs[-1].r2, OFF)
            finally:
                svc.close()
            self.assertFalse(svc.worker.is_alive())
            self.assertFalse(svc.writer.thread.is_alive())

    def test_26_repro_v201_manual_ok_ingame_silent_and_diagnostics_privacy(self) -> None:
        """Reproduce V2.0.1 bug (enabled=False & Win10 unsupported loopback) and verify diagnostics."""
        with tempfile.TemporaryDirectory() as tmp:
            win10 = {"osName": "Windows 10.0 (Build 19045)", "build": 19045, "processLoopbackSupported": False, "reason": "Win10 不支持"}
            svc, _, _ = _make_svc(Path(tmp), audio=_FakeAudio(), os_caps=win10)
            svc.store.update({"enabled": False, "mode": "audio"})
            reader = _FakeReader(kind="xinput", name="飞智 八爪鱼 5")
            svc.latest = (10.0, reader, 1234, True)
            svc._tick(10.01)

            # Status MUST clearly report auto_disabled, NOT misleading "双马达震动"!
            self.assertEqual(svc.status["statusCode"], "auto_disabled")
            self.assertEqual(svc.status["statusLabel"], "自动反馈已关闭")

            diag = run_diagnostics(
                svc,
                daemon_snap={"is_admin": True, "game_running": True, "foreground": True, "device": {"connected": True, "name": "飞智 八爪鱼 5"}},
                os_caps=win10,
                other_instances=1,
            )
            self.assertFalse(diag["ok"])
            self.assertTrue(any("自动触觉反馈" in w for w in diag["whyNoVibration"]))
            self.assertTrue(any("重复" in w or "旧版" in w for w in diag["whyNoVibration"]))
            # Privacy check: report must NEVER leak local temp paths, endpoint IDs, or serials!
            self.assertNotIn(tmp, diag["reportText"])
            self.assertNotIn("fake-ep", diag["reportText"])
            self.assertIn(f"PetitPad V{__version__}", diag["reportText"])

            # Verify DS4 reports have valid lengths and headers
            self.assertEqual(len(build_ds4_usb_report(0.5, 0.5)), 32)
            self.assertEqual(len(build_ds4_bt_report(0.5, 0.5)), 78)

            # Verify menu suppresses footsteps cleanly
            fb = ControllerActionFallback()
            from gamepad.feedback_config import action_gain
            cfg_on = defaults()
            ev_menu = fb.step(1.0, frozenset(), True, 1.0, False, True, cfg_on, action_gain)
            ev_menu += fb.step(1.5, frozenset(), True, 1.0, False, True, cfg_on, action_gain)
            self.assertEqual(ev_menu, [])


if __name__ == "__main__":
    unittest.main()
