"""手柄守护进程：热插拔识别多协议手柄、组合键解析、DualSense 触控板双模式与游戏输入送达。"""
from __future__ import annotations

import contextlib
import ctypes
import math
import sys
from dataclasses import dataclass, replace
import threading
import time

from .bindings import ACTION_CATALOG, ACTIONS_BY_ID, BindingStore, ChordResolver, parse_chords
from .bounded_io import global_stuck_exhausted, global_stuck_thread_count
from .devices import GamepadManager, clear_hid_meta_cache, list_hid_pads
from .diagnostics_export import DiagnosticRingBuffer
from .engine import Command, ConfigStore, Engine, EngineConfig
from .frame_input import (
    CLICK_SUPPRESS_WINDOW as CLICK_SUPPRESS_WINDOW,
    ClickSuppressor,
    DeferredHolds,
    filter_taps_while_tool_held as filter_taps_while_tool_held,
    plan_frame_input,
)
from .haptic_config import HapticStore
from .feedback_device import describe_device_capabilities
from .feedback_service import FeedbackService
from .haptic_runtime import HapticRuntime
from .hid_native import DUALSENSE_PIDS, SONY_VID
from .input_mode import InputModeDetector
from .input_trace import InputTracer
from .instance_lock import get_process_handle_count, other_petitpad_count
from .model import Button, Kind, Reading

CONNECTION_STATUS_LABELS: dict[str, str] = {
    "disconnected": "未连接",
    "receiver_waiting": "接收器已插入，等待手柄",
    "connecting": "正在连接",
    "initializing": "正在初始化",
    "connected": "已连接",
    "input_ok": "输入正常",
    "input_delayed": "输入暂时延迟",
    "reconnecting": "正在自动重连",
    "driver_unresponsive": "驱动无响应",
    "device_disconnected": "设备已断开",
    "paused": "映射已暂停",
    "service_fault": "后台服务异常",
    "exiting": "正在退出",
}
from .mobapad_chitu import CHITU_PID
from .betop_kunpeng50 import resolve_device_preset, resolve_input_profile
from .betop_kunpeng20 import use_receiver_camera
from .feedback_audio import _windows_version_tuple
from .menu_selection import same_layout
from .menu_navigation import (
    AVAILABLE as MENU_NAV_AVAILABLE,
    CAPTURE_INTERVAL,
    FAST_CAPTURE_INTERVAL,
    MAX_FRAME_AGE,
    MENU_EXIT_GRACE,
    MenuCapture,
    MenuSelection,
)
from .profiles import profile_for
from .sink import (
    LOOK_PACER_WATCHDOG_SECONDS,
    MOVE_THRESHOLD,
    USER32,
    VK,
    InputSink,
    cursor_pos,
    foreground_game_client,
    foreground_game_status,
    game_status,
    is_admin,
    resolve_output_vks,
)
from .touchpad import TouchpadProcessor
from .ui import build_fingerprint

TOGGLE_HOTKEY = 0x77  # F8
# 真实物理键盘/鼠标介入时，退出鼠标模式并短暂抑制 LALT 重新按住的保护时间（秒）。
PHYSICAL_KBM_ALT_SUPPRESS_SECONDS = 0.35
# 这些物理按键不视为「用户开始打字/聊天」，避免误触发退出鼠标模式：
# 0x00/0xFF 无效码、0x12/0xA4/0xA5 物理 Alt 自身、F8 启停热键、锁键与多媒体音量键。
_IGNORED_PHYSICAL_VKS = frozenset({
    0x00, 0xFF, 0x12, 0xA4, 0xA5, TOGGLE_HOTKEY,
    0x90, 0x91, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3,
})
# 每 0.65s 全量枚举 HID 会让蓝牙手柄句柄抖动、偶发「断连」。放宽到 1.2s，
# 热插拔仍由界面「重新扫描」按钮即时触发。
RESCAN_INTERVAL = 1.2
BAG_EVIDENCE_TTL = 1.25
MANUAL_INVALID_GRACE = 1.5
STATUS_INTERVAL = 0.35  # 前台窗口 / 权限诊断刷新间隔（P1-2 后由后台线程负责）
CAPTURE_TIMEOUT = 30.0
DISCONNECT_GRACE_FRAMES = 15  # 连续 15 帧（~125ms）读不到才松手，容忍蓝牙跳频 / 2.4G 无线瞬时重传

# P1-1：单帧位移最多补 2 帧的时间。旧逻辑把 dt 裁到 50ms（约 6 帧），
# 一次长卡顿后满摇杆会一次性灌入 1500*0.05=75px，视角猛跳一下；
# 2 帧上限（默认约 16.7ms）既保留低帧率下的速度补偿，又把长卡顿的
# 单帧位移砍到约 25px。用 interval 的倍数而非绝对值，--fps 变化时仍成立。
MAX_DT_FRAMES = 2.0
BAG_DIRECTION_MAX_WAIT = 0.55
BAG_DIRECTIONS = frozenset({Button.DPAD_UP, Button.DPAD_DOWN, Button.DPAD_LEFT, Button.DPAD_RIGHT})
Y_CHAT_GRACE = 0.085
BUILD_K_INFLIGHT_MAX = 0.20
BUILD_STAGE_MAX_AGE = 0.20
BUILD_CLICK_VERIFY_WINDOW = 0.60
DIALOG_TRANSITION_GRACE = 0.040
DEFERRED_ACTIONS = ("interact", "vault", "use_tool")


def _log_runtime_error(text: str) -> None:
    """把运行时异常落盘：windowed 模式没有控制台，用户只能靠日志反馈问题。

    与 __main__ 的 _log_startup_note 写入同一路径（LOCALAPPDATA/PetitPad/error.log），
    异常本身绝不外抛，避免「写日志失败」变成第二次崩溃。
    """
    try:
        import os
        import tempfile
        import traceback
        from pathlib import Path

        base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "PetitPad"
        base.mkdir(parents=True, exist_ok=True)
        with (base / "error.log").open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {text}\n")
            fh.write(traceback.format_exc())
    except Exception:
        pass


# winmm: timeBeginPeriod / timeEndPeriod 成功时返回 TIMERR_NOERROR(0)。
TIMERR_NOERROR = 0
HIGH_RES_TIMER_PERIOD_MS = 1


@contextlib.contextmanager
def _high_res_timer():
    """在 Windows 上把系统时钟分辨率临时提升到 1ms（P0-1 帧节拍修复）。

    Windows 默认计时器粒度约 15.6ms：主循环 1/120≈8.33ms 的 sleep 会被量化，
    实际退化成约 64Hz 且帧间隔忽长忽短。右摇杆是唯一的每帧连续量输入，
    帧间隔抖动会直接表现为「转动视角忽快忽慢 / 卡顿」。提升粒度后 sleep 能
    真正接近 8.33ms，帧间隔变稳定。

    只影响本进程的计时器粒度，不发送键鼠输入、不触碰实体设备、不产生震动；
    timeBeginPeriod / timeEndPeriod 严格成对调用，异常或失败时静默降级。
    与 P0-2 的绝对截止节拍叠加：粒度负责「睡得准」，截止节拍负责「不漂移」。
    """
    winmm = None
    enabled = False
    if sys.platform == "win32":
        try:
            winmm = ctypes.WinDLL("winmm")
            winmm.timeBeginPeriod.argtypes = [ctypes.c_uint]
            winmm.timeBeginPeriod.restype = ctypes.c_uint
            winmm.timeEndPeriod.argtypes = [ctypes.c_uint]
            winmm.timeEndPeriod.restype = ctypes.c_uint
            if winmm.timeBeginPeriod(HIGH_RES_TIMER_PERIOD_MS) == TIMERR_NOERROR:
                enabled = True
        except (OSError, AttributeError):
            winmm = None
    try:
        yield enabled
    finally:
        if enabled and winmm is not None:
            try:
                winmm.timeEndPeriod(HIGH_RES_TIMER_PERIOD_MS)
            except (OSError, AttributeError):
                pass


