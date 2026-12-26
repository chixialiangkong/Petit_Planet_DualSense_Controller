"""Cross-module integration regression tests for PetitPad v2.0.2 code review fixes.

Covers all 11 reported issues (3 high, 6 medium, 2 low) plus UI JS behavioral checks.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from gamepad.betop_kunpeng50 import (
    BETOP_KUNPENG50_ID,
    device_profile_key,
    resolve_device_preset,
)
from gamepad.daemon import Daemon, Hub
from gamepad.devices import Device
from gamepad.feedback_audio import Block, F, PCM
from gamepad.feedback_config import Presets, action_gain, defaults
from gamepad.feedback_device import Output
from gamepad.feedback_diag import run_diagnostics, sanitize_diag_text
from gamepad.feedback_fallback import ControllerActionFallback
from gamepad.feedback_mixer import Mixer
from gamepad.feedback_service import FeedbackService
from gamepad.model import Button, Kind, Reading
from gamepad.pxn_p50s import PXN_P50S_ID

REPO_ROOT = Path(__file__).resolve().parents[1]
FEEDBACK_JS = REPO_ROOT / "ui" / "feedback.js"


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

    def pp_mix_channels(self, block, _bg, gain, _bed, peak, lg, rg):
        peak[0] = min(0.45, max((abs(v) for v in block[0::2]), default=0.0) * gain) * lg
        peak[1] = min(0.45, max((abs(v) for v in block[1::2]), default=0.0) * gain) * rg

    def pp_voice(self, block, params, _pcm, _hist):
        al, ar = params[9], params[10]
        for i in range(0, len(block), 2):
            block[i] = max(-0.45, min(0.45, block[i] + al))
            block[i + 1] = max(-0.45, min(0.45, block[i + 1] + ar))


class _FakeAudio:
    def __init__(self, *, fail_capture: bool = False, fail_read: bool = False) -> None:
        self.fail_capture = fail_capture
        self.fail_read = fail_read
        self.captures = 0
        self.stop_captures = 0
        self.reads = 0
        self.stats = [0, 0, 0, 480, 0]
        self.pcm = PCM()

    def endpoint(self, _path, _start=False):
        return {"id": "ep", "format": "48000 Hz · 4 ch", "key": "k"}

    def capture(self, _pid):
        self.captures += 1
        if self.fail_capture:
            raise OSError("Windows Audio service unavailable")

    def read(self):
        self.reads += 1
        if self.fail_read:
            raise OSError("Audio stream stopped")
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
    def __init__(
        self,
        *,
        kind: str = "xinput",
        name: str = "通用 Xbox / XInput 手柄",
        vid: int = 0,
        pid: int = 0,
        index: int = 0,
    ) -> None:
        self.feedback_kind = kind
        self.feedback_name = name
        self.name = name
        self.vid = vid
        self.pid = pid
        self.index = index
        self.path = f"fake://{kind}/{index}"
        self.transport = kind
        self.supports_hd_audio = False
        self.supports_triggers = False
        self.feedback_ready = True
        self.usb_feedback_ready = False
        self.connection_generation = 1
        self.motor_error = ""
        self.outputs: list[Output] = []

    def write_output(self, state: Output) -> bool:
        self.outputs.append(state)
        return True


def _make_service(root: Path, *, audio=None, os_caps=None) -> FeedbackService:
    caps = os_caps or {
        "osName": "Windows 11 (Build 26100)",
        "build": 26100,
        "processLoopbackSupported": True,
        "reason": "ok",
    }
    svc = FeedbackService(Presets(root), os_caps=caps)
    svc.worker = SimpleNamespace(is_alive=lambda: True)
    if audio is not None:
        svc.audio = audio
        svc.dll_loaded = True
        svc.mixer = Mixer(_FakeSignal())
    else:
        svc.audio = None
        svc.dll_loaded = False
        svc.mixer = Mixer(None)
    return svc


class HighPriorityFixesTests(unittest.TestCase):
    """Issues #1, #2, #3."""

    def test_01_auto_recover_disabled_does_not_retry_storm_in_smart_or_mixed(self) -> None:
        for mode in ("smart", "mixed"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                fa = _FakeAudio(fail_capture=True)
                svc = _make_service(Path(tmp), audio=fa)
                svc.store.update({"mode": mode, "autoRecover": False, "allowFallback": True})
                reader = _FakeReader(vid=0x045E, pid=0x028E, name="Xbox Wireless Controller")

                t = 100.0
                for step in range(100):  # Simulate 1 full second at 100 Hz
                    now = t + step * 0.01
                    svc.latest = (now, reader, 4321, True)
                    if step == 10:
                        svc.frames.append((now, svc.epoch, frozenset({"vault"}), True, False, False, 0.8))
                    svc._tick(now)

                # Must attempt capture only ONCE, never 50x/sec!
                self.assertEqual(fa.captures, 1)
                self.assertTrue(svc.status["usingFallback"])
                self.assertEqual(svc.status["activeDriver"], "controller")
                self.assertEqual(svc.last_action, "JumpTakeoff")

                # Focus pause -> return on same PID still keeps fault state (no surprise retry)
                svc.latest = (t + 1.5, reader, 4321, False)
                svc._tick(t + 1.5)
                svc.latest = (t + 2.0, reader, 4321, False)
                svc._tick(t + 2.0)
                svc.latest = (t + 2.5, reader, 4321, True)
                svc._tick(t + 2.5)
                self.assertEqual(fa.captures, 1)

                # Explicit config save (epoch bump) resets fault state cleanly
                svc.command("save", {"config": {"autoRecover": True}})
                svc.latest = (t + 3.0, reader, 4321, True)
                svc._tick(t + 3.0)
                self.assertEqual(fa.captures, 2)

    def test_02_corrupt_or_broken_config_pauses_auto_feedback_and_keeps_file(self) -> None:
        # Case A: invalid field inside settings.json where user had enabled=False
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = defaults()
            cfg["enabled"] = False
            cfg["gain"] = 999.0  # Invalid value triggers validation failure
            raw = json.dumps(cfg).encode("utf8")
            (root / "settings.json").write_bytes(raw)

            store = Presets(root)
            self.assertTrue(store.error)
            self.assertFalse(store.config["enabled"])
            self.assertEqual((root / "settings.json").read_bytes(), raw)

            fa = _FakeAudio()
            svc = FeedbackService(store, os_caps={"processLoopbackSupported": True, "osName": "Win11", "reason": "ok"})
            svc.audio = fa
            svc.dll_loaded = True
            svc.mixer = Mixer(_FakeSignal())
            reader = _FakeReader()
            svc.latest = (10.0, reader, 4321, True)
            svc._tick(10.01)
            self.assertEqual(fa.captures, 0)
            self.assertEqual(svc.status["statusCode"], "auto_disabled")

        # Case B: missing imported WAV PCM file when user had enabled=False
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = defaults()
            cfg["enabled"] = False
            cfg["effects"]["TreeChop"]["wave"] = "wav"
            cfg["effects"]["TreeChop"]["wav"] = "a" * 64
            (root / "settings.json").write_text(json.dumps(cfg), encoding="utf8")

            store = Presets(root)
            self.assertTrue(store.error)
            self.assertFalse(store.config["enabled"])

    def test_03_reset_always_backs_up_valid_v2_config_and_aborts_if_backup_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = _make_service(root, audio=_FakeAudio())
            svc.command("save", {"config": {"gain": 0.17}})
            before_bytes = (root / "settings.json").read_bytes()
            self.assertAlmostEqual(svc.store.config["gain"], 0.17)

            # Backup failure MUST abort reset without overwriting settings.json or memory config
            with mock.patch("gamepad.feedback_config.atomic", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    svc.command("reset", {})
            self.assertAlmostEqual(svc.store.config["gain"], 0.17)
            self.assertEqual((root / "settings.json").read_bytes(), before_bytes)

            # Successful reset creates a dedicated backup containing exact 0.17 config
            res = svc.command("reset", {})
            self.assertTrue(res["ok"])
            self.assertTrue(res["backupFile"].startswith("settings.before-reset-"))
            backup_path = root / res["backupFile"]
            self.assertTrue(backup_path.is_file())
            self.assertEqual(backup_path.read_bytes(), before_bytes)
            self.assertAlmostEqual(svc.store.config["gain"], 0.48)

            # Second reset within same second creates a separate non-clobbering backup
            svc.command("save", {"config": {"gain": 0.23}})
            second_bytes = (root / "settings.json").read_bytes()
            res2 = svc.command("reset", {})
            self.assertNotEqual(res2["backupFile"], res["backupFile"])
            self.assertEqual((root / res2["backupFile"]).read_bytes(), second_bytes)
            self.assertEqual(backup_path.read_bytes(), before_bytes)


class MediumAndLowPriorityFixesTests(unittest.TestCase):
    """Issues #6, #7, #8, #9, #10, #11."""

    def test_06_recording_rejected_in_controller_mode_and_never_hangs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fa = _FakeAudio()
            svc = _make_service(Path(tmp), audio=fa)
            reader = _FakeReader()
            svc.store.update({"mode": "controller", "enabled": True})
            svc.latest = (10.0, reader, 4321, True)
            svc._tick(10.01)

            with self.assertRaises(ValueError):
                svc.command("record", {})
            self.assertFalse(svc.status["recording"])

            # Even if record_at was armed before mode switch, _tick cancels cleanly instead of hanging
            svc.record_at = 11.0
            svc.latest = (11.05, reader, 4321, True)
            svc._tick(11.05)
            self.assertIsNone(svc.recording)
            self.assertFalse(svc.status["recording"])

            # Recording timeout safeguard if capture stalls without producing 384000 bytes
            svc.store.update({"mode": "smart"})
            svc.latest = (20.0, reader, 4321, True)
            svc._tick(20.01)
            svc.recording = (bytearray(), [], 0)
            svc._recording_started_at = 20.01
            svc.latest = (27.0, reader, 4321, True)
            svc._tick(27.01)
            self.assertIsNone(svc.recording)
            self.assertFalse(svc.status["recording"])

    def test_07_daemon_publishes_confirm_click_to_feedback_on_menu_click(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hub = Hub()
            daemon = Daemon(hub)
            svc = _make_service(root, audio=None)
            svc.store.update({"mode": "controller", "fallbackMenuConfirm": True})
            daemon.feedback = svc

            reader = _FakeReader(vid=0x045E, pid=0x028E, name="Xbox Controller")
            device = Device(index=0, kind=Kind.XBOX, name="Xbox Controller", vid=0x045E, pid=0x028E)
            reading = Reading(connected=True, pressed=frozenset())

            daemon.devices = [device]
            daemon.selected = device
            daemon._menu_consuming = True
            daemon.manager = SimpleNamespace(
                read=lambda _dev: reading,
                feedback_reader=lambda _dev: reader,
            )
            daemon.sink = SimpleNamespace(
                game_status=lambda: {"game_running": True, "game_pid": 4321, "foreground": True},
                apply_actions=lambda **_kw: True,
                last_send_ok=True,
                last_error=0,
                active=True,
            )
            daemon._refresh_game_status = lambda _now: {"game_running": True, "game_pid": 4321, "foreground": True}
            daemon._route_menu_input = lambda _cmd, _tapped, _held, _now: (set(), True)

            daemon.step(0.01)
            self.assertEqual(len(svc.frames), 1)
            published_actions = svc.frames[0][2]
            published_menu = svc.frames[0][5]
            self.assertIn("confirm_click", published_actions)
            self.assertTrue(published_menu)

            # Tick feedback service: UIConfirm must actually play!
            svc._tick(time.perf_counter() + 0.01)
            self.assertIn("UIConfirm", svc.status["voices"])

    def test_08_chinese_device_name_without_vid_pid_saves_per_device_preset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = _make_service(root, audio=_FakeAudio())
            cn_reader = _FakeReader(name="通用 Xbox / XInput 手柄", vid=0, pid=0, index=0)
            other_cn_reader = _FakeReader(name="北通专用手柄", vid=0, pid=0, index=1)

            key1 = device_profile_key(None, cn_reader)
            key2 = device_profile_key(None, other_cn_reader)
            self.assertRegex(key1, r"^[a-z0-9:_-]{1,64}$")
            self.assertRegex(key2, r"^[a-z0-9:_-]{1,64}$")
            self.assertNotEqual(key1, key2)

            svc.latest = (10.0, cn_reader, 0, False)
            svc._tick(10.01)
            self.assertEqual(svc.status["deviceKey"], key1)

            res = svc.command("set_device_preset", {"preset": BETOP_KUNPENG50_ID, "deviceKey": key1})
            self.assertTrue(res["ok"])

            reloaded = Presets(root)
            self.assertEqual(resolve_device_preset(reloaded.config, reader=cn_reader), (BETOP_KUNPENG50_ID, "manual"))
            self.assertEqual(resolve_device_preset(reloaded.config, reader=other_cn_reader), ("generic_xinput", "auto"))

    def test_09_diagnostics_redacts_windows_paths_usernames_and_guids(self) -> None:
        sample = (
            r"Could not find module 'C:\Users\Zhang San\AppData\Local\Temp\_MEI999\native\PetitAudio.dll' "
            r"on device \\?\hid#vid_20bc&pid_514a#secretserial99 "
            r"endpoint {0.0.0.00000000}.{12345678-1234-1234-1234-123456789abc}"
        )
        cleaned = sanitize_diag_text(sample)
        for secret in ("Zhang San", "C:\\Users", "_MEI999", "secretserial99", "12345678-1234"):
            self.assertNotIn(secret, cleaned)

        with tempfile.TemporaryDirectory() as tmp:
            svc = _make_service(Path(tmp), audio=None)
            svc.dll_error = sample
            svc._interrupt("render_error", r"Failed opening D:\Users\Alice\Private\audio.dll")
            reader = _FakeReader(vid=0x045E, pid=0x028E, name="Xbox Controller")
            reader.motor_error = r"WriteFile failed on \\?\hid#vid_045e&pid_028e#myserial777"
            svc.latest = (10.0, reader, 0, False)
            svc._tick(10.01)

            diag = run_diagnostics(svc, other_instances=0)
            blob = json.dumps(diag, ensure_ascii=False)
            for secret in ("Zhang San", "Alice", "_MEI999", "secretserial99", "myserial777", "12345678-1234"):
                self.assertNotIn(secret, blob)

    def test_10_building_remove_triggers_for_actual_keybinding_actions(self) -> None:
        cfg = defaults()
        for act in ("build_reclaim", "build_tool_2", "build_river_2", "build_hill_2", "build_undo", "build_remove"):
            with self.subTest(action=act):
                fb = ControllerActionFallback()
                effects = fb.step(1.0, frozenset({act}), False, 0.0, True, False, cfg, action_gain)
                self.assertEqual([e["id"] for e in effects], ["BuildingRemove"])

    def test_11_disconnect_clears_active_device_key_and_protects_previous_preset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = _make_service(root, audio=_FakeAudio())
            pad_a = _FakeReader(vid=0x045E, pid=0x028E, name="Xbox 360 Controller")
            key_a = device_profile_key(None, pad_a)

            # Connect Pad A and bind it to BETOP preset
            svc.latest = (10.0, pad_a, 0, False)
            svc._tick(10.01)
            svc.command("set_device_preset", {"preset": BETOP_KUNPENG50_ID})
            self.assertEqual(svc.store.config["devicePresets"].get(key_a), BETOP_KUNPENG50_ID)

            # Disconnect Pad A
            svc.invalidate()
            svc._tick(10.05)
            self.assertEqual(svc.status["deviceKey"], "")
            self.assertEqual(svc._active_device_key, "")

            # Changing preset while disconnected must NOT overwrite Pad A's per-device preset
            svc.command("set_device_preset", {"preset": PXN_P50S_ID})
            self.assertEqual(svc.store.config["devicePresets"].get(key_a), BETOP_KUNPENG50_ID)
            self.assertEqual(svc.store.config["devicePreset"], PXN_P50S_ID)


@unittest.skipUnless(shutil.which("node"), "node is required for feedback.js behavioral checks")
class FeedbackJsUiBehaviorTests(unittest.TestCase):
    """Issues #4 & #5 executed directly against ui/feedback.js in Node."""

    def test_04_and_05_close_stops_calibration_and_preset_switch_preserves_unsaved_draft(self) -> None:
        runner = r"""
const fs = require("fs");
const vm = require("vm");

let openBtn = null;
const queryMap = {};
function makeEl(tag = "div", id = "") {
  const listeners = new Map();
  const classes = new Set();
  const el = {
    tagName: tag.toUpperCase(),
    id,
    type: "",
    value: "",
    checked: false,
    hidden: false,
    disabled: false,
    textContent: "",
    _innerHTML: "",
    scrollTop: 0,
    dataset: {},
    files: [],
    style: {},
    children: [],
    classList: {
      add: (...c) => c.forEach(x => classes.add(x)),
      remove: (...c) => c.forEach(x => classes.delete(x)),
      toggle: (x, on) => (on ? classes.add(x) : classes.delete(x)),
      contains: x => classes.has(x),
    },
    setAttribute: () => {},
    focus: () => {},
    before: (node) => { openBtn = node; },
    append: (...nodes) => el.children.push(...nodes),
    replaceChildren: (...nodes) => { el.children = nodes; },
    addEventListener: (ev, fn) => {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    dispatchEvent: async (ev) => {
      for (const fn of listeners.get(ev.type) || []) {
        await fn(ev);
      }
    },
    closest: (sel) => (sel === "button" && el.tagName === "BUTTON" ? el : null),
    contains: (node) => node === el,
    querySelector: (sel) => (queryMap[sel] ||= makeEl("input")),
    querySelectorAll: () => [],
    getBoundingClientRect: () => ({left: 0, width: 80}),
    offsetParent: {},
    nextElementSibling: {value: ""},
  };
  Object.defineProperty(el, "innerHTML", {
    get: () => el._innerHTML,
    set: (v) => { el._innerHTML = String(v); },
  });
  return el;
}

for (const sel of [
  "#fb-message", "#fb-body", "#fb-status", "#fb-emergency", "#fb-nav-slider",
  "#fb-cal-status", "#fb-live-grid", "#fb-cap-hint",
]) {
  queryMap[sel] = makeEl("div", sel.slice(1));
}
const rail = makeEl("nav");
const anchor = makeEl("button");
rail.querySelector = () => anchor;
const shell = makeEl("div", "shell");
shell.querySelector = (sel) => (sel === ".rail" ? rail : null);

let serverConfig = JSON.parse(fs.readFileSync(0, "utf8"));
serverConfig.firstRunNotice = false;

const apiCalls = [];
const scheduled = new Map();
let nextTimerId = 1;
const sandbox = {
  console,
  URLSearchParams,
  location: {search: ""},
  navigator: {},
  window: {addEventListener: () => {}},
  document: {
    querySelector: (sel) => (sel === "#shell" ? shell : null),
    createElement: (tag) => makeEl(tag),
  },
  requestAnimationFrame: (fn) => fn(),
  setTimeout: (fn, ms) => {
    const id = nextTimerId++;
    scheduled.set(id, {fn, ms});
    return id;
  },
  clearTimeout: (id) => { scheduled.delete(id); },
  fetch: async () => ({
    json: async () => ({
      running: true, usb: true, deviceKind: "xinput", deviceName: "Xbox Controller",
      deviceKey: "xinput:045e:028e",
      activeDevicePreset: serverConfig.devicePresets["xinput:045e:028e"] || "generic_xinput",
      devicePresetSource: serverConfig.devicePresets["xinput:045e:028e"] ? "manual" : "auto",
      calibrating: false, supportsHd: false, supportsTriggers: false,
      config: JSON.parse(JSON.stringify(serverConfig)),
      samples: [],
    }),
  }),
  workbenchApi: {
    post: async (url, body) => {
      const op = url.replace("/api/feedback/", "");
      apiCalls.push({op, body: JSON.parse(JSON.stringify(body))});
      if (op === "set_device_preset") {
        serverConfig.devicePresets[body.deviceKey] = body.preset;
      } else if (op === "save") {
        serverConfig = JSON.parse(JSON.stringify(body.config));
      }
      return {ok: true};
    },
  },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);

(async () => {
  const panel = shell.children.find(x => x.id === "feedback");
  await openBtn.onclick();

  const markup = queryMap["#fb-body"].innerHTML;
  for (const id of Object.keys(serverConfig.effects)) {
    const count = markup.split('data-effect="' + id + '"').length - 1;
    if (count !== (id === "Footstep" ? 0 : 1)) throw new Error("Duplicate/missing control: " + id);
  }

  // --- Test Issue #5: unsaved enabled=false survives device preset switch ---
  const enabledInput = makeEl("input");
  enabledInput.type = "checkbox";
  enabledInput.checked = false;
  enabledInput.dataset = {bind: "enabled"};
  await panel.dispatchEvent({type: "input", target: enabledInput});

  const presetSelect = makeEl("select", "fb-device-preset");
  presetSelect.value = "betop_kunpeng_50";
  await panel.dispatchEvent({type: "change", target: presetSelect});

  const saveBtn = makeEl("button");
  saveBtn.dataset = {op: "save"};
  await panel.dispatchEvent({type: "click", target: saveBtn});

  const saveCall = apiCalls.find(c => c.op === "save");
  if (!saveCall || saveCall.body.config.enabled !== false) {
    throw new Error("Unsaved enabled=false was lost during device preset switch!");
  }
  if (saveCall.body.config.devicePresets["xinput:045e:028e"] !== "betop_kunpeng_50") {
    throw new Error("Device preset was not preserved into draft config before save!");
  }

  // Simulate a delayed save. Edits made in flight must remain in the draft.
  const toggle = makeEl("input");
  toggle.type = "checkbox";
  toggle.checked = false;
  toggle.dataset = {bind:"effects.Walk.enabled"};
  await panel.dispatchEvent({type:"input", target:toggle});
  let resolveSave;
  const normalPost = sandbox.workbenchApi.post;
  sandbox.workbenchApi.post = () => new Promise(resolve => { resolveSave = resolve; });
  const saving = panel.dispatchEvent({type:"click", target:saveBtn});
  toggle.dataset = {bind:"effects.Run.enabled"};
  await panel.dispatchEvent({type:"input", target:toggle});
  resolveSave({ok:true});
  await saving;
  if (!queryMap["#fb-message"].textContent.includes("再次保存")) throw Error("Draft incorrectly marked clean");
  sandbox.workbenchApi.post = async () => null;
  await panel.dispatchEvent({type:"click", target:saveBtn});
  if (!queryMap["#fb-message"].textContent.includes("请求失败")) throw Error("Save failure was hidden");
  sandbox.workbenchApi.post = normalPost;
  await panel.dispatchEvent({type:"click", target:saveBtn});
  if (serverConfig.effects.Walk.enabled || serverConfig.effects.Run.enabled || !serverConfig.effects.SlowWalk.enabled)
    throw Error("Independent controls lost in save race");

  // --- Test Issue #4: closing panel cancels calibration sweep immediately ---
  apiCalls.length = 0;
  const sweepBtn = makeEl("button");
  sweepBtn.dataset = {op: "calSweep"};
  await panel.dispatchEvent({type: "click", target: sweepBtn});
  await Promise.resolve();
  await Promise.resolve();

  const closeBtn = makeEl("button");
  closeBtn.dataset = {op: "close"};
  await panel.dispatchEvent({type: "click", target: closeBtn});
  await Promise.resolve();

  // Flush any remaining timers (if sweep didn't cancel, 7 more calibrate pulses would fire)
  for (let round = 0; round < 10; round++) {
    const entries = [...scheduled.entries()];
    scheduled.clear();
    for (const [, t] of entries) t.fn();
    await Promise.resolve();
  }

  const pulses = apiCalls.filter(c => c.op === "calibrate" && !c.body.stop);
  const stops = apiCalls.filter(c => c.op === "calibrate" && c.body.stop === true);
  if (pulses.length !== 1) {
    throw new Error(`Expected only 1 initial calibration pulse before close, got ${pulses.length}`);
  }
  if (stops.length < 1) {
    throw new Error("Expected calibrate {stop: true} to be sent when closing panel!");
  }
  console.log("OK");
})().catch(err => {
  console.error(err.stack || err.message);
  process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", runner, "--", str(FEEDBACK_JS)],
            input=json.dumps(defaults(), ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node UI test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