class Hub:
    """线程安全的最新状态，供界面轮询与控制。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.stop_event = threading.Event()
        self._state: dict = {
            "enabled": True,
            "device": None,
            "devices": [],
            "profile": None,
            "reading": Reading().as_dict(),
            "config": EngineConfig().as_dict(),
            "actions": [a.as_dict() for a in ACTION_CATALOG],
            "bindings": {},
            "build_overrides": {},
            "build_mode": False,
            "build_tool_group": 0,
            "touchpad_swipes": {},
            "touchpad": {"mode": "gesture", "last_event": "", "last_event_at": 0.0},
            "active_actions": [],
            "active_modifiers": [],
            "capture_active": False,
            "mouse_mode": False,
            "fps": 120,
            # 空壳打包（scripts/build_clean.ps1 顶替 menu_navigation）时该标志为
            # False，界面据此把「对话和背包导航」开关置灰并说明原因，避免用户
            # 勾了一个没有任何效果的开关。
            "menu_nav_available": MENU_NAV_AVAILABLE,
            "game_running": False,
            "foreground": False,
            "game_title": "",
            "is_admin": is_admin(),
            "game_elevated": False,
            "uipi_blocked": False,
            "send_ok": True,
            "updated": 0.0,
            # 设备数据帧诊断：connected 与「真的读到输入」是两回事。
            "data_ok": True,
            "frames": 0,
            "last_report_id": "",
            "activity": 0,
            "report_mode": "",
            "build_id": build_fingerprint(),
            "notice": "",
            "notice_at": 0.0,
            # 前台窗口识别诊断，便于定位「游戏没被认出来」。
            "fg_exe": "",
            "fg_title": "",
            "fg_class": "",
            "fg_matched": False,
            "input_trace_enabled": False,
            "other_instances": 0,
            "mapping_mutex_owner": True,
            "driver_stalled": False,
            "capture_stalled": False,
            "recovery_exhausted": False,
            "connection_status": "disconnected",
            "connection_status_label": CONNECTION_STATUS_LABELS["disconnected"],
            "idle_receivers": [],
        }
        self.owner = None
        self.last_tick: float | None = None
        self.starting_at: float | None = None
        self.started_wall: float = time.time()
        self.scan_started: float | None = None
        self.scan_progress_at: float | None = None
        self.window_delay_since: float | None = None
        self.capture_delay_since: float | None = None
        self.driver_delay_since: float | None = None
        self.scan_failures = 0
        self.monitor_progress_at: float | None = None
        self.hid_delay_since: float | None = None

    def publish(self, **changes) -> None:
        with self._lock:
            self._state.update(changes)
            self._state["updated"] = time.time()

    def snapshot(self) -> dict:
        with self._lock:
            snap = dict(self._state)
        # 滚轮发送统计直接从 InputSink 读取，界面可区分「组合键没触发」和「游戏没响应」。
        owner = self.owner
        sink = getattr(owner, "sink", None) if owner is not None else None
        if sink is not None:
            try:
                snap.update(sink.wheel_stats())
                if isinstance(sink, InputSink):
                    stats = sink.send_stats()
                    snap["send_stats"] = stats
                    snap["look_stats"] = sink.look_stats(stats["look_channel"])
                    snap["look_send_ok"] = stats["look_channel"]["ok"]
                    snap["send_ok"] = stats["ok"] and snap.get("frame_send_ok", True)
                    snap["last_error"] = stats["active_error"]
                    snap["permission_mismatch"] = bool(snap.get("uipi_blocked"))
                    snap["uipi_blocked"] = snap["permission_mismatch"] or stats["active_error"] == 5
            except Exception:  # 状态读取异常不能让 /api/state 变成零字节空响应
                snap.update({"wheel_up_sent": 0, "wheel_down_sent": 0, "last_wheel_at": 0.0})
        if owner is not None:
            try:
                ring = getattr(owner, "diag_ring", None)
                if ring is not None:
                    snap["diagnostics"] = ring.snapshot()
                mgr = getattr(owner, "manager", None)
                xi = getattr(mgr, "xinput", None) if mgr is not None else None
                diag_fn = getattr(xi, "diag_snapshot", None) if xi is not None else None
                if callable(diag_fn):
                    dev = snap.get("device") or {}
                    slot = dev.get("index") if dev.get("transport") == "xinput" else None
                    snap["xinput_diag"] = diag_fn(slot=slot)
                snap["pid"] = getattr(owner, "_pid", 0) or __import__("os").getpid()
                snap["uptime_sec"] = round(max(0.0, time.time() - self.started_wall), 1)
                snap["process_threads"] = threading.active_count()
                snap["process_handles"] = get_process_handle_count()
                snap["idle_receivers"] = list(getattr(mgr, "idle_receivers", ()) or ()) if mgr is not None else []
                exhausted_fn = getattr(xi, "recovery_exhausted", None) if xi is not None else None
                snap["recovery_exhausted"] = bool(exhausted_fn()) if callable(exhausted_fn) else False
            except Exception:
                pass
        return snap

    def set_enabled(self, enabled: bool) -> bool:
        owner = self.owner
        if owner is not None:
            owner.set_enabled(enabled)
        return bool(enabled)

    def update_config(self, patch: dict) -> dict:
        owner = self.owner
        if owner is not None:
            return owner.update_config(patch)
        with self._lock:
            cfg = EngineConfig()
            cfg.update(self._state.get("config") or {})
            updated = cfg.update(patch)
            self._state["config"] = updated
            return updated

    def update_bindings(
        self,
        bindings_patch: dict | None = None,
        touchpad_swipes_patch: dict | None = None,
        build_overrides_patch: dict | None = None,
    ) -> dict:
        owner = self.owner
        if owner is not None:
            return owner.update_bindings(bindings_patch, touchpad_swipes_patch, build_overrides_patch)
        return {}

    def reset_bindings(self) -> dict:
        owner = self.owner
        if owner is not None:
            return owner.reset_bindings()
        return {}

    def set_touchpad_mode(self, mode: str) -> str:
        owner = self.owner
        if owner is not None:
            return owner.set_touchpad_mode(mode)
        return mode

    def set_capture(self, active: bool) -> bool:
        owner = self.owner
        if owner is not None:
            return owner.set_capture(active)
        return False

    def select_device(self, device_id: str) -> bool:
        owner = self.owner
        if owner is not None:
            return owner.select_device(device_id)
        return False

    def rescan(self) -> list[dict]:
        owner = self.owner
        if owner is not None:
            return owner.force_rescan()
        return []

    def restart_mapping_service(self) -> dict:
        owner = self.owner
        if owner is not None and hasattr(owner, "restart_mapping_service"):
            return owner.restart_mapping_service()
        return {"ok": False, "error": "映射服务未就绪"}

    def rumble(self, strength: float = 0.45, duration: float = 0.22) -> bool:
        return self.rumble_detailed(strength, duration)[0]

    def rumble_detailed(self, strength: float = 0.45, duration: float = 0.22) -> tuple[bool, str, bool]:
        owner = self.owner
        if owner is not None:
            fn = getattr(owner, "rumble_detailed", None)
            if callable(fn):
                return fn(strength, duration)
            ok = owner.rumble(strength, duration)
            return ok, ("" if ok else "当前手柄不支持震动"), False
        return False, "后端未就绪", False

    def haptics(self) -> dict:
        owner = self.owner
        return owner.haptic_store.as_dict() if owner is not None else {}

    def set_haptics(self, patch: dict) -> dict:
        owner = self.owner
        return owner.haptic_store.update(patch) if owner is not None else {}

    def reset_haptics(self) -> dict:
        owner = self.owner
        return owner.haptic_store.reset() if owner is not None else {}

    def test_haptics(self) -> bool:
        owner = self.owner
        return owner.test_haptics() if owner is not None else False

    def set_haptic_game_events(self, events: dict) -> dict:
        """由游戏状态检测器注入：tool/fish_signal/nibble/hooked/line_tension。"""
        owner = self.owner
        return owner.set_haptic_game_events(events) if owner is not None else {}

    def test_wheel(self, direction: int = 1, count: int = 3) -> bool:
        owner = self.owner
        return owner.test_wheel(direction, count) if owner is not None else False

    def input_trace_snapshot(self) -> dict:
        owner = self.owner
        if owner is not None and hasattr(owner, "input_trace_snapshot"):
            return owner.input_trace_snapshot()
        return {
            "enabled": False,
            "stats": {},
            "verdict": "后端未就绪",
            "mutexOwner": True,
            "otherInstances": 0,
            "entries": [],
            "reportText": "",
        }

    def set_input_trace(self, *, enabled: bool | None = None, clear: bool = False) -> dict:
        owner = self.owner
        if owner is not None and hasattr(owner, "set_input_trace"):
            return owner.set_input_trace(enabled=enabled, clear=clear)
        return self.input_trace_snapshot()

    def request_shutdown(self) -> None:
        self.stop_event.set()


class _MonitorCall:
    """At most one outstanding call per driver operation, even if it never returns."""

    def __init__(self):
        self.done = threading.Event()
        self.pending = False

    def poll(self, fn, timeout):
        if not self.pending:
            self.pending = True
            self.done.clear()
            self.value = self.error = None

            def run():
                try:
                    self.value = fn()
                except Exception as exc:
                    self.error = exc
                finally:
                    self.done.set()

            threading.Thread(target=run, name="petitpad-probe", daemon=True).start()
        if not self.done.wait(timeout):
            raise TimeoutError("device query still pending")
        self.pending = False
        if self.error is not None:
            raise self.error
        return self.value


@dataclass(frozen=True)
class _ReceiverLook:
    session: tuple[str, int, int, str]
    at: float
    velocity: tuple[float, float]


class Daemon:
    def __init__(
        self,
        hub: Hub | None = None,
        fps: int = 120,
        index: int = 0,
        store: BindingStore | None = None,
        haptic_store: HapticStore | None = None,
        config_store: ConfigStore | None = None,
        mapping_mutex_owner: bool = True,
    ) -> None:
        self.hub = hub or Hub()
        self.hub.owner = self
        self.mapping_mutex_owner = bool(mapping_mutex_owner)
        self._other_instances = 0
        self.input_tracer = InputTracer()
        self.diag_ring = DiagnosticRingBuffer()
        self.manager = GamepadManager()
        self.backend = self.manager.xinput
        self.config_store = config_store or ConfigStore()
        self.engine = Engine(self.config_store.load(EngineConfig()))
        if isinstance(self.config_store, ConfigStore):
            self.manager.winmm.axes.load(self.config_store.path.with_name("winmm-axes.json"))
        self.store = store or BindingStore()
        self.haptic_store = haptic_store or HapticStore()
        self.haptic_runtime = HapticRuntime()
        self.input_mode = InputModeDetector(
            enable_raw_input=False,
            on_physical_input=self._on_physical_kbm_input,
        )
        self.feedback = None
        self.feedback_error = ""
        # 真实游戏事件注入点；没有检测器时保持为空，触觉层绝不凭 A 键猜钓鱼事件。
        self.haptic_game_events: dict = {}
        self.resolver = ChordResolver()
        self.click_suppressor = ClickSuppressor()
        self.menu_capture = MenuCapture()
        self.menu_selection = MenuSelection()
        self._dialog_intents = []
        self._dialog_probe = None
        self._deferred = DeferredHolds()
        self._tool_active = False
        self._live_deferred_holds: set[str] = set()
        self._move_streak = 0
        self._prev_move_mag = 0.0
        self._menu_wake = threading.Event()
        self._menu_running = False
        self._invalid_since = None
        self._valid_since = None
        self._menu_consuming = False
        self._menu_armed = False
        self._bag_direction: tuple[float, frozenset[Button]] | None = None
        self._last_menu_at = 0.0
        # 建造模式：长按十字键←切换。latched 防止一次长按连续翻转多次。
        self._build_mode = False
        self._pending_build_key = None
        self._build_k_inflight: float | None = None
        self._build_staged_buttons: list[tuple[float, frozenset[Button]]] = []
        self._build_staged_prev: frozenset[Button] = frozenset()
        self._build_north_consumed = False
        self._build_mouse_click: tuple[float, int, int, tuple[int, int, int, int], bool] | None = None
        self._build_exit_requested = False
        self._last_game_pid = 0
        self._was_game_running = False
        self._driver_stalled = False
        self._recovery_state = "normal"
        self._warming_since: float | None = None
        self._stale_since: float | None = None
        self._last_gap_seq: tuple[int, int] | None = None
        self._daemon_running = False
        self._left_diagonal = False
        self._build_toggle_latched = False
        # 建造工具组：点按 RB 在 道路/印花 → 河流 → 山体 间循环。
        self._build_tool_group = 0
        self._tool_cycle_latched = False
        self.touchpad = TouchpadProcessor()
        self.sink = InputSink()
        self.sink.on_synthetic_output = self.input_mode.note_synthetic_output
        self.devices = []
        self.index = index
        self._selected_device_id = ""
        # 健康的手动选择始终优先。持续失效时才接受备用设备的新输入。
        self._device_manually_selected = False
        self._windows_version = _windows_version_tuple()
        self._receiver_look: _ReceiverLook | None = None
        self._policy_device = self._policy_config = None
        self._policy_ready = False
        self._input_preset = "auto"
        self._input_preset_source = "auto"
        self._feedback_preset = "generic_xinput"
        self._read_gaps = self._disconnects = 0
        self._loss_counted = False
        self._op_lock = threading.RLock()
        self._scan_lock = threading.Lock()
        self._restarting = False
        self.fps = max(30, fps)
        self.enabled = True
        self.interval = 1.0 / self.fps
        self._rescan_at = 0.0
        self._gap_seconds = 0.0
        self._disconnect_frames = 0
        self._status_at = 0.0
        self._capture_until = 0.0
        self._was_capturing = False
        # R3 切换的全局鼠标模式：所有手柄通用，右摇杆继续输出相对鼠标位移，
        # 鼠标模式下自动按住 Alt 显现游戏光标；再按一次鼠标模式键（或触控板/打开聊天/物理打字）统一退出。
        self._mouse_mode = False
        self._pending_mouse_mode_exit = False
        self._was_game_sent = False
        # 菜单与探索共用一次长按的锁存，退出菜单后继续按住不会再次发送 Esc。
        self._context_exit_latched = False
        # 物理按住但已被作废的键：HID 超时 / 断连 / 录键结束后，必须等真正
        # 松开再按一次才允许重新触发，避免旧按住状态在恢复时被当成新按下。
        self._last_pressed: frozenset[Button] = frozenset()
        self._stale_pressed: set[Button] = set()
        self._menu_b_exit_latched = False
        self._last_toggle = 0.0
        self._auto_switch_at = float("-inf")
        self._last_control_at = float("-inf")
        self._inactive = False
        # 逐帧异常隔离：单帧异常不再杀死整个主循环（否则表现为「用几分钟突然
        # 不能操控，只能重启」）。连续异常时松手防卡键、节流写日志、超过阈值
        # 尝试重置读取管线，给偶发 ctypes/HID 错误自愈机会。
        self._frame_error_streak = 0
        self._frame_error_logged = 0
        self._profile_cache: dict = {}
        self._last_hub_publish_at = 0.0
        self._last_hub_sig: tuple | None = None
        self._cached_game_status: dict = dict(game_running=False, game_pid=0, foreground=False)
        # P1-2：后台低频监控线程是否接管了慢速枚举 / 窗口状态刷新。
        self._bg_monitor_active = False
        self.hub.publish(
            config=self.engine.config.as_dict(),
            actions=[a.as_dict() for a in ACTION_CATALOG],
            bindings=self.store.bindings,
            build_overrides=self.store.build_overrides,
            build_mode=self._build_mode,
            build_tool_group=self._build_tool_group,
            touchpad_swipes=self.store.touchpad_swipes,
            touchpad=self.touchpad.status_dict(),
            fps=self.fps,
            **self._cached_game_status,
        )

    def _reset_pipeline_locked(self) -> None:
        """重置输入管线状态（不含松键与清反馈），供断连 / 暂停 / 自愈复用。

        必须与 _clear_input_state_locked 保持一致的字段集合：漏掉菜单状态会让
        上一会话的 _menu_consuming 残留，菜单结束后继续吞掉移动 / 视角输入。
        """
        self.engine.reset()
        self._receiver_look = None
        self.resolver.reset()
        self.click_suppressor.reset()
        self.touchpad.reset()
        if self.touchpad.mode == "mouse":
            self.touchpad.set_mode("gesture")
        self.menu_selection.reset()
        self._dialog_intents.clear()
        self._dialog_probe = None
        self._deferred.clear()
        self._tool_active = False
        self._live_deferred_holds.clear()
        self._move_streak = 0
        self._prev_move_mag = 0.0
        self._pending_build_key = None
        self._build_k_inflight = None
        self._build_staged_buttons.clear()
        self._build_staged_prev = frozenset()
        self._build_north_consumed = False
        self._build_mouse_click = None
        self._left_diagonal = False
        self._menu_consuming = False
        self._menu_armed = False
        self._mouse_mode = False
        self._pending_mouse_mode_exit = False
        self._was_game_sent = False
        self._context_exit_latched = False
        self._menu_b_exit_latched = False
        self._bag_direction = None
        self._last_menu_at = 0.0

    def _exit_mouse_mode_locked(
        self,
        *,
        release_all: bool = False,
        release_alt: bool = False,
        suppress_seconds: float = 0.0,
        now: float | None = None,
    ) -> bool:
        """统一退出 R3 全局鼠标模式与 DualSense 触控板鼠标模式，彻底杜绝双源互锁卡住 LALT。"""
        was_mouse = self._mouse_mode or (self.touchpad.mode == "mouse")
        self._mouse_mode = False
        tp_reset = False
        if self.touchpad.mode == "mouse":
            self.touchpad.set_mode("gesture")
            tp_reset = True
        if release_all:
            self.sink.release_all()
        elif release_alt:
            rel_alt = getattr(self.sink, "release_alt", None)
            if callable(rel_alt):
                rel_alt(now=now, suppress_seconds=suppress_seconds)
            else:
                self.sink.release_all()
        if was_mouse or tp_reset:
            self.hub.publish(mouse_mode=False, touchpad=self.touchpad.status_dict())
        return was_mouse

    def _on_physical_kbm_input(self, kind: str, vkey: int = 0) -> None:
        """收到真实物理键盘/鼠标硬件事件时立即退出鼠标模式并释放 LALT。

        仅响应 Win32 Raw Input 中 hDevice != NULL 且非 PETITPAD_EXTRA_INFO 的真实硬件事件，
        绝不会被手柄自身映射出的 WASD / 鼠标位移误触发；带短超时加锁，防止退出阶段死锁。
        """
        if kind == "keyboard" and int(vkey) in _IGNORED_PHYSICAL_VKS:
            return
        if self._build_mode and self.enabled and self._was_game_sent:
            escape = kind == "keyboard" and vkey in (VK["ESC"], VK["K"])
            click = kind == "mouse" and (vkey & 1)
            if escape or click:
                bounds = foreground_game_client()
                if bounds:
                    if escape:
                        self._build_exit_requested = True
                        self._build_mouse_click = None
                    else:
                        left, top, right, bottom = bounds
                        x, y = cursor_pos()
                        cursor_vis = (
                            isinstance(self.sink, InputSink)
                            and USER32 is not None
                            and self.sink.cursor_visible()
                        )
                        if cursor_vis:
                            # When the game exposes the OS cursor for 2D build UI,
                            # wait for actual close evidence (cursor hiding back to
                            # 3D exploration) instead of assuming fixed corner boxes.
                            self._build_mouse_click = (time.monotonic(), x, y, bounds, True)
                        else:
                            # Without OS cursor visibility signal, only accept an
                            # extreme top-right close-X click, never top-left or center.
                            margin = (bottom - top) * 0.06
                            if (top <= y <= top + margin
                                    and right - margin <= x < right):
                                self._build_exit_requested = True
                                self._build_mouse_click = None
        sink_keys = getattr(self.sink, "_keys", ())
        lalt_down = isinstance(sink_keys, (set, frozenset)) and (VK["LALT"] in sink_keys)
        if not (self._mouse_mode or self.touchpad.mode == "mouse" or lalt_down):
            return
        acquired = self._op_lock.acquire(timeout=0.02)
        if not acquired:
            self._pending_mouse_mode_exit = True
            return
        try:
            self._pending_mouse_mode_exit = False
            self._exit_mouse_mode_locked(
                release_alt=True,
                suppress_seconds=PHYSICAL_KBM_ALT_SUPPRESS_SECONDS,
            )
        finally:
            self._op_lock.release()

    def _trace_input(self, event, reading=None):
        if self.input_tracer.enabled:
            self.input_tracer.record_trigger(event, self._device(), reading, self.engine,
                                             self.sink, self._input_preset)

    def _backend_has_stalled_slots(self) -> bool:
        xi = getattr(self.manager, "xinput", None)
        wm = getattr(self.manager, "winmm", None)
        return bool(getattr(xi, "stalled_slots", None) or getattr(wm, "stalled_slots", None))

    def _backend_has_warming_slots(self) -> bool:
        xi = getattr(self.manager, "xinput", None)
        return bool(getattr(xi, "warming_slots", None))

    def _backend_recovery_exhausted(self) -> bool:
        xi = getattr(self.manager, "xinput", None)
        fn = getattr(xi, "recovery_exhausted", None)
        return bool(fn()) if callable(fn) else False

    def _compute_connection_status(
        self,
        device,
        *,
        reading_connected: bool | None = None,
        data_ok: bool | None = None,
        warming: bool = False,
        stale: bool = False,
    ) -> tuple[str, str]:
        if self.hub.stop_event.is_set():
            code = "exiting"
        elif self._backend_recovery_exhausted() or self._frame_error_streak >= 30:
            code = "service_fault"
        elif not self.enabled:
            code = "paused"
        elif device is None:
            idle_rx = getattr(self.manager, "idle_receivers", ()) or ()
            code = "receiver_waiting" if idle_rx else "disconnected"
        elif self._driver_stalled:
            code = "driver_unresponsive"
        elif self._recovery_state in ("fault_confirmed", "isolating", "rediscovering", "verifying"):
            code = "reconnecting"
        elif warming:
            code = "initializing"
        elif stale or self._disconnect_frames > 0:
            code = "input_delayed"
        elif reading_connected is False and self._loss_counted:
            code = "device_disconnected"
        elif reading_connected and data_ok is False:
            code = "connected"
        elif reading_connected:
            code = "input_ok"
        else:
            code = "connected"
        return code, CONNECTION_STATUS_LABELS.get(code, code)

    def restart_mapping_service(self) -> dict:
        """真正重启映射服务：保留用户配置/改键/震动/校准，彻底重建设备管理与输入会话并校验线程存活。"""
        # Keep the current mapping active if a scan already owns the device list.
        # Do not queue concurrent restart requests behind a blocked driver.
        if not self._scan_lock.acquire(blocking=False):
            return {"ok": False, "error": "设备正在扫描或重建，请稍后重试"}
        try:
            with self._op_lock:
                if self.hub.stop_event.is_set():
                    return {"ok": False, "error": "正在退出"}
                self._restarting = True
                self.diag_ring.service_restarts += 1
                self.diag_ring.record_lifecycle("service_restart", f"count={self.diag_ring.service_restarts}")
                self.sink.release_reason = "重启映射服务"
                try:
                    self.sink.release_all_bounded(3)
                except Exception:
                    self.sink.release_all()
                had_pacer_ref = getattr(self.sink, "_pacer_thread", None) is not None
                pacer_was_running = bool(getattr(self.sink, "pacer_active", False))
                should_start_pacer = bool(
                    self._daemon_running
                    or pacer_was_running
                    or had_pacer_ref
                    or self.hub.last_tick is not None
                )
                old_manager = self.manager
                old_streaming = bool(getattr(getattr(old_manager, "xinput", None), "_streaming_enabled", False))
                should_stream = bool(self._daemon_running or old_streaming)
            if self.feedback is not None:
                self.feedback.invalidate()
            # The old manager owns all device cleanup. Never wait for a driver
            # while holding the input lock, or send a second synchronous zero.
            self.sink.stop_look_pacer()
            stop_confirmed = old_manager.close() is not False
            clear_hid_meta_cache()
            with self._op_lock:
                if self.hub.stop_event.is_set():
                    return {"ok": False, "error": "正在退出"}
                self.manager = GamepadManager()
                self.backend = self.manager.xinput
                if global_stuck_exhausted():
                    self.hub.publish(
                        recovery_exhausted=True,
                        connection_status="service_fault",
                        connection_status_label=CONNECTION_STATUS_LABELS["service_fault"],
                        notice="底层驱动读取线程持续阻塞且已达进程上限，请完全退出 PetitPad 后重新启动。",
                        notice_at=time.time(),
                    )
                    return {
                        "ok": False,
                        "error": "底层驱动调用持续阻塞且滞留线程已达上限，请完全退出 PetitPad 后重新启动。",
                        "recovery_exhausted": True,
                        "requires_full_restart": True,
                        "pacer_active": bool(getattr(self.sink, "pacer_active", False)),
                        "global_stuck_threads": global_stuck_thread_count(),
                    }
                if isinstance(self.config_store, ConfigStore):
                    try:
                        self.manager.winmm.axes.load(self.config_store.path.with_name("winmm-axes.json"))
                    except Exception:
                        pass
                if self.feedback is not None:
                    worker = getattr(self.feedback, "worker", None)
                    if worker is None or not worker.is_alive():
                        try:
                            self.feedback.close()
                        except Exception:
                            pass
                        try:
                            self.feedback = FeedbackService()
                            self.feedback.start()
                            self.feedback_error = ""
                        except Exception as exc:
                            self.feedback_error = str(exc)
                            self.feedback = None
                self._reset_pipeline_locked()
                self._clear_driver_stall_locked()
                self._last_pressed = frozenset()
                self._stale_pressed.clear()
                self._disconnect_frames = 0
                self._last_gap_seq = None
                self._gap_seconds = 0.0
                self._loss_counted = False
                self._warming_since = None
                self._stale_since = None
                self._policy_ready = False
                self._recovery_state = "normal"
                self._frame_error_streak = 0
                self.hub.scan_failures = 0
                self.hub.hid_delay_since = None
                self.hub.window_delay_since = None
                if should_stream:
                    self.manager.start_xinput_streaming()
                if should_start_pacer:
                    self.sink.start_look_pacer()
            scanned = self.manager.scan()
            with self._op_lock:
                if self.hub.stop_event.is_set():
                    return {"ok": False, "error": "正在退出"}
                self._rescan_at = time.monotonic() + RESCAN_INTERVAL
                self._apply_scanned_devices_locked(scanned)
                dev = self._device()
                exhausted = self._backend_recovery_exhausted()
                pacer_ok = bool(getattr(self.sink, "pacer_active", False))
                ok = (not exhausted) and (pacer_ok if should_start_pacer else True)
                st_code, st_label = self._compute_connection_status(
                    dev, reading_connected=(dev is not None), data_ok=(dev.data_ok if dev else False),
                )
                self.hub.publish(
                    device=dev.as_dict() if dev is not None else None,
                    devices=[d.as_dict() for d in self.devices],
                    profile=self._profile(dev.kind).as_dict() if dev is not None else None,
                    connection_status=st_code,
                    connection_status_label=st_label,
                    recovery_exhausted=exhausted,
                    idle_receivers=list(getattr(self.manager, "idle_receivers", ()) or ()),
                    notice=("映射服务未完全恢复，请完全退出后重启。" if not ok else
                            "映射服务已重建，旧设备停震尚未确认。" if not stop_confirmed else
                            "映射服务已重建并重新扫描手柄，配置已保留。"),
                    notice_at=time.time(),
                )
                reply = {
                    "ok": ok,
                    "devices": len(self.devices),
                    "restarts": self.diag_ring.service_restarts,
                    "stop_confirmed": stop_confirmed,
                    "connection_status": st_code,
                    "pacer_active": pacer_ok,
                    "streaming": bool(getattr(self.manager.xinput, "_streaming_enabled", False)),
                    "recovery_exhausted": exhausted,
                    "global_stuck_threads": global_stuck_thread_count(),
                }
                if not ok:
                    reply["error"] = "视角输出线程未能恢复运行" if (should_start_pacer and not pacer_ok) else "读取恢复上限已耗尽"
                return reply
        finally:
            with self._op_lock:
                self._restarting = False
            self._scan_lock.release()

    def _clear_driver_stall_locked(self) -> None:
        """清除旧设备会话遗留的读取超时状态与计时，避免拔除或切设备后持续误报。"""
        if self._driver_stalled or self.hub.driver_delay_since is not None:
            self._driver_stalled = False
            self.hub.driver_delay_since = None
            self.hub.publish(driver_stalled=False)

    def _schedule_fault_dump(self, reason: str) -> None:
        try:
            snap = self.hub.snapshot()
            fb = self.feedback.state(full=False) if self.feedback is not None else {}
            self.diag_ring.schedule_async_dump(snap, fb, reason)
        except Exception:
            pass

    def _build_conflict_buttons(self) -> frozenset[Button]:
        """返回普通模式与建造模式单键映射存在差异的按键（用于 Y 确认期间有界暂存）。"""
        normal = self.store.effective_bindings(False, self._build_tool_group)
        build = self.store.effective_bindings(True, self._build_tool_group)
        conflict: set[Button] = set()
        for act_id in set(normal) | set(build):
            if normal.get(act_id, "") == build.get(act_id, ""):
                continue
            for raw in (normal.get(act_id, ""), build.get(act_id, "")):
                for mod, key in parse_chords(raw):
                    if mod is None:
                        conflict.add(key)
        conflict.difference_update((Button.NORTH, Button.L1, Button.EAST))
        return frozenset(conflict)

    def _k_pulse_in_flight(self) -> bool:
        """检查 K 按键脉冲是否仍在发送或重试队列中。"""
        k_vk = VK["K"]
        until = getattr(self.sink, "_key_pulse_until", None)
        if isinstance(until, dict) and k_vk in until:
            return True
        queue = getattr(self.sink, "_key_pulse_queue", None)
        if isinstance(queue, list):
            for item in queue:
                if isinstance(item, tuple) and item and k_vk in item[0]:
                    return True
        return False

    def _clear_input_state_locked(self) -> None:
        """在锁内统一释放输出并重置引擎、组合键和触控板状态。"""
        self.sink.release_all()
        self._trace_input("release")
        self._reset_pipeline_locked()
        self.haptic_runtime.reset()
        if self.feedback is not None:
            self.feedback.invalidate()
        else:
            self.manager.clear_feedback(self._device())

    def _invalidate_held_keys_locked(self) -> None:
        """作废旧按住序列：释放输出并记住当前物理按键，等松开后才重新触发。"""
        if self._last_pressed:
            self._stale_pressed.update(self._last_pressed)
        self._clear_input_state_locked()

    def _release_outputs_locked(self) -> None:
        """失焦 / 暂停 / 断连路径：有未确认松键就继续尝试，不受 active 标志限制。"""
        if self.sink.has_pending_release():
            self.sink.release_all()

    def _effective_physical_buttons(self, reading: Reading) -> frozenset[Button]:
        """把模拟扳机（LT/RT）按引擎阈值并入物理按键集合，避免暂停/录键恢复后漏过滤。"""
        pressed = set(reading.pressed)
        cfg = self.engine.config
        l_thresh = cfg.trigger_release if Button.L2 in self._stale_pressed else cfg.trigger_threshold
        r_thresh = cfg.trigger_release if Button.R2 in self._stale_pressed else cfg.trigger_threshold
        if reading.left_trigger > l_thresh if Button.L2 in self._stale_pressed else reading.left_trigger >= l_thresh:
            pressed.add(Button.L2)
        if reading.right_trigger > r_thresh if Button.R2 in self._stale_pressed else reading.right_trigger >= r_thresh:
            pressed.add(Button.R2)
        return frozenset(pressed)

    def _filtered_reading(self, reading: Reading) -> Reading:
        """过滤仍在物理按住但已被作废的键（含 LT/RT 模拟扳机），直到它们真正松开。"""
        if not self._stale_pressed:
            return reading
        physical = self._effective_physical_buttons(reading)
        self._stale_pressed.intersection_update(physical)
        if not self._stale_pressed:
            return reading
        return replace(
            reading,
            pressed=frozenset(p for p in reading.pressed if p not in self._stale_pressed),
            left_trigger=0.0 if Button.L2 in self._stale_pressed else reading.left_trigger,
            right_trigger=0.0 if Button.R2 in self._stale_pressed else reading.right_trigger,
        )

    def set_enabled(self, enabled: bool) -> None:
        with self._op_lock:
            if enabled and not self.enabled:
                axes = getattr(getattr(self.manager, "winmm", None), "axes", None)
                if axes is not None:
                    axes.sessions.clear()
            self.enabled = bool(enabled)
            if not self.enabled and not self._inactive:
                self.sink.release_reason = "暂停映射"
                self._invalidate_held_keys_locked()
                self._inactive = True
            self.hub.publish(
                enabled=self.enabled,
                active_actions=[] if not self.enabled else self.hub.snapshot().get("active_actions", []),
                active_modifiers=[] if not self.enabled else self.hub.snapshot().get("active_modifiers", []),
            )

    @staticmethod
    def _is_dualsense(device) -> bool:
        """只对原生 HID 直连的 DualSense 成立。

        XInput 虚拟设备、DS4、Switch Pro、国产手柄一律排除，避免自动显现
        鼠标光标的特殊优化外溢到其它手柄的键位与组合键上。
        """
        if device is None:
            return False
        return (
            bool(getattr(device, "native_hid", False))
            and device.kind == Kind.PLAYSTATION
            and int(getattr(device, "vid", 0) or 0) == SONY_VID
            and int(getattr(device, "pid", 0) or 0) in DUALSENSE_PIDS
        )

    def _auto_show_mouse_hold(self, device, mode: str) -> bool:
        """DualSense 专用：切到触控板鼠标模式时自动按住 Alt 显现游戏内光标。

        全局开关 auto_alt_mouse_mode 默认开启且仍可手动关闭；RS/R3 的
        show_mouse(Alt) 手动显现键位保持不变。其它手柄一律不自动发送 Alt。
        """
        return bool(
            mode == "mouse"
            and self.engine.config.auto_alt_mouse_mode
            and self._is_dualsense(device)
        )

    def update_config(self, patch: dict) -> dict:
        with self._op_lock:
            updated = self.engine.config.update(patch)
            self.config_store.save(self.engine.config)
            self.hub.publish(config=updated)
            return updated

    def update_bindings(
        self,
        bindings_patch: dict | None = None,
        touchpad_swipes_patch: dict | None = None,
        build_overrides_patch: dict | None = None,
    ) -> dict:
        with self._op_lock:
            data = self.store.update(bindings_patch, touchpad_swipes_patch, build_overrides_patch)
            self.resolver.reset()
            self.click_suppressor.reset()
            cancel_enter = getattr(self.sink, "cancel_pending_enter", None)
            if callable(cancel_enter):
                cancel_enter()
            self.hub.publish(
                bindings=data["bindings"],
                build_overrides=data["build_overrides"],
                touchpad_swipes=data["touchpad_swipes"],
            )
            return data

    def reset_bindings(self) -> dict:
        with self._op_lock:
            data = self.store.reset()
            self.resolver.reset()
            self.click_suppressor.reset()
            cancel_enter = getattr(self.sink, "cancel_pending_enter", None)
            if callable(cancel_enter):
                cancel_enter()
            self._build_mode = False
            self._build_toggle_latched = False
            self._build_tool_group = 0
            self._tool_cycle_latched = False
            self.hub.publish(
                bindings=data["bindings"],
                build_overrides=data["build_overrides"],
                touchpad_swipes=data["touchpad_swipes"],
                build_mode=False,
                build_tool_group=0,
            )
            return data

    def input_trace_snapshot(self) -> dict:
        other = self._other_instances
        if not self._bg_monitor_active:
            other = other_petitpad_count()
            self._other_instances = other
        return self.input_tracer.snapshot(
            build_id=build_fingerprint(),
            config=self.engine.config.as_dict(),
            bindings=self.store.bindings,
            mutex_owner=self.mapping_mutex_owner,
            other_instances=other,
        )

    def set_input_trace(self, *, enabled: bool | None = None, clear: bool = False) -> dict:
        if clear:
            self.input_tracer.clear()
        if enabled is not None:
            on = self.input_tracer.set_enabled(bool(enabled))
            self.hub.publish(input_trace_enabled=on)
        return self.input_trace_snapshot()

    def set_touchpad_mode(self, mode: str) -> str:
        with self._op_lock:
            m = self.touchpad.set_mode(mode)
            self.hub.publish(touchpad=self.touchpad.status_dict())
            return m

    def set_capture(self, active: bool) -> bool:
        with self._op_lock:
            target = bool(active)
            if target:
                self.sink.release_reason = "录键"
                self._capture_until = time.monotonic() + CAPTURE_TIMEOUT
                self._invalidate_held_keys_locked()
            else:
                self._capture_until = 0.0
                # 保存 / 取消录键时按住的键不能立刻打进游戏；松开并再次按下才生效。
                self._invalidate_held_keys_locked()
            self.hub.publish(
                capture_active=target,
                active_actions=[] if target else self.hub.snapshot().get("active_actions", []),
                active_modifiers=[] if target else self.hub.snapshot().get("active_modifiers", []),
            )
            return target

    def configure_winmm(self, payload: dict) -> None:
        with self._op_lock:
            dev = self._device()
            if not dev or dev.transport != "winmm" or dev.device_id != payload.get("device"):
                raise ValueError("请选择当前连接的 DirectInput 手柄")
            self.manager.winmm.axes.update(dev.index, payload.get("token"),
                                           payload.get("op"), payload.get("layout"))
            self._invalidate_held_keys_locked()

    def _sync_input_policy(self, device):
        cfg = getattr(getattr(self.feedback, "store", None), "config", None)
        if self._policy_ready and device is self._policy_device and cfg is self._policy_config:
            return
        self._policy_ready = True
        self._policy_device, self._policy_config = device, cfg
        if device and not device.session_key:
            import secrets
            device.session_key = secrets.token_hex(12)
        reader = self.manager.feedback_reader(device) if device and device.native_hid and self.feedback else None
        # 输入稳定性策略与震动预设彻底解耦：赤兔 LT/RT 保护只由实体设备身份决定，
        # 绝不受震动预设（含旧北通/Xbox 震动配置）影响。震动预设仍单独解析供 UI/渲染使用。
        self._input_preset, self._input_preset_source = resolve_input_profile(
            cfg or {}, device=device, reader=reader)
        self._feedback_preset, _ = resolve_device_preset(cfg or {}, device=device, reader=reader)
        self.engine.chitu = device is not None and self._input_preset == CHITU_PID
        if isinstance(self.feedback, FeedbackService):
            self.feedback.set_connected_device(device)
            self.feedback.input_diagnostics = self._input_diagnostics()

    def _input_diagnostics(self):
        frames, minimum = self.engine.trigger_policy
        return dict(preset=self._input_preset, source=getattr(self, "_input_preset_source", "auto"),
                    chituProtection=bool(getattr(self.engine, "chitu", False)),
                    feedbackPreset=getattr(self, "_feedback_preset", "generic_xinput"),
                    presetsIndependent=True,
                    frames=frames, holdMs=round(minimum * 1000),
                    recoveredLows=self.engine.recovered_lows, readGaps=self._read_gaps,
                    disconnects=self._disconnects, lastLeftUp=getattr(self.sink, "last_left_up", ""))

    def select_device(self, device_id: str, *, manual: bool = True) -> bool:
        with self._op_lock:
            for i, dev in enumerate(self.devices):
                if dev.device_id == device_id:
                    changed = (self._selected_device_id != dev.device_id) or (self.index != i)
                    if changed:
                        self.sink.release_reason = "切换手柄"
                        self._clear_driver_stall_locked()
                        self._invalidate_held_keys_locked()
                        # Suppression belongs to the old pad, not the new user's first press.
                        self._last_pressed = frozenset()
                        self._stale_pressed.clear()
                        self._last_control_at = float("-inf")
                        self._disconnect_frames = 0
                    self._sync_input_policy(dev)
                    self._invalid_since = None
                    self.index = i
                    self._selected_device_id = dev.device_id
                    if changed:
                        self._trace_input("manual-switch" if manual else "auto-switch")
                    if manual:
                        self._device_manually_selected = True
                    self.hub.publish(
                        autoSelectReason="手动选择" if manual else "检测到有效输入",
                        device=dev.as_dict(),
                        devices=[d.as_dict() for d in self.devices],
                        profile=self._profile(dev.kind).as_dict(),
                        reading=Reading().as_dict() if changed else self.hub.snapshot().get("reading", Reading().as_dict()),
                        active_actions=[],
                        active_modifiers=[],
                    )
                    return True
            return False

    def force_rescan(self) -> list[dict]:
        with self._scan_lock:
            clear_hid_meta_cache()
            devices = self.manager.scan()
            with self._op_lock:
                self._rescan_at = time.monotonic() + RESCAN_INTERVAL
                self._apply_probe_locked(devices)
                device = self._device()
                payload = [d.as_dict() for d in self.devices]
                self.hub.publish(
                    device=device.as_dict() if device is not None else None,
                    devices=payload,
                    profile=self._profile(device.kind).as_dict() if device is not None else None,
                )
                return payload

    def rumble_detailed(self, strength: float = 0.45, duration: float = 0.22) -> tuple[bool, str, bool]:
        """统一震动入口：返回 (ok, reason, blocked)，禁止绕过紧急停止或握把静音设置。"""
        with self._op_lock:
            if self.feedback is not None and self.feedback.inhibit:
                return False, "触觉反馈已紧急停止，请先在「触觉」页恢复", True
            device = self._device()
            if device is None:
                return False, "请先连接支持震动的实体手柄", False
            if device.transport == "xinput" and not device.connected:
                return False, "XInput 手柄已断开，请重新连接", True
            native_switch = device.native_hid and device.kind == Kind.SWITCH
            native_sony = device.native_hid and device.kind == Kind.PLAYSTATION
            if self._is_dualsense(device) or native_sony or device.transport == "xinput" or native_switch:
                if self.manager.feedback_reader(device) is None:
                    if native_switch:
                        if device.pid == 0x2069:
                            return False, "Switch 2 Pro 震动未就绪，请检查 USB 数据线和 WinUSB 初始化状态", True
                        return False, "Switch Pro 震动未就绪，请检查连接和震动握手状态", True
                    caps = describe_device_capabilities(device, None)
                    return False, caps.hint or "手柄震动通道尚未就绪，请重新插拔或刷新设备", True
                if self.feedback is None or not self.feedback.worker.is_alive():
                    return False, "触觉服务未运行，请重新启动 PetitPad", True
                try:
                    self.feedback.command("rumble", dict(strength=strength, duration=duration))
                    return True, "", False
                except ValueError as exc:
                    return False, str(exc), True
            caps = describe_device_capabilities(device, None)
            if not caps.rumble_supported:
                return False, caps.hint or "当前手柄不支持震动", True
            ok = self.manager.rumble(device, strength=strength, duration=duration)
            return ok, ("" if ok else "当前手柄不支持震动"), False

    def rumble(self, strength: float = 0.45, duration: float = 0.22) -> bool:
        return self.rumble_detailed(strength, duration)[0]

    def set_haptic_game_events(self, events: dict) -> dict:
        with self._op_lock:
            self.haptic_game_events = dict(events) if isinstance(events, dict) else {}
            return dict(self.haptic_game_events)

    def test_haptics(self) -> bool:
        return self.rumble()

    def test_wheel(self, direction: int = 1, count: int = 3) -> bool:
        """界面诊断用：直接向系统发滚轮事件，不要求游戏前台。"""
        return self.sink.wheel_test(direction, count)

    def _hotkey(self) -> None:
        if USER32 is None:
            return
        pressed = bool(USER32.GetAsyncKeyState(TOGGLE_HOTKEY) & 0x0001)
        if pressed and time.monotonic() - self._last_toggle > 0.4:
            self._last_toggle = time.monotonic()
            self.set_enabled(not self.enabled)

    def _rescan(self, now: float, pads: list[dict] | None = None) -> bool:
        """同步重扫：界面「重新扫描」与后台线程缺席时的兜底。

        枚举、开关设备只与其他扫描串行，映射锁只保护结果提交。
        """
        with self._scan_lock:
            if now < self._rescan_at:
                return False
            self._rescan_at = now + RESCAN_INTERVAL
            devices = self.manager.scan(pads=pads) if pads is not None else self.manager.scan()
            with self._op_lock:
                return self._apply_probe_locked(devices)

    def _apply_probe_locked(self, devices):
        # XInput enumeration is just another poll. Only the input loop can
        # expire its grace period. A confirmed slot migration is different.
        old = self._device()
        if (old and self.enabled and old.transport == "xinput" and not self._loss_counted
                and not any(d.device_id == old.device_id for d in devices)):
            migrated = any(d.transport == "xinput" and (
                (old.serial and old.serial == d.serial) or (old.path and old.path == d.path))
                for d in devices)
            if not migrated:
                devices = [*devices, old]
                if isinstance(self.manager, GamepadManager):
                    self.manager.note_slot_gap(old, expired=False)
        return self._apply_scanned_devices_locked(devices)

    def _apply_scanned_devices_locked(self, devices: list) -> bool:
        """在 _op_lock 内应用一次扫描结果；不触碰 SetupAPI 枚举。"""
        prev_device = self._device()
        prev_id = prev_device.device_id if prev_device is not None else ""
        changed = [(d.device_id, d.kind) for d in devices] != [(d.device_id, d.kind) for d in self.devices]
        previous = {d.device_id: d for d in self.devices}
        for dev in devices:
            old = previous.get(dev.device_id)
            if old and old.vid == dev.vid and ((old.serial and old.serial.casefold() == dev.serial.casefold()) or
                        (dev.serial == old.serial and dev.path.casefold() == old.path.casefold()
                         and dev.name == old.name)):
                dev.session_key = old.session_key
        prev_phys = str(getattr(prev_device, "physical_device_id", "") or "") if prev_device is not None else ""
        unique_phys_match = None
        unique_phys_idx = None
        # A model or VID/PID identifies a family, never a particular controller.
        if prev_phys.startswith(("phys:model:", "phys:usb:")):
            prev_phys = ""
        if prev_phys:
            phys_hits = [
                (idx, d) for idx, d in enumerate(devices)
                if str(getattr(d, "physical_device_id", "") or "") == prev_phys
            ]
            if len(phys_hits) == 1 and sum(d.physical_device_id == prev_phys for d in self.devices) == 1:
                unique_phys_idx, unique_phys_match = phys_hits[0]
        elif prev_device is not None and prev_device.serial:
            ser_l = prev_device.serial.casefold()
            ser_hits = [
                (idx, d) for idx, d in enumerate(devices)
                if d.vid == prev_device.vid and d.serial and d.serial.casefold() == ser_l
            ]
            if len(ser_hits) == 1:
                unique_phys_idx, unique_phys_match = ser_hits[0]

        same_slot = next((d for d in devices if d.device_id == prev_id), None)
        followed_same_phys = unique_phys_match is not None
        target_dev_for_diff = unique_phys_match if followed_same_phys else same_slot
        same_phys = bool(
            target_dev_for_diff and prev_device
            and (
                followed_same_phys
                or (prev_phys and getattr(target_dev_for_diff, "physical_device_id", "")
                    and getattr(prev_device, "physical_device_id", "")
                    and target_dev_for_diff.physical_device_id == prev_device.physical_device_id)
            )
        )
        slot_migrated = bool(followed_same_phys and prev_device is not None and unique_phys_match.device_id != prev_id)
        mode_switched = bool(
            target_dev_for_diff and prev_device and (
                (getattr(target_dev_for_diff, "connection_mode", "") != getattr(prev_device, "connection_mode", "")
                 and getattr(target_dev_for_diff, "connection_mode", "unconfirmed") != "unconfirmed"
                 and getattr(prev_device, "connection_mode", "unconfirmed") != "unconfirmed")
                or (target_dev_for_diff.vid and prev_device.vid
                    and (target_dev_for_diff.vid, target_dev_for_diff.pid) != (prev_device.vid, prev_device.pid))
            )
        )
        replaced = bool(
            not followed_same_phys and same_slot and (
                (same_slot.serial and prev_device.serial and same_slot.serial.casefold() != prev_device.serial.casefold())
                or (not (same_slot.serial and prev_device.serial)
                    and same_slot.path and prev_device.path and same_slot.path.casefold() != prev_device.path.casefold())
                or mode_switched
            )
        )
        changed = changed or replaced or slot_migrated or mode_switched
        if prev_id and (not target_dev_for_diff or replaced or slot_migrated or mode_switched):
            if not self._loss_counted and not ((mode_switched or slot_migrated) and same_phys):
                self._disconnects += 1
                self._loss_counted = True
            self.sink.release_reason = (
                "三模连接切换" if mode_switched
                else ("手柄槽位迁移" if slot_migrated else "设备移除或更换")
            )
            if not ((mode_switched or slot_migrated) and same_phys):
                self._device_manually_selected = False
            self._last_control_at = float("-inf")
            if (mode_switched or slot_migrated) and same_phys:
                self._invalidate_held_keys_locked()
            else:
                self._clear_input_state_locked()
        self.devices = devices

        if not self.devices:
            self.index = 0
            new_id = ""
            # Device was physically removed: never carry stale held-key suppression
            # across a full unplug/replug so the first press after reconnect works.
            self._last_pressed = frozenset()
            self._stale_pressed.clear()
        else:
            target_id = self._selected_device_id or prev_id
            matched_idx = None
            # 当可靠的唯一物理身份仍在线时，优先跟随原物理设备（即使原槽位已被另一手柄占用）。
            if unique_phys_idx is not None:
                matched_idx = unique_phys_idx
            elif target_id:
                for idx, dev in enumerate(self.devices):
                    if dev.device_id == target_id:
                        matched_idx = idx
                        break
            if matched_idx is not None:
                self.index = matched_idx
            elif self.index >= len(self.devices):
                self.index = 0
            active = self.devices[self.index]
            active_same_phys = bool(
                prev_device is not None
                and (
                    (unique_phys_match is active)
                    or (prev_phys and getattr(active, "physical_device_id", "") == prev_phys)
                )
            )
            if target_id and target_id != active.device_id and not active_same_phys:
                self._last_pressed = frozenset()
                self._stale_pressed.clear()
                self._auto_switch_at = float("-inf")
            self._selected_device_id = active.device_id
            new_id = active.device_id

        self._sync_input_policy(self._device())
        if prev_id != new_id or replaced or mode_switched:
            prev_desc = (
                f"{prev_device.name}[{getattr(prev_device, 'connection_mode', prev_device.transport)}]"
                if prev_device is not None else "无"
            )
            cur_dev = self._device()
            next_desc = (
                f"{cur_dev.name}[{getattr(cur_dev, 'connection_mode', cur_dev.transport)}]"
                if cur_dev is not None else "无"
            )
            self.diag_ring.record_device_switch(prev_desc, next_desc, "mode_switch" if mode_switched else "scan")
        # 严禁仅因扫描列表为空就清除未恢复的 driver_stalled（后台卡死或恢复预热 warming 导致的空扫描 ≠ 真实物理拔出）。
        # 仅在切到另一健康设备，或底层 stalled_slots 与 warming_slots 均已清空（如真实拔出 rc=1167）时才清除故障态。
        if not self.devices:
            if not self._backend_has_stalled_slots() and not self._backend_has_warming_slots():
                self._clear_driver_stall_locked()
                if self._recovery_state != "normal":
                    self._recovery_state = "normal"
                    self.diag_ring.set_recovery_state("normal", "device_unplugged")
        elif prev_id != new_id or replaced or mode_switched:
            self._clear_driver_stall_locked()
        if prev_id != new_id or replaced or mode_switched:
            self._invalid_since = None
            self.hub.publish(autoSelectReason="扫描选择" if new_id else "未连接")
            self._disconnect_frames = 0
            self._last_gap_seq = None
            self._gap_seconds = 0.0
            self._warming_since = self._stale_since = None
            if not prev_id:
                self._reset_pipeline_locked()
        self._trace_input("scan-switch" if prev_id != new_id or replaced or mode_switched else "scan")
        return changed

    def _refresh_game_status(self, now: float) -> dict:
        """前台状态只由后台低频线程刷新；主循环直接读缓存，绝不在这里调 game_status()。"""
        if self._bg_monitor_active:
            return self._cached_game_status
        if now >= self._status_at:
            self._status_at = now + STATUS_INTERVAL
            self._cached_game_status = game_status()
        return self._cached_game_status

    def _background_monitor(self, stop: threading.Event) -> None:
        """P1-2 后台低频线程：锁外做耗时的 HID 枚举与游戏窗口检查。

        - list_hid_pads() 是模块级纯枚举，不持有 _op_lock / manager._lock，
          不触碰 reader 生命周期；即使被慢速 SetupAPI 卡住，主循环仍按 120Hz 推进；
        - scan(pads=...) 仍保留 WinMM 独立发现链，绝不退回「设备列表为空才探测」；
        - game_status() 同样在锁外计算，只把结果在锁内写入 _cached_game_status。
        """
        next_rescan = next_process_check = next_scan_error_log = 0.0
        next_status = 0.0
        last_pads = []
        enumerate_pads, battery = _MonitorCall(), _MonitorCall()
        window_status, processes = _MonitorCall(), _MonitorCall()
        foreground = _MonitorCall()
        self.hub.scan_progress_at = time.monotonic()
        try:
            while not stop.is_set():
                now = time.monotonic()
                self.hub.monitor_progress_at = now
                if now >= next_rescan:
                    next_rescan = now + RESCAN_INTERVAL
                    try:
                        pads = enumerate_pads.poll(list_hid_pads, .35)
                        last_pads = pads
                        self.hub.hid_delay_since = None
                        self.hub.publish(hid_scan_delayed=False)
                    except Exception:
                        # SetupAPI failure must not stop XInput/WinMM discovery.
                        pads = last_pads
                        if self.hub.hid_delay_since is None:
                            self.hub.hid_delay_since = now
                        self.hub.publish(hid_scan_delayed=True)
                        if now >= next_scan_error_log:
                            _log_runtime_error("HID 枚举失败，沿用上次设备信息并继续扫描其他通道")
                            next_scan_error_log = now + 60.0
                    if stop.is_set():
                        break
                    if pads is not None:
                        try:
                            self.hub.scan_started = time.monotonic()
                            scan_t0 = time.monotonic()
                            with self._scan_lock:
                                if stop.is_set():
                                    break
                                self._rescan_at = time.monotonic() + RESCAN_INTERVAL
                                if self._backend_has_stalled_slots():
                                    recover_fn = getattr(self.manager, "recover_stalled_slots", None)
                                    if callable(recover_fn):
                                        rebuilt = recover_fn(reason="bg_scan_stall")
                                        if rebuilt:
                                            self.diag_ring.record_event("session_rebuilt", f"slots={rebuilt}")
                                scanned = self.manager.scan(pads=pads)
                                self.diag_ring.record_scan_duration((time.monotonic() - scan_t0) * 1000.0)
                                with self._op_lock:
                                    if stop.is_set():
                                        break
                                    self._apply_probe_locked(scanned)
                                    self.hub.scan_progress_at = time.monotonic()
                                    self.hub.scan_failures = 0
                            # 驱动电量调用可能耗时数十毫秒，不能持有输入锁或设备锁。
                            if not stop.is_set() and isinstance(self.manager, GamepadManager):
                                try:
                                    battery.poll(lambda devices=scanned: self.manager.refresh_batteries(devices), .2)
                                except Exception:
                                    # Battery telemetry is independent of device discovery.
                                    pass
                        except Exception:
                            self.hub.scan_failures += 1
                            if now >= next_scan_error_log:
                                _log_runtime_error("设备扫描失败，保留现有设备并等待下次扫描")
                                next_scan_error_log = now + 60.0
                        finally:
                            self.hub.scan_started = None
                if now >= next_process_check:
                    next_process_check = now + 10.0
                    try:
                        other_cnt = processes.poll(other_petitpad_count, .1)
                    except Exception:
                        other_cnt = self._other_instances
                    if other_cnt != self._other_instances:
                        self._other_instances = other_cnt
                        self.hub.publish(other_instances=other_cnt)
                if now >= next_status:
                    next_status = now + STATUS_INTERVAL
                    try:
                        gstat = window_status.poll(game_status, .12)
                    except Exception:
                        gstat = None
                    if gstat is not None:
                        self.hub.window_delay_since = None
                    elif not stop.is_set():
                        if self.hub.window_delay_since is None:
                            self.hub.window_delay_since = now
                        # Verify the foreground process independently of the
                        # blocked enumerator. No unbounded replacement threads.
                        try:
                            gstat = foreground.poll(foreground_game_status, .08)
                        except Exception:
                            gstat = None
                        if gstat is None and now - self.hub.window_delay_since > 1.5:
                            gstat = dict(game_running=False, game_pid=0, foreground=False,
                                         game_pid_reason="window_unavailable", game_hwnd=0,
                                         fg_matched=False)
                    if gstat is not None and not stop.is_set():
                        with self._op_lock:
                            self._cached_game_status = gstat
                stop.wait(timeout=0.10)
        finally:
            # 线程异常退出时让主循环恢复同步兜底，避免设备永远不再重扫。
            self._bg_monitor_active = False

    def _menu_monitor(self, stop: threading.Event) -> None:
        # 与 _background_monitor 同样兜底：sample() 只认 ImportError/OSError/
        # ValueError，Pillow 与 ctypes 偶发的 RuntimeError / IndexError /
        # MemoryError 会直接杀死 petitpad-menu 线程，表现为菜单导航悄悄失效。
        # 这里隔离单轮异常、节流写日志并继续循环，绝不静默退出。
        logged = 0
        self._menu_running = True
        while not stop.is_set():
            self._menu_wake.clear()
            now = time.monotonic()
            try:
                cfg = self.engine.config
                self.menu_capture.sample(
                    MENU_NAV_AVAILABLE and (cfg.dialog_navigation or cfg.menu_navigation)
                    and self.enabled and self._device() is not None and now >= self._capture_until,
                    self.menu_selection.scroll_reference,
                    dialogs=cfg.dialog_navigation, bags=cfg.menu_navigation,
                )
                stalled = getattr(self.menu_capture, "stalled", False)
                if not stalled:
                    self.hub.capture_delay_since = None
                elif self.hub.capture_delay_since is None:
                    self.hub.capture_delay_since = now
                self.hub.publish(capture_stalled=stalled)
            except Exception:
                logged += 1
                if logged in (1, 30) or logged % 300 == 0:
                    _log_runtime_error(
                        f"菜单导航采样连续异常 {logged} 次，已跳过本轮并保持线程运行"
                    )
                self.menu_capture.failed_capture()
                if self.hub.capture_delay_since is None:
                    self.hub.capture_delay_since = now
                self.hub.publish(capture_stalled=True)
                # 只解除菜单消费态：菜单识别不上了就立刻把输入还给玩家。
                # 不做整管线 reset，避免误松玩家正按着的移动键。
                with self._op_lock:
                    self.menu_selection.reset()
                    self._dialog_intents.clear()
                    self._dialog_probe = None
                    self._deferred.clear()
                    self._menu_armed = False
                    self._menu_consuming = False
            priority = bool(
                self._dialog_probe is not None
                or self._dialog_intents
                or self.menu_capture.dialog_candidate is not None
                or self.menu_capture.bubble is not None
            )
            interval = FAST_CAPTURE_INTERVAL if priority else CAPTURE_INTERVAL
            self._menu_wake.wait(max(0, interval - (time.monotonic()-now)))
        self._menu_running = False

    def _device(self):
        if not self.devices:
            return None
        if self._selected_device_id:
            for dev in self.devices:
                if dev.device_id == self._selected_device_id:
                    return dev
        return self.devices[min(self.index, len(self.devices) - 1)]

    def _has_control_input(self, reading: Reading) -> bool:
        cfg = self.engine.config
        return bool(reading.connected and reading.data_ok and (
            reading.pressed or reading.touch_active
            or max(reading.left_trigger, reading.right_trigger) >= cfg.trigger_threshold
            or max(abs(reading.left_x), abs(reading.left_y)) > cfg.deadzone_left
            or math.hypot(reading.right_x, reading.right_y) > cfg.deadzone_right
        ))

    def _maybe_switch_xinput_slot(self, now: float, current, reading) -> Reading | None:
        """Return the exact activating sample so a short press survives takeover."""
        if current is None or len(self.devices) < 2:
            self._invalid_since = None
            return None
        # Keep an idle but healthy manual selection indefinitely. Only a sustained
        # invalid stream plus real activity on another pad permits a takeover.
        if self._device_manually_selected:
            if not reading.connected or self._has_control_input(reading):
                self._invalid_since = self._valid_since = None
                return None
            if reading.data_ok:
                # A single neutral packet in a failing stream is not recovery.
                if self._valid_since is None:
                    self._valid_since = now
                if now - self._valid_since >= .35:
                    self._invalid_since = None
                return None
            self._valid_since = None
            if self._invalid_since is None:
                self._invalid_since = now
            if now - self._invalid_since < MANUAL_INVALID_GRACE:
                return None
        else:
            self._invalid_since = None
        if self._has_control_input(reading):
            self._last_control_at = now
            return None
        if reading.connected and reading.data_ok:
            if self.engine._l2_down or self.engine._r2_down:
                self._last_control_at = now
                return None
            if self.sink.has_pending_release():
                return None
        if reading.connected and reading.data_ok and now - self._auto_switch_at < 1.5:
            return None
        if reading.connected and reading.data_ok and now - self._last_control_at < .35:
            return None
        best_id = ""
        for dev in self.devices:
            if dev.device_id == current.device_id:
                continue
            try:
                sample = self.manager.read(dev)
            except OSError:
                continue
            # Change-only HID samples may carry a long-held vector or key.
            # Preserve it on the selected pad, never use it to claim another slot.
            if not sample.stale_motion and self._has_control_input(sample):
                best_id = dev.device_id
                break
        if not best_id:
            return None
        self._auto_switch_at = now
        # manual=False：自动切换不标记为「用户手动选择」，后续若有更活跃设备仍可再切。
        if self.select_device(best_id, manual=False):
            self._device_manually_selected = False
            self.hub.publish(
                notice="当前手柄没有有效输入，已自动切换到正在使用的设备。",
                notice_at=time.time(),
            )
            return sample
        return None

    def _profile(self, kind: Kind):
        profile = self._profile_cache.get(kind)
        if profile is None:
            profile = profile_for(kind)
            self._profile_cache[kind] = profile
        return profile

    def calibrate_context_button(self) -> dict:
        """把当前系统光标在前景《星布谷地》客户区里的相对位置保存为右上角场景按钮坐标。"""
        bounds = foreground_game_client()
        if bounds is None:
            raise ValueError("请先将《星布谷地》切到前台并把鼠标悬停在右上角按钮上")
        left, top, right, bottom = bounds
        h = max(1, bottom - top)
        cx, cy = cursor_pos()
        if not (left <= cx <= right and top <= cy <= bottom):
            raise ValueError("当前鼠标光标不在游戏画面客户区内")
        right_h = round(max(0.02, min(1.50, (right - cx) / float(h))), 4)
        top_h = round(max(0.01, min(0.50, (cy - top) / float(h))), 4)
        updated = self.update_config(
            {"context_button_right_h": right_h, "context_button_top_h": top_h}
        )
        return {
            "right_h": right_h,
            "top_h": top_h,
            "cursor": [cx, cy],
            "bounds": list(bounds),
            "config": updated,
        }

    def _sync_build_mode_locked(
        self,
        *,
        toggling: bool,
        cycling: bool,
        held: set[str] | frozenset[str],
        tapped: set[str] | frozenset[str],
        delivered: bool,
        menu: bool = False,
    ) -> None:
        """仅在菜单过滤之后、确认输入真实送达前台游戏时同步建造模式与工具组。"""
        opened_build = (not menu) and ("planet_build" in tapped)
        exiting_build = self._build_mode and ("phone" in held or "phone" in tapped or "close_ui" in tapped)

        if toggling:
            if delivered and not menu and not self._build_toggle_latched:
                self._build_toggle_latched = True
                self._build_mode = not self._build_mode
                self.hub.publish(build_mode=self._build_mode)
        else:
            self._build_toggle_latched = False
            if delivered:
                if opened_build and not self._build_mode:
                    self._build_mode = True
                    self.hub.publish(build_mode=True)
                elif exiting_build:
                    self._build_mode = False
                    self.hub.publish(build_mode=False)

        if cycling:
            if delivered and not menu and not self._tool_cycle_latched:
                self._tool_cycle_latched = True
                self._build_tool_group = (self._build_tool_group + 1) % 3
                self.hub.publish(build_tool_group=self._build_tool_group)
        else:
            self._tool_cycle_latched = False

    def _apply_build_toggle(
        self,
        held: set[str],
        tapped: set[str],
        *,
        delivered: bool = True,
        menu: bool = False,
    ) -> None:
        """兼容直调接口：剥离建造切换动作并同步建造模式与工具组。"""
        toggling = "build_toggle" in held or "build_toggle" in tapped
        cycling = "build_tool_cycle" in held or "build_tool_cycle" in tapped
        held.discard("build_toggle")
        tapped.discard("build_toggle")
        held.discard("build_tool_cycle")
        tapped.discard("build_tool_cycle")
        self._sync_build_mode_locked(
            toggling=toggling,
            cycling=cycling,
            held=held,
            tapped=tapped,
            delivered=delivered,
            menu=menu,
        )

    def _block_ui_hold(self, *actions: str) -> None:
        """Require a physical release before UI buttons can become gameplay holds."""
        if not self._last_pressed:
            return
        bindings = self.store.effective_bindings(self._build_mode, self._build_tool_group)
        dev = self._device()
        swap = self.engine.config.nintendo_confirm_east and dev and dev.kind == Kind.SWITCH
        for action in actions:
            for _, key in parse_chords(bindings.get(action, "")):
                if swap and key in (Button.SOUTH, Button.EAST):
                    key = Button.SOUTH if key == Button.EAST else Button.EAST
                if key in self._last_pressed:
                    self._stale_pressed.add(key)

    def _route_menu_input(
        self, cmd: Command, tapped: set[str], held: set[str], now: float,
    ) -> tuple[set[str], bool]:
        """Route menus and apply cursor moves only while the captured window is foreground."""
        menu_frame = self.menu_capture.latest
        cfg = self.engine.config
        dialog = bool(menu_frame and menu_frame.layout.kind in ("dialog", "dialog_continue"))
        menu_active = bool(
            menu_frame and (cfg.dialog_navigation if dialog else cfg.menu_navigation)
            and (menu_frame.layout.rows or (cfg.menu_navigation and menu_frame.layout.kind in ("dialog", "bag_item")))
            and now-menu_frame.captured_at <= MAX_FRAME_AGE
        )
        bag_seen = self.menu_capture.bag_seen
        bag_visible = bool(cfg.menu_navigation and bag_seen is not None
                           and now - bag_seen.captured_at <= BAG_EVIDENCE_TTL)
        menu_click = False
        cap = self.menu_capture
        candidate = cap.dialog_candidate if cfg.dialog_navigation and not menu_frame else None
        bubble = cap.bubble if cfg.dialog_navigation and not menu_frame else None
        if bubble and now-bubble.captured_at > MAX_FRAME_AGE:
            bubble = None
        move_mag = max(abs(cmd.move_x), abs(cmd.move_y))
        moving = move_mag > MOVE_THRESHOLD
        cursor_vis = (
            isinstance(self.sink, InputSink)
            and USER32 is not None
            and self.sink.cursor_visible()
        )
        recent_menu = self._last_menu_at > 0.0 and (now - self._last_menu_at) < 0.8
        fresh_negative = (now - cap.checked_at) < MAX_FRAME_AGE
        # Only bypass dialogue verification during sustained, full-deflection
        # exploration movement when there is no UI / cursor / transition cue.
        # A stick pressed on the same frame as A or still returning to center
        # must still check for a newly opened dialogue.
        steady_moving = (
            moving
            and self._move_streak >= 2
            and move_mag >= 0.55
            and move_mag >= self._prev_move_mag - 0.12
        )
        gameplay_bypass = (
            not bubble
            and not cursor_vis
            and not recent_menu
            and (
                getattr(cap, "stalled", False)
                or (self._tool_active and fresh_negative)
                or (steady_moving and fresh_negative and not cap.capturing)
            )
        )
        if menu_active and self._build_mode:
            # Verified NPC dialogue or bag UI means the player is no longer in
            # Planet Build placement mode; clear any stale build flag.
            self._build_mode = False
            self._build_mouse_click = None
            self.hub.publish(build_mode=False)
        evidence = candidate
        if evidence and (bag_visible or now-evidence.captured_at > MAX_FRAME_AGE):
            evidence = None
        if not cfg.dialog_navigation or bag_visible or (menu_frame and not dialog):
            self._dialog_intents.clear()
            self._dialog_probe = None

        # The confirm binding can overlap gameplay actions. Do not touch
        # unrelated bindings or an existing trigger hold.
        actions = ("confirm_click", "interact", "vault", "use_tool")
        probe = self._dialog_probe
        incompatible = (self._mouse_mode or self._build_mode or self.touchpad.mode == "mouse")
        target = evidence or (menu_frame if menu_active and dialog else None)
        if incompatible or (probe and foreground_game_client() != probe[0]):
            self._dialog_probe = probe = None
            self._deferred.clear()
        if target or menu_active or bag_visible or not cfg.dialog_navigation or self._menu_consuming:
            self._deferred.clear()
        if probe and self._menu_running and cap.capturing:
            # The wake-up may start the very first grab after the A edge.
            bounds, pending, deadline = probe
            self._dialog_probe = probe = (bounds, pending, max(deadline, pending[0][0]+.24))
        if probe and target:
            bounds, pending, deadline = probe
            self._dialog_probe = probe = None
            if target.bounds == bounds:
                for start, edges, _ in pending:
                    if (start-.1 <= target.captured_at <= deadline
                            and now-start <= MAX_FRAME_AGE and len(self._dialog_intents) < 4):
                        self._dialog_intents.append((target, edges, start))
                self._block_ui_hold(*actions)
                held.difference_update(actions)

        capture = set()
        if (cfg.dialog_navigation and MENU_NAV_AVAILABLE and "confirm_click" in tapped
                and cmd.just_pressed and not (menu_active or bag_visible or incompatible)):
            # Always wake the screenshot monitor on A press so any newly opened
            # dialogue is detected promptly even after an immediate running jump.
            self._menu_wake.set()
        if (cfg.dialog_navigation and MENU_NAV_AVAILABLE and not (menu_active or evidence or bag_visible)
                and not (self._menu_consuming or incompatible or gameplay_bypass)
                and "confirm_click" in tapped and cmd.just_pressed
                and (self._menu_running or bubble or probe or not self._was_game_sent)):
            bounds = foreground_game_client()
            if bounds:
                if not probe:
                    # Give an active capture or recently responsive worker time
                    # to finish. Never depend on a dead screenshot worker.
                    recent = now - cap.checked_at < MAX_FRAME_AGE
                    limit = (.36 if bubble else .24 if self._menu_running and (recent or cap.capturing)
                             else .145 if self._menu_running else .055)
                    self._dialog_probe = probe = (bounds, [], now+limit)
                if len(probe[1]) < 8:
                    blocked = bool(held.intersection(("interact", "use_tool")))
                    probe[1].append((now, cmd.just_pressed, blocked))
                bindings = self.store.effective_bindings(self._build_mode, self._build_tool_group)

                def active_chords(action):
                    return {(mod, key) for mod, key in parse_chords(bindings.get(action, ""))
                            if key in cmd.pressed and (mod is None or mod in cmd.pressed)}

                confirming = {(mod, key) for mod, key in active_chords("confirm_click")
                              if key in cmd.just_pressed or mod in cmd.just_pressed}
                for action in held.intersection(("interact", "vault")):
                    sources = active_chords(action)
                    if sources and sources <= confirming:
                        capture.add(action)
                tapped.discard("confirm_click")
                self._menu_wake.set()
        if probe:
            bounds, pending, deadline = probe
            if bubble and deadline < pending[0][0]+.36:
                deadline = pending[0][0]+.36
                self._dialog_probe = probe = (bounds, pending, deadline)
            if not self._tool_active and "use_tool" in held:
                capture.add("use_tool")
            # A grab started immediately after A may predate the first drawn
            # dialogue frame (2-3 frames at 60fps). Give a pure A press a 40ms
            # transition grace, while keeping 25ms when RT tool usage or an
            # already-confirmed exploration playback window is active.
            fast_neg = (
                self._deferred.has_live_playback()
                or "use_tool" in self._deferred.queues
                or "use_tool" in capture
                or self._deferred._group_last_release is not None
            )
            neg_grace = 0.025 if fast_neg else DIALOG_TRANSITION_GRACE
            negative = cap.checked_at >= pending[-1][0] + neg_grace and not bubble
            if now >= deadline or negative or getattr(cap, "stalled", False):
                self._dialog_probe = probe = None
                if now-pending[0][0] <= MAX_FRAME_AGE:
                    # A custom confirm pressed during a hold must not turn
                    # into a tool click if that hold ended during capture.
                    if (not cfg.suppress_click_while_tool or cfg.allow_cursor_visible_a_click
                            or any(not blocked for _, _, blocked in pending)):
                        tapped.add("confirm_click")
                else:
                    self._deferred.clear()
                    capture.clear()
        if (not probe and self._deferred.has_active_window(now)
                and not (menu_active or evidence or bag_visible or self._menu_consuming or incompatible)):
            # Route newly pressed actions through the unified deferred timeline
            # while delayed holds or their monotonic release-gap tail are active.
            for act in DEFERRED_ACTIONS:
                if (act in held and act not in self._deferred.queues
                        and act not in self._live_deferred_holds):
                    capture.add(act)
        if capture or self._deferred.queues or self._deferred.has_active_window(now):
            self._deferred.step(now, held, capture, bool(probe), moving=moving)
        self._move_streak = self._move_streak + 1 if moving else 0
        self._prev_move_mag = move_mag

        if evidence and ("confirm_click" in tapped or "use_tool" in held):
            if foreground_game_client() == evidence.bounds:
                if "confirm_click" in tapped and cmd.just_pressed and len(self._dialog_intents) < 4:
                    self._dialog_intents.append((evidence, cmd.just_pressed, now))
                self._block_ui_hold(*actions)
                tapped.difference_update(actions)
                held.difference_update(actions)
                self._menu_wake.set()
        if not (menu_active or evidence):
            self._dialog_intents.clear()
        elif self._dialog_intents:
            self._dialog_intents[:] = [
                item for item in self._dialog_intents
                if now-item[2] <= MAX_FRAME_AGE and (
                    menu_active or not item[0].layout.rows or
                    (evidence and same_layout(item[0].layout, evidence.layout)))
            ]
        if self._menu_consuming and not menu_active:
            self.menu_selection.cancel_confirm()
        # 在菜单过滤前统一将长按转换为一次脉冲，兼容另行绑定的 phone。
        esc_held = held.intersection(("close_ui", "phone"))
        held.difference_update(esc_held)
        if esc_held and not self._menu_b_exit_latched:
            tapped.add("close_ui" if "close_ui" in esc_held else "phone")
        self._menu_b_exit_latched = bool(esc_held)
        if menu_active or bag_visible:
            if menu_active and dialog and (self._mouse_mode or self.touchpad.mode == "mouse"):
                # Dialogue owns the cursor now. Do not leave exploration stuck
                # in the previous R3 mode after the final confirmation.
                self._exit_mouse_mode_locked(release_alt=True, now=now)
            if not self._menu_consuming:
                self.sink.release_all()
                self.click_suppressor.reset()
            # A fresh press on the first stable frame is valid. Holding the
            # interaction that opened the dialog must never skip the first line.
            if not cmd.pressed or (dialog and menu_active and "confirm_click" in tapped and cmd.just_pressed):
                self._menu_armed = True
            if "confirm_click" in tapped or held.intersection(("interact", "vault", "use_tool")):
                self._block_ui_hold("confirm_click", "interact", "vault", "use_tool")
            self._menu_consuming = True
            self._last_menu_at = now if menu_active else max(self._last_menu_at, bag_seen.captured_at)
            if self._menu_armed and ("close_ui" in tapped or "phone" in tapped):
                held.clear()
                # 玩家主动关闭界面：当帧立即退出消费态。等宽限期会让移动、
                # 视角和按键在菜单关掉后继续被吞掉，表现为「退出后卡一下」。
                self.menu_selection.reset()
                self._dialog_intents.clear()
                self._menu_armed = False
                self._menu_consuming = False
                self._bag_direction = None
                return {"close_ui"}, False

            confirm = self._menu_armed and "confirm_click" in tapped
            edges = cmd.just_pressed if self._menu_armed else frozenset()
            tapped = set()
            fast_scroll = self.menu_capture.scroll_preview
            if not confirm and fast_scroll is not None and now - fast_scroll.captured_at <= MAX_FRAME_AGE:
                preview = self.menu_selection.preview_scroll_position(fast_scroll, now, fast=True)
                if (preview is not None and USER32 is not None
                        and foreground_game_client() == fast_scroll.bounds):
                    USER32.SetCursorPos(*preview)
            if menu_active:
                if dialog and self._dialog_intents and foreground_game_client() == menu_frame.bounds:
                    for before, first_edges, pressed_at in self._dialog_intents:
                        if before.bounds != menu_frame.bounds or before.size != menu_frame.size:
                            continue
                        if not before.layout.rows and menu_frame.layout.kind == "dialog_continue":
                            before = replace(before, layout=menu_frame.layout)
                        if same_layout(before.layout, menu_frame.layout):
                            self.menu_selection.step(before, first_edges, True,
                                                     max(pressed_at, before.captured_at), cursor_pos())
                self._dialog_intents.clear()
                digits = frozenset()
                if (menu_frame.layout.kind == "bag_item" and USER32 is not None
                        and foreground_game_client() == menu_frame.bounds):
                    digits = frozenset(
                        number for number in range(1, 10)
                        if (USER32.GetAsyncKeyState(0x30+number) | USER32.GetAsyncKeyState(0x60+number)) & 0x8000
                    )
                queued = self._bag_direction
                self._bag_direction = None
                if (queued and bag_visible and menu_frame.layout.kind in ("bag", "bag_item")
                        and not (edges or confirm or digits) and now - queued[0] <= BAG_DIRECTION_MAX_WAIT):
                    edges = queued[1]
                sync_cursor = menu_frame.layout.kind in ("bag", "bag_item") and (bool(edges) or confirm or bool(digits))
                needs_cursor = sync_cursor or self.menu_selection.kind != menu_frame.layout.kind
                point, click, scroll = self.menu_selection.step(
                    menu_frame, edges, confirm, now, cursor_pos() if needs_cursor else (0, 0),
                    digits=digits, sync_cursor=sync_cursor,
                )
                if (point is not None and USER32 is not None and foreground_game_client() == menu_frame.bounds
                        and USER32.SetCursorPos(*point)):
                    menu_click = click
                    if scroll:
                        tapped.add("wheel_up" if scroll > 0 else "wheel_down")
            else:
                # Keep gameplay mappings suppressed while scrolling invalidates
                # the target coordinates. A pending click cannot cross this gap.
                self.menu_selection.cancel_confirm()
                if bag_seen is not None and now - bag_seen.captured_at <= MAX_FRAME_AGE:
                    preview = self.menu_selection.preview_scroll_position(bag_seen, now)
                    if (preview is not None and USER32 is not None
                            and foreground_game_client() == bag_seen.bounds):
                        USER32.SetCursorPos(*preview)
                if confirm:
                    self._bag_direction = None
                elif edges & BAG_DIRECTIONS:
                    self._bag_direction = (now, edges & BAG_DIRECTIONS)
        elif (not (cfg.dialog_navigation or cfg.menu_navigation)
                or now-self._last_menu_at >= MENU_EXIT_GRACE):
            # 菜单帧消失：只保留极短的防闪烁宽限，宽限过后无条件恢复输入。
            # 原实现按 CONFIRM_TIMEOUT（0.65s）判定，且仍要求「没有按键按住」
            # 才解除，玩家推着摇杆关掉背包时会长时间无法移动。
            self.menu_selection.reset()
            self._menu_armed = False
            self._menu_consuming = False
            self._bag_direction = None
        if self._menu_consuming:
            if not menu_active and ("confirm_click" in tapped or held.intersection(("interact", "vault", "use_tool"))):
                self._block_ui_hold("confirm_click", "interact", "vault", "use_tool")
            held.clear()
            if not menu_active:
                tapped.clear()
        return tapped, menu_click

    def step(self, dt: float) -> None:
        with self._op_lock:
            if self._restarting:
                self._release_outputs_locked()
                return
            now = time.monotonic()
            self.diag_ring.record_input_tick()
            gstat = self._refresh_game_status(now)
            self.diag_ring.note_foreground(bool(gstat.get("foreground")))
            diag = {
                "output_allowed": False,
                "kp20_receiver_camera": False,
                "data_ok": False,
                "frames": 0,
                "last_report_id": "",
                "activity": 0,
                "report_mode": "",
            }
            capturing = now < self._capture_until
            if self._was_capturing and not capturing:
                # 录键超时自然结束：当前按住的键同样是"录制期间的旧键"。
                self._invalidate_held_keys_locked()
            self._was_capturing = capturing
            device = self._device()
            self._sync_input_policy(device)
            if isinstance(self.feedback, FeedbackService):
                self.feedback.input_diagnostics = self._input_diagnostics()
            if device is None or not self.enabled:
                if not self._backend_has_stalled_slots() and not self._backend_has_warming_slots():
                    self._clear_driver_stall_locked()
                elif self.enabled and self._backend_has_stalled_slots():
                    recover_fn = getattr(self.manager, "recover_stalled_slots", None)
                    if callable(recover_fn):
                        rebuilt = recover_fn(reason="stalled_no_device")
                        if rebuilt:
                            self._recovery_state = "rediscovering"
                            self.diag_ring.set_recovery_state("rediscovering", f"rebuilt={rebuilt}")
                            self._rescan_at = 0.0
                if self.feedback is not None:
                    self.feedback.set_connected_device(device, gstat)
                if not self._inactive:
                    self._invalidate_held_keys_locked()
                    self._inactive = True
                self._release_outputs_locked()
                # While paused allow calibration, never forward inputs to the engine.
                paused = Reading().as_dict()
                if device is not None and device.transport == "winmm":
                    axes = self.manager.read(device).winmm_axes
                    if axes:
                        paused["winmm_axes"] = axes
                st_code, st_label = self._compute_connection_status(device, reading_connected=False, data_ok=False)
                self.hub.publish(
                    enabled=self.enabled,
                    device=device.as_dict() if device is not None else None,
                    devices=[d.as_dict() for d in self.devices],
                    profile=self._profile(device.kind).as_dict() if device is not None else None,
                    reading=paused,
                    config=self.engine.config.as_dict(),
                    bindings=self.store.bindings,
                    build_overrides=self.store.build_overrides,
                    build_mode=self._build_mode,
                    build_tool_group=self._build_tool_group,
                    touchpad_swipes=self.store.touchpad_swipes,
                    touchpad=self.touchpad.status_dict(),
                    mouse_mode=self._mouse_mode,
                    active_actions=[],
                    active_modifiers=[],
                    capture_active=capturing,
                    frame_send_ok=True, send_ok=self.sink.last_send_ok,
                    connection_status=st_code,
                    connection_status_label=st_label,
                    recovery_exhausted=self._backend_recovery_exhausted(),
                    idle_receivers=list(getattr(self.manager, "idle_receivers", ()) or ()),
                    **gstat,
                    **diag,
                )
                return

            windows = None
            if (device.transport == "xinput" and self._was_game_sent and not self._disconnect_frames
                    and not (capturing or self._inactive or self._menu_consuming or self._mouse_mode)
                    and self.touchpad.mode != "mouse" and not self.engine.config.target_any_window
                    and isinstance(self.sink, InputSink) and isinstance(self.manager, GamepadManager)):
                windows = getattr(self.manager.xinput, "motor_windows", None)
            if isinstance(windows, dict):
                self.sink.begin_motor_poll(windows, device.index)
            try:
                reading = self.manager.read(device)
            except OSError:
                reading = Reading(connected=False, data_ok=False)
            finally:
                if isinstance(windows, dict):
                    self.sink.end_motor_poll()
            if not self._disconnect_frames:
                self._gap_seconds = 0.
            if not reading.connected:
                self._gap_seconds += min(.05, dt if dt > 0 else 1/120)
            backend = getattr(self.manager, device.transport, None)
            warming = (not reading.connected and device.transport == "xinput"
                       and device.index in getattr(backend, "warming_slots", ()))
            stale = (not reading.connected and device.transport == "xinput"
                     and device.index in getattr(backend, "stale_slots", ()))
            # 只允许同一会话短暂过期后用新样本直接恢复；预热、断开、失焦均清除参考。
            resume = self._receiver_look if self._stale_since is not None else None
            if not stale or capturing or not gstat.get("foreground"):
                self._receiver_look = None
            if warming:
                self._stale_since = None
                if self._warming_since is None:
                    self._warming_since = now
                if now - self._warming_since < 1.0:
                    # 持续读取线程刚启动/重建预热中：非阻塞等待首帧，同时持续重试任何未完成的松键。
                    self.sink.set_look_velocity(0.0, 0.0)
                    self._release_outputs_locked()
                    st_code, st_label = self._compute_connection_status(
                        device, reading_connected=False, data_ok=False, warming=True,
                    )
                    self.hub.publish(
                        enabled=self.enabled,
                        device=device.as_dict(),
                        devices=[d.as_dict() for d in self.devices],
                        profile=self._profile(device.kind).as_dict(),
                        reading=reading.as_dict(),
                        config=self.engine.config.as_dict(),
                        bindings=self.store.bindings,
                        build_overrides=self.store.build_overrides,
                        build_mode=self._build_mode,
                        build_tool_group=self._build_tool_group,
                        touchpad_swipes=self.store.touchpad_swipes,
                        touchpad=self.touchpad.status_dict(),
                        mouse_mode=self._mouse_mode,
                        active_actions=[],
                        active_modifiers=[],
                        capture_active=capturing,
                        frame_send_ok=True, send_ok=self.sink.last_send_ok,
                        connection_status=st_code,
                        connection_status_label=st_label,
                        recovery_exhausted=self._backend_recovery_exhausted(),
                        **gstat,
                        **diag,
                    )
                    return
            else:
                self._warming_since = None
            if stale:
                if self._stale_since is None:
                    self._stale_since = now
            else:
                self._stale_since = None
            driver_stalled = (not reading.connected and device.transport in ("xinput", "winmm")
                              and device.index in getattr(backend, "stalled_slots", ()))
            if driver_stalled != self._driver_stalled:
                self._driver_stalled = driver_stalled
                self.hub.driver_delay_since = now if driver_stalled else None
                self.hub.publish(driver_stalled=driver_stalled)
            expired = driver_stalled or self._gap_seconds + 1e-9 >= DISCONNECT_GRACE_FRAMES / 120
            if reading.connected or expired:
                if not reading.connected:
                    self._device_manually_selected = False
                takeover = self._maybe_switch_xinput_slot(now, device, reading)
                if takeover:
                    device, reading = self._device(), takeover
            if not reading.connected:
                gap_seq = None
                if (device.transport == "xinput" and not stale and not driver_stalled
                        and hasattr(backend, "last_disconnect_seq")):
                    gap_seq = backend.last_disconnect_seq(device.index)
                is_distinct_failure = (gap_seq is None) or (gap_seq != self._last_gap_seq)
                if is_distinct_failure:
                    self._disconnect_frames += 1
                    self._last_gap_seq = gap_seq
                    self.diag_ring.read_gaps += 1
                self._trace_input("read-gap")
                if self._disconnect_frames == 1 and is_distinct_failure:
                    self.engine.interrupt_trigger_samples()
                lost_focus = not self.engine.config.target_any_window and not self.sink._is_target_foreground(now)
                removed = bool(device.native_hid and not reading.data_ok)
                # 过期快照 (stale > 35ms) 严禁再刷新视角看门狗或继续保持旧偏转；
                # 单次底层无线读取失败在严格 20ms 硬窗口内只做一次连续性保护，避免 120Hz 主循环
                # 重复消费同一失败快照造成镜头骤停；第 2 次独立失败或超时/失焦/移除立即停止。
                if (self._disconnect_frames == 1 and not stale and not (removed or expired or lost_focus or capturing)
                        and self._was_game_sent and not self._inactive and not self._menu_consuming
                        and not self._mouse_mode and self.touchpad.mode != "mouse"
                        and not self.engine.config.target_any_window and isinstance(self.sink, InputSink)):
                    if is_distinct_failure:
                        self.sink.limit_look_gap()
                    if self._recovery_state == "normal":
                        self._recovery_state = "transient_error"
                        self.diag_ring.set_recovery_state("transient_error", f"slot={device.index}", slot=device.index)
                else:
                    self.sink.set_look_velocity(0.0, 0.0)
                if stale:
                    if not self._inactive:
                        self.sink.release_reason = "输入快照过期"
                        reference = self._receiver_look
                        self._invalidate_held_keys_locked()
                        self._receiver_look = reference
                        self._inactive = True
                    # 过期期间逐帧重试所有未完成的鼠标/键盘释放，绝不留 117ms 重试空窗。
                    self._release_outputs_locked()
                elif self._inactive:
                    self._release_outputs_locked()
                if removed or expired:
                    reason_tag = "driver_stalled" if driver_stalled else ("hid_removed" if removed else "read_timeout_expired")
                    if not self._loss_counted:
                        device.session_key = ""
                        self._policy_ready = False
                        if device.transport == "xinput" and isinstance(self.manager, GamepadManager):
                            self.manager.note_slot_gap(device, expired=True)
                        self._disconnects += 1
                        self._loss_counted = True
                        self._recovery_state = "fault_confirmed"
                        self.diag_ring.last_disconnect_reason = reason_tag
                        self.diag_ring.set_recovery_state("fault_confirmed", reason_tag, slot=device.index)
                        self._schedule_fault_dump(reason_tag)
                    if driver_stalled:
                        # 自动恢复状态机：隔离失效读取会话 -> 受控退避重建 -> 重新发现
                        recover_fn = getattr(self.manager, "recover_stalled_slots", None)
                        if callable(recover_fn):
                            rebuilt = recover_fn(reason="driver_stalled")
                            if rebuilt:
                                self._recovery_state = "rediscovering"
                                gen_fn = getattr(getattr(self.manager, "xinput", None), "generation", None)
                                gen = gen_fn(device.index) if callable(gen_fn) else 0
                                self.diag_ring.set_recovery_state("isolating", f"rebuilt={rebuilt}", generation=gen, slot=device.index)
                                self.diag_ring.set_recovery_state("rediscovering", f"slot={device.index}", generation=gen, slot=device.index)
                                self._rescan_at = 0.0
                else:
                    self._read_gaps += 1
                if removed or expired or lost_focus or capturing:
                    self.sink.release_reason = ("游戏失焦" if lost_focus else "录键" if capturing
                                                else "HID 失效" if removed else "连续读入失败")
                    self._device_manually_selected = False
                    self._receiver_look = None
                    if not self._inactive:
                        self._invalidate_held_keys_locked()
                        self._inactive = True
                    self._release_outputs_locked()
                # 宽限期内的其余帧：保持输出原样（不发送新的 Down，也不提前 Up）。
                st_code, st_label = self._compute_connection_status(
                    device, reading_connected=False, data_ok=False, stale=stale,
                )
                self.hub.publish(
                    enabled=self.enabled,
                    device=device.as_dict(),
                    devices=[d.as_dict() for d in self.devices],
                    profile=self._profile(device.kind).as_dict(),
                    reading=reading.as_dict(),
                    config=self.engine.config.as_dict(),
                    bindings=self.store.bindings,
                    build_overrides=self.store.build_overrides,
                    build_mode=self._build_mode,
                    build_tool_group=self._build_tool_group,
                    touchpad_swipes=self.store.touchpad_swipes,
                    touchpad=self.touchpad.status_dict(),
                    mouse_mode=self._mouse_mode,
                    active_actions=[],
                    active_modifiers=[],
                    capture_active=capturing,
                    frame_send_ok=True, send_ok=self.sink.last_send_ok,
                    connection_status=st_code,
                    connection_status_label=st_label,
                    recovery_exhausted=self._backend_recovery_exhausted(),
                    **gstat,
                    **diag,
                )
                return

            self._disconnect_frames = 0
            self._last_gap_seq = None
            self._loss_counted = False
            if self._recovery_state != "normal":
                prev_rec = self._recovery_state
                gen_fn = getattr(getattr(self.manager, "xinput", None), "generation", None)
                gen = gen_fn(device.index) if callable(gen_fn) else 0
                if prev_rec in ("fault_confirmed", "isolating", "rediscovering"):
                    self.diag_ring.set_recovery_state("verifying", f"slot={device.index}", generation=gen, slot=device.index)
                    self.diag_ring.auto_recoveries += 1
                    self.diag_ring.last_recovery_result = "recovered"
                    self._schedule_fault_dump("auto_recovered")
                self._recovery_state = "normal"
                self.diag_ring.set_recovery_state("normal", f"slot={device.index}", generation=gen, slot=device.index)
            self.sink.release_reason = "动作结束或按键松开"
            diag.update(
                data_ok=bool(getattr(reading, "data_ok", True)),
                frames=int(getattr(reading, "frames", 0) or 0),
                last_report_id=str(getattr(reading, "last_report_id", "") or ""),
                activity=int(getattr(reading, "activity", 0) or 0),
                report_mode=str(getattr(reading, "report_mode", "") or "")
                or str(getattr(device, "report_mode", "") or ""),
            )
            if not diag["data_ok"]:
                self.sink.release_reason = "输入过期"
                # HID 数据过期不是"没有任何键按下"：取消本次序列、释放已输出的
                # 键鼠、清待发点击与组合键状态；旧按住键记录为 stale，恢复后
                # 必须先松开再按下才重新触发。
                if not self._inactive:
                    self._invalidate_held_keys_locked()
                    self._inactive = True
                self._release_outputs_locked()
                self.hub.publish(
                    enabled=self.enabled,
                    device=device.as_dict(),
                    devices=[d.as_dict() for d in self.devices],
                    profile=self._profile(device.kind).as_dict(),
                    reading=reading.as_dict(),
                    config=self.engine.config.as_dict(),
                    bindings=self.store.bindings,
                    build_overrides=self.store.build_overrides,
                    build_mode=self._build_mode,
                    build_tool_group=self._build_tool_group,
                    touchpad_swipes=self.store.touchpad_swipes,
                    touchpad=self.touchpad.status_dict(),
                    mouse_mode=self._mouse_mode,
                    active_actions=[],
                    active_modifiers=[],
                    capture_active=capturing,
                    frame_send_ok=True, send_ok=self.sink.last_send_ok,
                    **gstat,
                    **diag,
                )
                return
            self._inactive = False
            self._last_pressed = self._effective_physical_buttons(reading)
            original_reading = reading
            reading = self._filtered_reading(reading)
            raw_rumble = getattr(self.feedback, "active_rumble_level", 0.0) if self.feedback is not None else 0.0
            rumble_level = float(raw_rumble) if isinstance(raw_rumble, (int, float)) else 0.0
            receiver_camera = (
                use_receiver_camera(device, self._windows_version)
                and not (capturing or self._mouse_mode or self._menu_consuming or self.touchpad.mode == "mouse")
            )
            diag["kp20_receiver_camera"] = receiver_camera
            if receiver_camera:
                session = (device.session_key, device.session_generation, device.index, device.physical_device_id)
                resume_look = None
                if (resume and resume.session == session and device.session_key
                        and 0 < now - resume.at <= LOOK_PACER_WATCHDOG_SECONDS and gstat.get("foreground")
                        and not self.engine.config.target_any_window and not reading.stale_motion):
                    resume_look = resume.velocity
                cmd = self.engine.step(reading, dt, rumble_level=rumble_level,
                                       receiver_camera=True, resume_look=resume_look)
            else:
                cmd = self.engine.step(reading, dt, rumble_level=rumble_level)
            # The trigger hysteresis may otherwise outlive the last menu frame.
            blocked_triggers = self._stale_pressed.intersection((Button.L2, Button.R2))
            if blocked_triggers:
                cmd = replace(cmd, pressed=cmd.pressed - blocked_triggers,
                              just_pressed=cmd.just_pressed - blocked_triggers)
            if self.engine._l2_down:
                self._last_pressed |= {Button.L2}
            if self.engine._r2_down:
                self._last_pressed |= {Button.R2}

            # 录制按键模式下只向界面回传实时按键，不向游戏发送控制事件
            if capturing:
                if self.feedback is not None:
                    self.feedback.invalidate()
                if self.sink.active:
                    self.sink.release_all()
                trigger_btns: set[Button] = set()
                if Button.L2 in cmd.pressed:
                    trigger_btns.add(Button.L2)
                if Button.R2 in cmd.pressed:
                    trigger_btns.add(Button.R2)
                capture_reading = (
                    replace(reading, pressed=frozenset(reading.pressed | trigger_btns))
                    if trigger_btns
                    else reading
                )
                self.hub.publish(
                    enabled=self.enabled,
                    device=device.as_dict(),
                    devices=[d.as_dict() for d in self.devices],
                    profile=self._profile(device.kind).as_dict(),
                    reading=capture_reading.as_dict(),
                    config=self.engine.config.as_dict(),
                    bindings=self.store.bindings,
                    build_overrides=self.store.build_overrides,
                    build_mode=self._build_mode,
                    build_tool_group=self._build_tool_group,
                    touchpad_swipes=self.store.touchpad_swipes,
                    touchpad=self.touchpad.status_dict(),
                    mouse_mode=self._mouse_mode,
                    active_actions=[],
                    active_modifiers=[],
                    capture_active=True,
                    frame_send_ok=True, send_ok=self.sink.last_send_ok,
                    **gstat,
                    **diag,
                )
                return

            if self._pending_mouse_mode_exit:
                self._pending_mouse_mode_exit = False
                self._exit_mouse_mode_locked(
                    release_alt=True,
                    suppress_seconds=PHYSICAL_KBM_ALT_SUPPRESS_SECONDS,
                    now=now,
                )

            mouse_active_before = self._mouse_mode or (self.touchpad.mode == "mouse")
            # 游戏退出或重启后，旧会话的建造模式不可能仍然存在。
            game_running_now = bool(gstat.get("game_running"))
            game_pid_now = int(gstat.get("game_pid") or 0)
            if self._build_mode and (
                (self._was_game_running and not game_running_now)
                or (self._last_game_pid and game_pid_now and game_pid_now != self._last_game_pid)
            ):
                self._build_mode = False
                self._build_mouse_click = None
                self.hub.publish(build_mode=False)
            self._was_game_running = game_running_now
            if game_pid_now:
                self._last_game_pid = game_pid_now

            # 实体鼠标在建造 UI 内点击后，仅当游戏关闭 UI（光标由可见转为隐藏）时退出建造模式。
            if self._build_mode and self._build_mouse_click is not None:
                clicked_at, _cx, _cy, click_bounds, was_vis = self._build_mouse_click
                if now - clicked_at > BUILD_CLICK_VERIFY_WINDOW or foreground_game_client() != click_bounds:
                    self._build_mouse_click = None
                elif (was_vis and isinstance(self.sink, InputSink)
                      and USER32 is not None and not self.sink.cursor_visible()):
                    self._build_exit_requested = True
                    self._build_mouse_click = None

            # 建造模式用「普通绑定 + 建造覆盖层」；先解析动作，再按实际绑定处理 show_mouse
            # （不再写死 Button.R3，用户在工作台改绑鼠标模式也能立即生效）。
            if self._build_exit_requested:
                self._build_exit_requested = False
                self._build_mode = False
                self._build_mouse_click = None
                self.hub.publish(build_mode=False)

            if self._build_north_consumed and Button.NORTH not in cmd.pressed:
                self._build_north_consumed = False
            if self._build_k_inflight is not None:
                if (self._build_mode
                        or now - self._build_k_inflight > BUILD_K_INFLIGHT_MAX
                        or not self._k_pulse_in_flight()):
                    self._build_k_inflight = None
                    if not self._build_mode:
                        self._build_staged_buttons.clear()
                        self._build_staged_prev = frozenset()

            bindings = self.store.effective_bindings(self._build_mode, self._build_tool_group)
            # Keep B release timing even when building disables scene clicks.
            block_scene = (self._build_mode and not bindings.get("context_exit")
                           and bindings.get("close_ui") == "east"
                           and self.store.bindings.get("context_exit") == "east")
            if block_scene:
                bindings = dict(bindings, context_exit="east")

            resolver_pressed = cmd.pressed
            if self._build_north_consumed and Button.NORTH in resolver_pressed:
                # Y 已经作为星球建设(K)触发且尚未松开，禁止同一按住再叠加触发 LB+Y 聊天。
                resolver_pressed = resolver_pressed - {Button.NORTH}

            entering_build_pending = (
                Button.NORTH in cmd.just_pressed
                and Button.L1 not in cmd.pressed
                and not self._build_mode
                and not self._menu_consuming
                and bindings.get("planet_build") == "north"
                and (Button.L1, Button.NORTH) in parse_chords(bindings.get("chat", ""))
            )
            build_transition = (
                (self._pending_build_key is not None or self._build_k_inflight is not None
                 or entering_build_pending)
                and not self._build_mode
                and not self._menu_consuming
            )
            if build_transition:
                conflict = self._build_conflict_buttons()
                staged_now = resolver_pressed & conflict
                if staged_now:
                    resolver_pressed = resolver_pressed - conflict
                    fresh_staged = staged_now - self._build_staged_prev
                    if fresh_staged and len(self._build_staged_buttons) < 4:
                        self._build_staged_buttons.append((now, fresh_staged))
                self._build_staged_prev = staged_now
            else:
                self._build_staged_prev = frozenset()
                if self._build_staged_buttons:
                    self._build_staged_buttons[:] = [
                        (ts, btns) for ts, btns in self._build_staged_buttons
                        if now - ts <= BUILD_STAGE_MAX_AGE
                    ]
                    if self._build_mode and not self._menu_consuming:
                        # K 已送达并进入建造模式：仍按住的键直接由 resolver_pressed 作为新边沿
                        # 解析；已松开的极短点按补放一帧，避免第一下工具选择丢失。
                        replay: set[Button] = set()
                        for _ts, btns in self._build_staged_buttons:
                            replay.update(btns - resolver_pressed)
                        self._build_staged_buttons.clear()
                        if replay:
                            resolver_pressed = resolver_pressed | replay
                    elif not self._build_mode:
                        self._build_staged_buttons.clear()

            act_frame = self.resolver.step(
                resolver_pressed,
                bindings,
                now=now,
            )

            tapped = set(act_frame.tapped_actions)
            held = set(act_frame.held_actions)

            show_mouse_toggled = "show_mouse" in tapped
            tapped.discard("show_mouse")
            held.discard("show_mouse")
            if show_mouse_toggled and not self._menu_consuming:
                # 统一鼠标模式出口：只要全局鼠标模式或 DualSense 触控板鼠标模式任一开启，
                # 再次触发鼠标模式一律彻底退出两者并立即释放 LALT，杜绝双源互锁「鼠标收不回」。
                if mouse_active_before:
                    self._exit_mouse_mode_locked(release_all=True, now=now)
                else:
                    self._mouse_mode = True
                    self.hub.publish(mouse_mode=True)

            tp_event = self.touchpad.step(
                reading,
                sensitivity=self.engine.config.touchpad_sensitivity,
                now=now,
            )
            if tp_event.mode_changed:
                if tp_event.mode == "gesture" or (mouse_active_before and not show_mouse_toggled):
                    # 玩家点击触控板退出鼠标模式（或在全局鼠标模式已开启时点击触控板想收回鼠标）：
                    # 同步退出两个鼠标模式源并立即松开 LALT。
                    self._exit_mouse_mode_locked(release_all=True, now=now)
                    tp_event = replace(tp_event, mode="gesture")

            if block_scene:
                held.discard("context_exit")
            tapped, menu_click = self._route_menu_input(cmd, tapped, held, now)
            # A slightly late LB still belongs to LB+Y (chat). A released
            # Y is unambiguous; never queue K across a focus or menu change.
            if (self._menu_consuming or self._build_mode or "chat" in tapped
                    or bindings.get("planet_build") != "north"
                    or (Button.L1, Button.NORTH) not in parse_chords(bindings.get("chat", ""))):
                self._pending_build_key = None
                if self._menu_consuming or "chat" in tapped:
                    self._build_k_inflight = None
                    self._build_staged_buttons.clear()
                    self._build_staged_prev = frozenset()
            else:
                if "planet_build" in tapped:
                    self._pending_build_key = now
                    tapped.discard("planet_build")
                if self._pending_build_key is not None and (
                        Button.NORTH not in cmd.pressed or now-self._pending_build_key >= Y_CHAT_GRACE):
                    if now-self._pending_build_key < .25:
                        tapped.add("planet_build")
                        self._build_k_inflight = now
                        if Button.NORTH in cmd.pressed:
                            self._build_north_consumed = True
                    else:
                        self._build_staged_buttons.clear()
                        self._build_staged_prev = frozenset()
                    self._pending_build_key = None
            # 在菜单过滤后再提取手动建造切换/切组，且把状态翻转推迟到 sink.apply_actions
            # 确认前台送达之后，避免对话菜单内按 Y 或游戏在后台时误切建造模式。
            build_toggling = "build_toggle" in held or "build_toggle" in tapped
            was_left_diagonal = self._left_diagonal
            if Button.DPAD_LEFT not in cmd.pressed:
                self._left_diagonal = False
            elif cmd.pressed.intersection((Button.DPAD_UP, Button.DPAD_DOWN)):
                self._left_diagonal = True
                was_left_diagonal = True
            if was_left_diagonal:
                if bindings.get("build_toggle") == "dpad_left":
                    build_toggling = False
                if bindings.get("precision_plant") == "dpad_left":
                    tapped.discard("precision_plant")
            if (not self._build_mode and "meal" in held
                    and bindings.get("meal") == "dpad_down"
                    and bindings.get("camera") == "dpad_right"):
                tapped.discard("camera")
            build_cycling = "build_tool_cycle" in held or "build_tool_cycle" in tapped
            held.discard("build_toggle")
            tapped.discard("build_toggle")
            held.discard("build_tool_cycle")
            tapped.discard("build_tool_cycle")

            # 自定义场景按钮移到其他键时沿用原来的长按单次点击。
            if "context_exit" in held:
                held.discard("context_exit")
                if not self._context_exit_latched:
                    self._context_exit_latched = True
                    tapped.add("context_exit")
            else:
                self._context_exit_latched = False

            # 鼠标模式下启用干净的 UI 鼠标操作层：
            # - A/× 只做纯鼠标左键确认（屏蔽 F/Space 且不被 ClickSuppressor 拦截）；
            # - 短按 B/○ 发一次 Esc，屏蔽长按场景按钮防止把瞄好的光标甩飞；
            # - 屏蔽左摇杆 WASD 防止点菜单时角色乱走。
            menu = self._menu_consuming
            mouse_ui_active = (not menu) and (
                self._mouse_mode or self._auto_show_mouse_hold(device, tp_event.mode)
            )
            if mouse_ui_active:
                if "confirm_click" in tapped or held.intersection(("interact", "vault")):
                    self._block_ui_hold("confirm_click", "interact", "vault")
                held.discard("interact")
                held.discard("vault")
                tapped.discard("interact")
                tapped.discard("vault")
                tapped.discard("context_exit")

            # 严格防误触（默认 allow_cursor_visible_a_click=False）：
            # 不允许仅凭 Windows GetCursorInfo() 光标可见就无条件绕过 ClickSuppressor，
            # 否则在无边框/叠加层/自绘光标等场景下正常探索或砍树按 A 会额外发出鼠标左键点击 HUD。
            # 仅当用户显式开启兼容开关、且角色静止未推摇杆、不在建造模式、未按住 RT 时才放行。
            moving_stick = max(abs(cmd.move_x), abs(cmd.move_y)) > MOVE_THRESHOLD
            looking_stick = (abs(cmd.look_x) > 0.05) or (abs(cmd.look_y) > 0.05)
            cursor_vis = (
                isinstance(self.sink, InputSink)
                and USER32 is not None
                and self.sink.cursor_visible()
            )
            ui_cursor_visible = (
                bool(self.engine.config.allow_cursor_visible_a_click)
                and not menu
                and not mouse_ui_active
                and not self._build_mode
                and not moving_stick
                and not looking_stick
                and cursor_vis
                and ("use_tool" not in held)
            )
            tapped_before_filter = set(tapped)
            bypass_suppressor = bool(menu or mouse_ui_active or ui_cursor_visible)
            tapped = self.click_suppressor.submit(
                tapped, held, self.engine.config.suppress_click_while_tool, now,
                bypass=bypass_suppressor,
            )
            # 仅 DualSense 特殊优化：切到触控板鼠标模式时自动按住 Alt 显现游戏光标。
            frame_input = plan_frame_input(
                cmd, tp_event, held, tapped, self.store.touchpad_swipes,
                menu_consuming=menu,
                menu_click=menu_click,
                hold_alt=not menu and (
                    self._mouse_mode or self._auto_show_mouse_hold(device, tp_event.mode)
                ),
                allow_any_window=self.engine.config.target_any_window,
            )
            if mouse_ui_active:
                frame_input["move_x"] = 0.0
                frame_input["move_y"] = 0.0
            if "meal" in held:
                # Preserve R3 mode, but never submit the meal as Alt+Z.
                frame_input["hold_alt_override"] = False
            has_enter_tap = any(
                (spec := ACTIONS_BY_ID.get(act_id)) is not None
                and VK["ENTER"] in resolve_output_vks(spec.output)
                for act_id in frame_input["tapped_actions"]
            )
            if has_enter_tap:
                # 触发聊天 Enter（如 L1+△ 或触控板滑动绑定聊天）：立刻退出鼠标模式，
                # 让 InputSink 先松开 LALT 并等待安全帧间隔后再发干净 Enter，之后也不再
                # 自动按回 LALT，确保玩家顺畅打字且打完字直接恢复右摇杆转视角。
                self._exit_mouse_mode_locked(release_all=False, release_alt=False, now=now)
                frame_input["hold_alt_override"] = False
            if self._mouse_mode or self._auto_show_mouse_hold(device, self.touchpad.mode):
                # 鼠标模式下使用独立的指针速度倍率，与 3D 视角灵敏度解耦。
                ms = float(self.engine.config.mouse_mode_sensitivity)
                frame_input["look_x"] = frame_input["look_x"] * ms
                frame_input["look_y"] = frame_input["look_y"] * ms

            if menu_click and isinstance(self.sink, InputSink):
                frame_input["menu_click"] = True
            trace_enabled = self.input_tracer.enabled
            trace_outputs: list[str] = []
            prev_send_cb = getattr(self.sink, "on_send_event", None)
            if trace_enabled and isinstance(self.sink, InputSink):
                self.sink.on_send_event = lambda desc, ok, _err: trace_outputs.append(desc if ok else f"{desc}[FAIL]")
            try:
                sent = self.sink.apply_actions(
                    **frame_input,
                    context_button_right_h=self.engine.config.context_button_right_h,
                    context_button_top_h=self.engine.config.context_button_top_h,
                    dt=dt,
                    now=now,
                )
            finally:
                if trace_enabled and isinstance(self.sink, InputSink):
                    self.sink.on_send_event = prev_send_cb

            self._tool_active = bool(sent and "use_tool" in held)
            self._live_deferred_holds = (
                {act for act in DEFERRED_ACTIONS if act in held and act not in self._deferred.queues}
                if sent else set()
            )
            if (receiver_camera and sent and not (menu or self._mouse_mode or mouse_ui_active
                    or frame_input["allow_any_window"] or reading.stale_motion)
                    and gstat.get("foreground") and (cmd.look_x or cmd.look_y)):
                self._receiver_look = _ReceiverLook(session, now, (cmd.look_x, cmd.look_y))
            diag["output_allowed"] = bool(sent)
            if not sent:
                self._pending_build_key = None
                self._build_k_inflight = None
                self._build_staged_buttons.clear()
                self._build_staged_prev = frozenset()
                self._build_mouse_click = None
                # 失焦/未投递时同步清空点击抑制器的挂起队列，杜绝切回游戏瞬间补发旧点击。
                self.click_suppressor.reset()
                self._dialog_intents.clear()
                self._dialog_probe = None
                self._deferred.clear()
                self.menu_selection.cancel_confirm()

            frame_clean = not bool(getattr(self.sink, "_frame_send_failed", False))
            frame_delivered = bool(sent and self.sink.last_send_ok and frame_clean)
            if isinstance(self.sink, InputSink):
                channels_ok, move_ok, effective_err = self.sink.delivery_status()
                effective_send_ok = channels_ok and frame_clean
            else:
                raw_move_ok = getattr(self.sink, "_move_last_ok", True)
                move_ok = raw_move_ok if isinstance(raw_move_ok, bool) else True
                effective_send_ok = bool(self.sink.last_send_ok and frame_clean and move_ok)
                raw_err = getattr(self.sink, "effective_last_error", getattr(self.sink, "last_error", 0))
                if not isinstance(raw_err, (int, float)):
                    raw_err = getattr(self.sink, "last_error", 0)
                effective_err = int(raw_err) if isinstance(raw_err, (int, float)) else 0

            # 只有实际按下时才报告点按，等待间隔、松键重试和过期丢弃均不触发反馈。
            reported_actions = set(held | frame_input["tapped_actions"])
            if isinstance(self.sink, InputSink):
                for action in frame_input["tapped_actions"]:
                    spec = ACTIONS_BY_ID.get(action)
                    if spec and spec.output in ("mouse_left", "mouse_right", "CONTEXT_BUTTON"):
                        reported_actions.discard(action)
                if frame_delivered:
                    reported_actions.update(self.sink.frame_clicks)
            elif menu_click and frame_delivered:
                reported_actions.add("confirm_click")

            if trace_enabled:
                if "confirm_click" in tapped_before_filter:
                    if "confirm_click" in tapped:
                        if menu:
                            confirm_status = "allowed_menu"
                        elif mouse_ui_active:
                            confirm_status = "allowed_mouse_mode"
                        elif ui_cursor_visible:
                            confirm_status = "allowed_cursor_visible_optin"
                        elif not self.engine.config.suppress_click_while_tool:
                            confirm_status = "bypassed_suppress_off"
                        else:
                            confirm_status = "allowed_independent"
                    elif "use_tool" in held:
                        confirm_status = "suppressed_by_tool"
                    elif "interact" in held:
                        confirm_status = "suppressed_by_interact"
                    else:
                        confirm_status = "delayed_window"
                elif "confirm_click" in tapped:
                    confirm_status = "released_from_delay_window"
                elif menu_click:
                    confirm_status = "allowed_menu_click"
                else:
                    confirm_status = "none"
                if isinstance(self.sink, InputSink):
                    if "confirm_click" in self.sink.frame_clicks:
                        confirm_status = "sent"
                    elif menu_click or "confirm_click" in frame_input["tapped_actions"]:
                        confirm_status = "failed" if not frame_clean else "not_sent"
                enter_queued = bool(
                    has_enter_tap
                    or (isinstance(self.sink, InputSink) and self.sink._enter_is_pending_or_active())
                )
                self._trace_input("frame", original_reading)
                self.input_tracer.record_frame(
                    controller=device.name,
                    protocol=device.transport,
                    raw_buttons=sorted(b.value for b in cmd.pressed),
                    lt=reading.left_trigger,
                    rt=reading.right_trigger,
                    effective_bindings=self.store.effective_bindings(self._build_mode, self._build_tool_group),
                    held_actions=sorted(held),
                    tapped_before=sorted(tapped_before_filter),
                    tapped_after=sorted(tapped),
                    mouse_mode=bool(mouse_ui_active or self._mouse_mode),
                    cursor_visible=bool(cursor_vis),
                    menu_consuming=bool(menu),
                    build_mode=bool(self._build_mode),
                    foreground=bool(sent),
                    confirm_status=confirm_status,
                    enter_queued=enter_queued,
                    outputs=trace_outputs,
                    send_ok=bool(sent and effective_send_ok),
                    last_error=self.sink.frame_send_error if isinstance(self.sink, InputSink) and not frame_clean else effective_err,
                    mutex_owner=self.mapping_mutex_owner,
                    other_instances=self._other_instances,
                )
            # 建造状态变更要求本帧「所有」键鼠发送都成功：last_send_ok 仅代表
            # 最后一次发送，K 失败后同帧鼠标成功会把它覆盖成 True，导致误入建造。
            delivered = frame_delivered
            build_taps = frame_input["tapped_actions"]
            # Real key pulses may start later or retry after SendInput failure.
            downs = getattr(self.sink, "frame_key_downs", None)
            if isinstance(downs, (set, frozenset)):
                build_taps = set(build_taps) - {"planet_build", "phone", "close_ui"}
                if VK["ESC"] in downs:
                    build_taps.add("close_ui")
                elif VK["K"] in downs:
                    build_taps.add("planet_build")
                if build_taps & {"close_ui", "planet_build"}:
                    delivered = bool(sent)
            self._sync_build_mode_locked(
                toggling=build_toggling,
                cycling=build_cycling,
                held=held,
                tapped=build_taps,
                delivered=delivered,
                menu=menu,
            )
            if self._build_mode:
                self._build_k_inflight = None
            if not frame_input["allow_any_window"]:
                if not sent and self._was_game_sent:
                    # 游戏窗口失去前台（切屏 / 窗口模式切换等）：sink 已松键，这里同步
                    # 复位鼠标模式，避免切回游戏 8ms 后又自动按住 LALT 导致鼠标收不回。
                    self._exit_mouse_mode_locked(release_all=False, release_alt=False, now=now)
                self._was_game_sent = bool(sent)

            if self.feedback is not None:
                reader = self.manager.feedback_reader(device)
                if reader is not None:
                    if frame_delivered:
                        actions = frozenset(reported_actions)
                    else:
                        actions = frozenset()
                    move_mag = min(1.0, math.hypot(frame_input["move_x"], frame_input["move_y"]))
                    moving = max(abs(frame_input["move_x"]), abs(frame_input["move_y"])) > MOVE_THRESHOLD
                    # Foreground keyboard movement, excluding menus and visible cursors.
                    # Never sample a synthetic right-click as a second sprint tap.
                    fb_menu = menu or mouse_ui_active or ui_cursor_visible
                    if (not moving and not fb_menu and sent and gstat.get("foreground")
                            and USER32 is not None and hasattr(USER32, "GetAsyncKeyState")):
                        w, a, s, d = (bool(USER32.GetAsyncKeyState(ord(k)) & 0x8000) for k in "WASD")
                        if w != s or a != d:
                            moving, move_mag = True, 1.
                            if USER32.GetAsyncKeyState(0x11) & 0x8000:
                                actions |= {"slow_walk"}
                            if USER32.GetAsyncKeyState(0x02) & 0x8000:
                                actions |= {"sprint"}
                    if reading.stale_motion:
                        moving, move_mag = False, 0.
                    physical_tool = None
                    if fb_menu and sent:
                        # UI filtering may hide a trigger for the remainder of
                        # its hold. Pass the actual binding, never synthesize RT.
                        physical = self._last_pressed
                        if device.kind == Kind.SWITCH and self.engine.config.nintendo_confirm_east:
                            swap = {Button.SOUTH: Button.EAST, Button.EAST: Button.SOUTH}
                            physical = {swap.get(key, key) for key in physical}
                        physical_tool = any(key in physical and (mod is None or mod in physical)
                                            for mod, key in parse_chords(bindings.get("use_tool", "")))
                    self.feedback.publish(
                        reader, gstat, actions, moving and frame_delivered,
                        self._build_mode, fb_menu,
                        move_mag=move_mag if frame_delivered else 0.0,
                        device=device, physical_tool=physical_tool,
                        tool_timing=self._deferred.tool_timing(now) if "use_tool" in actions else None,
                    )
                else:
                    self.feedback.set_connected_device(device, gstat)
                    self.feedback.invalidate()

            self.input_mode.note_controller_reading(reading, now=now)

            active_actions = sorted(reported_actions)
            # 120Hz 热路径减压：仅在按键/动作/模式发生变化或距上次发布 ≥16ms（~60Hz）时重构 UI 快照，
            # 降低 _op_lock 竞争与 Python GC 抖动，让右摇杆视角连续帧更丝滑。
            hub_sig = (
                device.device_id,
                cmd.pressed,
                tuple(active_actions),
                act_frame.active_modifiers,
                self._build_mode,
                self._build_tool_group,
                self._mouse_mode,
                bool(gstat.get("foreground")), bool(sent), frame_clean,
                effective_send_ok, effective_err,
            )
            if hub_sig != self._last_hub_sig or (now - self._last_hub_publish_at) >= 0.016:
                self._last_hub_sig = hub_sig
                self._last_hub_publish_at = now
                st_code, st_label = self._compute_connection_status(
                    device, reading_connected=True, data_ok=diag["data_ok"],
                )
                self.hub.publish(
                    enabled=self.enabled,
                    device=device.as_dict(),
                    devices=[d.as_dict() for d in self.devices],
                    profile=self._profile(device.kind).as_dict(),
                    reading=reading.as_dict(),
                    config=self.engine.config.as_dict(),
                    bindings=self.store.bindings,
                    build_overrides=self.store.build_overrides,
                    build_mode=self._build_mode,
                    build_tool_group=self._build_tool_group,
                    touchpad_swipes=self.store.touchpad_swipes,
                    touchpad=self.touchpad.status_dict(),
                    mouse_mode=self._mouse_mode,
                    active_actions=active_actions,
                    active_modifiers=sorted(m.value for m in act_frame.active_modifiers),
                    capture_active=False,
                    frame_send_ok=frame_clean,
                    send_ok=effective_send_ok,
                    last_error=effective_err,
                    look_send_ok=move_ok,
                    menu_consuming=menu,
                    dialog_active=menu and self.menu_selection.kind in ("dialog", "dialog_continue"),
                    connection_status=st_code,
                    connection_status_label=st_label,
                    recovery_exhausted=self._backend_recovery_exhausted(),
                    idle_receivers=list(getattr(self.manager, "idle_receivers", ()) or ()),
                    **gstat,
                    **diag,
                )

    def run(self, stop: threading.Event | None = None) -> None:
        """120Hz 主循环：只做热键、读手柄、算动作、发输入，不做慢速枚举。

        P0-1：timeBeginPeriod(1) 高精度计时器，消除 15.6ms 粒度量化；
        P0-2：绝对截止时间节拍，补偿每帧处理耗时，避免逐帧漂移；
        P1-1：单帧 dt 上限收紧到 2 帧，长卡顿后不再一次灌入 50ms 位移；
        P1-2：SetupAPI HID 枚举与 game_status() 全部移到 _background_monitor。
        """
        stop = stop or self.hub.stop_event
        self.hub.last_tick = time.monotonic()
        bg_stop = threading.Event()
        bg_thread: threading.Thread | None = None
        menu_thread: threading.Thread | None = None
        if not stop.is_set():
            try:
                self.feedback = FeedbackService()
                self.feedback.start()
            except Exception as exc:
                self.feedback_error = str(exc)
                self.feedback = None
            try:
                self.input_mode.start(enable_raw_input=True)
            except Exception:
                pass
            self._bg_monitor_active = True
            bg_thread = threading.Thread(
                target=self._background_monitor,
                args=(bg_stop,),
                name="petitpad-monitor",
                daemon=True,
            )
            bg_thread.start()
            menu_thread = threading.Thread(
                target=self._menu_monitor, args=(bg_stop,), name="petitpad-menu", daemon=True,
            )
            menu_thread.start()

        with _high_res_timer():
            self._daemon_running = True
            if not stop.is_set():
                start_stream = getattr(self.manager, "start_xinput_streaming", None)
                if callable(start_stream):
                    start_stream()
                self.sink.start_look_pacer()
            next_tick = time.monotonic()
            last = next_tick
            try:
                while not stop.is_set():
                    now = time.monotonic()
                    # P1-1：正常帧保留真实间隔（低帧率下速度仍正确），但长卡顿
                    # 最多只补 2 帧，超出部分丢弃；max(0.0) 防时钟回拨产生负 dt。
                    dt = min(self.interval * MAX_DT_FRAMES, max(0.0, now - last))
                    last = now
                    try:
                        self._hotkey()
                        # 后台线程缺席（异常退出 / 单测）时才在主循环兜底重扫。
                        if not self._bg_monitor_active:
                            self._rescan(now)
                        self.step(dt)
                        self.hub.last_tick = time.monotonic()
                        # 一帧成功即清零连续错误计数。
                        self._frame_error_streak = 0
                    except Exception:
                        # 单帧异常绝不能终止主循环——这是「跑几分钟后手柄失灵、
                        # 只能重启」的高发根因。松手避免卡键，连续异常达到阈值
                        # 时重置读取/解析状态并落盘日志（节流，避免刷屏）。
                        self._frame_error_streak += 1
                        try:
                            with self._op_lock:
                                self.sink.release_all()
                        except Exception:
                            pass
                        if self._frame_error_streak in (1, 30, 300) or (
                            self._frame_error_streak % 3000 == 0
                        ):
                            self._frame_error_logged += 1
                            _log_runtime_error(
                                f"主循环第 {self._frame_error_streak} 帧连续异常 "
                                f"(累计记录 {self._frame_error_logged} 次)，已隔离并松手"
                            )
                        if self._frame_error_streak >= 600:
                            # 连续约 5s 都失败：尝试让读取/解析状态机回到干净态，
                            # 配合后台重扫争取自愈；计数保留以便下次阈值仍能触发。
                            # 走统一重置，与断连分支保持同一份字段集合（含
                            # click_suppressor 与菜单状态，否则卡住的点击与菜单
                            # 消费态会跟着残留）。
                            try:
                                with self._op_lock:
                                    self._reset_pipeline_locked()
                            except Exception:
                                pass

                    # P0-2：按绝对截止时间补眠，处理耗时不再叠加到帧周期上。
                    next_tick += self.interval
                    sleep_for = next_tick - time.monotonic()
                    if sleep_for > 0.0015:
                        time.sleep(sleep_for - 0.0005)
                    after = time.monotonic()
                    # 落后超过两帧时重置截止时间，避免一次长卡顿后疯狂追帧。
                    if after - next_tick > self.interval * 2.0:
                        next_tick = after
            finally:
                self._daemon_running = False
                self.sink.stop_look_pacer()
                stop_stream = getattr(self.manager, "stop_xinput_streaming", None)
                if callable(stop_stream):
                    stop_stream()
                bg_stop.set()
                self._bg_monitor_active = False
                if bg_thread is not None and bg_thread.is_alive():
                    bg_thread.join(timeout=1.5)
                if menu_thread is not None:
                    menu_thread.join(timeout=1.0)
                with self._op_lock:
                    # 退出时对仍待释放的键鼠做有界重试，避免一次 SendInput 失败
                    # 就把按键留在系统按下状态。
                    self.sink.release_all_bounded(3)
                    self._reset_pipeline_locked()
                    self.haptic_runtime.reset()
                    if self.feedback is not None:
                        self.feedback.close()
                    try:
                        self.input_mode.stop()
                    except Exception:
                        pass
                self.manager.close()
                self.hub.publish(active_actions=[], active_modifiers=[])
