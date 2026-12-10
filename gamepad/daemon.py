"""手柄守护进程：热插拔识别多协议手柄、组合键解析、DualSense 触控板双模式与游戏输入送达。"""
from __future__ import annotations

import contextlib
import ctypes
import sys
import threading
import time

from .bindings import ACTION_CATALOG, BindingStore, ChordResolver
from .devices import GamepadManager, list_hid_pads
from .engine import ConfigStore, Engine, EngineConfig
from .haptic_config import HapticStore
from .haptic_runtime import HapticRuntime
from .hid_native import DUALSENSE_PIDS, SONY_VID
from .model import Button, Kind, Reading
from .menu_navigation import (
    AVAILABLE as MENU_NAV_AVAILABLE,
    CAPTURE_INTERVAL,
    MAX_FRAME_AGE,
    MENU_EXIT_GRACE,
    MenuCapture,
    MenuSelection,
)
from .profiles import profile_for
from .sink import USER32, InputSink, cursor_pos, foreground_game_client, game_status, is_admin
from .touchpad import TouchpadProcessor
from .ui import build_fingerprint

TOGGLE_HOTKEY = 0x77  # F8
# 每 0.65s 全量枚举 HID 会让蓝牙手柄句柄抖动、偶发「断连」。放宽到 1.2s，
# 热插拔仍由界面「重新扫描」按钮即时触发。
RESCAN_INTERVAL = 1.2
STATUS_INTERVAL = 0.35  # 前台窗口 / 权限诊断刷新间隔（P1-2 后由后台线程负责）
CAPTURE_TIMEOUT = 30.0
DISCONNECT_GRACE_FRAMES = 3  # 连续 3 帧读不到才松手，容忍蓝牙/USB 瞬时丢帧

# P1-1：单帧位移最多补 2 帧的时间。旧逻辑把 dt 裁到 50ms（约 6 帧），
# 一次长卡顿后满摇杆会一次性灌入 1500*0.05=75px，视角猛跳一下；
# 2 帧上限（默认约 16.7ms）既保留低帧率下的速度补偿，又把长卡顿的
# 单帧位移砍到约 25px。用 interval 的倍数而非绝对值，--fps 变化时仍成立。
MAX_DT_FRAMES = 2.0

# P2-2：A 键的「确认点击」延迟窗口（秒）。玩家先按 A、随后才按下 RT（使用工具）
# 时，点击已在 A 按下帧发出，抑制来不及。把点击推迟一小段时间再提交，窗口内
# 若 RT 进入 held 就追溯性取消。60ms 约 7 帧@120Hz，覆盖常见的先后按节奏，
# 又不会让菜单确认有可感知的迟滞。
CLICK_SUPPRESS_WINDOW = 0.06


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


def filter_taps_while_tool_held(
    held: set[str], tapped: set[str], suppress: bool
) -> set[str]:
    """手持工具时剔除会干扰跳跃的鼠标左键点击，返回过滤后的 tapped 集合。

    .. note::
        运行时链路已改用 :class:`ClickSuppressor`（按时间窗口追溯取消，能处理
        「A 先按下、RT 后按下」的顺序），本函数不再被主循环调用，仅保留给单测
        与旧配置兼容参考；请勿在新代码里依赖它。

    游戏里鼠标左键 = 使用工具。A/× 默认叠加了「确认点击」（点按鼠标左键），
    拿着鱼竿/锄头按 A 本意是跳跃/翻越/交互，这个多余点击却被游戏判定成
    「使用工具」，导致手持工具时无法跳跃。捕虫网/赶海钳本身允许持有跳跃，
    且工具使用走 RT(use_tool)，所以剔除 A 的点击对它们没有副作用。

    只剔除 confirm_click（其输出为鼠标左键点按），不动其它 tap；触控板点击
    是独立输入，不受影响。suppress=False 时原样返回（恢复旧行为）。
    """
    if not suppress or "use_tool" not in held:
        return tapped
    filtered = set(tapped)
    filtered.discard("confirm_click")
    return filtered


class ClickSuppressor:
    """带短延迟的确认点击抑制器（P2-2）。

    A 键的 confirm_click 在按下帧就进入 tapped；若玩家随后才按下 RT，同步
    过滤看不到 use_tool，点击已无法撤回。这里把该点击推迟 CLICK_SUPPRESS_WINDOW
    再提交：

    - 提交时 RT 已按住 → 整批追溯性取消；
    - 窗口走完 → 逐帧放行，每记仍是完整 down→up；
    - 关掉开关或 bypass=True（截屏菜单导航激活等场景）→ 完全透传：既不延迟
      也不取消，**已挂起的点击必须放行，不能被丢弃**（否则玩家那一次
      「确认」凭空消失）。

    连点不会被合并：窗口内再次点按会顺延整批窗口并累计一记待发点击，之后
    每帧放行一记，N 次点按仍产生 N 次点击。所有状态都在实例内，reset() 清空，
    便于失焦/断连/测试隔离。
    """

    # 挂起队列上限：正常连点远达不到，仅防御异常输入造成的无界增长。
    MAX_PENDING = 4

    def __init__(self) -> None:
        self._pending: list[float] = []

    def reset(self) -> None:
        self._pending.clear()

    @property
    def pending(self) -> bool:
        return bool(self._pending)

    def submit(
        self,
        tapped: set[str],
        held: set[str],
        suppress: bool,
        now: float,
        *,
        bypass: bool = False,
    ) -> set[str]:
        result = set(tapped)

        # 先处理挂起队列：只有「RT 在窗口内按下」才取消，其余情况一律放行。
        if self._pending:
            if "use_tool" in held:
                self.reset()
            elif (not suppress or bypass
                    or now - self._pending[-1] >= CLICK_SUPPRESS_WINDOW):
                result.add("confirm_click")
                self._pending.pop(0)

        if bypass or not suppress:
            return result

        if "use_tool" in held:
            # RT 已按住：同步丢弃本次点击（覆盖「先按 RT 再按 A」）。
            result.discard("confirm_click")
            return result

        if "confirm_click" in tapped:
            # RT 未按住：挂起，等一个短窗口看玩家是否会补按 RT。新点按刷新窗口
            # 末位时间戳（整批顺延），保证最后一次点按后仍有完整窗口等待 RT。
            result.discard("confirm_click")
            if len(self._pending) >= self.MAX_PENDING:
                self._pending.pop(0)
            self._pending.append(now)
        return result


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
            "touchpad_swipes": {},
            "touchpad": {"mode": "gesture", "last_event": "", "last_event_at": 0.0},
            "active_actions": [],
            "active_modifiers": [],
            "capture_active": False,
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
        }
        self.owner = None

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
            except Exception:  # 状态读取异常不能让 /api/state 变成零字节空响应
                snap.update({"wheel_up_sent": 0, "wheel_down_sent": 0, "last_wheel_at": 0.0})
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

    def update_bindings(self, bindings_patch: dict | None = None, touchpad_swipes_patch: dict | None = None) -> dict:
        owner = self.owner
        if owner is not None:
            return owner.update_bindings(bindings_patch, touchpad_swipes_patch)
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

    def rumble(self, strength: float = 0.45, duration: float = 0.22) -> bool:
        owner = self.owner
        if owner is not None:
            return owner.rumble(strength, duration)
        return False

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

    def request_shutdown(self) -> None:
        self.stop_event.set()


class Daemon:
    def __init__(
        self,
        hub: Hub | None = None,
        fps: int = 120,
        index: int = 0,
        store: BindingStore | None = None,
        haptic_store: HapticStore | None = None,
        config_store: ConfigStore | None = None,
    ) -> None:
        self.hub = hub or Hub()
        self.hub.owner = self
        self.manager = GamepadManager()
        self.backend = self.manager.xinput
        self.config_store = config_store or ConfigStore()
        self.engine = Engine(self.config_store.load(EngineConfig()))
        self.store = store or BindingStore()
        self.haptic_store = haptic_store or HapticStore()
        self.haptic_runtime = HapticRuntime()
        # 真实游戏事件注入点；没有检测器时保持为空，触觉层绝不凭 A 键猜钓鱼事件。
        self.haptic_game_events: dict = {}
        self.resolver = ChordResolver()
        self.click_suppressor = ClickSuppressor()
        self.menu_capture = MenuCapture()
        self.menu_selection = MenuSelection()
        self._menu_consuming = False
        self._menu_armed = False
        self._last_menu_at = 0.0
        self.touchpad = TouchpadProcessor()
        self.sink = InputSink()
        self.devices = []
        self.index = index
        self._selected_device_id = ""
        self._op_lock = threading.RLock()
        self.fps = max(30, fps)
        self.enabled = True
        self.interval = 1.0 / self.fps
        self._rescan_at = 0.0
        self._disconnect_frames = 0
        self._status_at = 0.0
        self._capture_until = 0.0
        self._last_toggle = 0.0
        self._auto_switch_at = 0.0
        # 逐帧异常隔离：单帧异常不再杀死整个主循环（否则表现为「用几分钟突然
        # 不能操控，只能重启」）。连续异常时松手防卡键、节流写日志、超过阈值
        # 尝试重置读取管线，给偶发 ctypes/HID 错误自愈机会。
        self._frame_error_streak = 0
        self._frame_error_logged = 0
        self._profile_cache: dict = {}
        self._cached_game_status: dict = game_status()
        # P1-2：后台低频监控线程是否接管了慢速枚举 / 窗口状态刷新。
        self._bg_monitor_active = False
        self.hub.publish(
            config=self.engine.config.as_dict(),
            actions=[a.as_dict() for a in ACTION_CATALOG],
            bindings=self.store.bindings,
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
        self.resolver.reset()
        self.click_suppressor.reset()
        self.touchpad.reset()
        self.menu_selection.reset()
        self._menu_consuming = False
        self._menu_armed = False
        self._last_menu_at = 0.0

    def _clear_input_state_locked(self) -> None:
        """在锁内统一释放输出并重置引擎、组合键和触控板状态。"""
        self.sink.release_all()
        self._reset_pipeline_locked()
        self.haptic_runtime.reset()
        self.manager.clear_feedback(self._device())

    def set_enabled(self, enabled: bool) -> None:
        with self._op_lock:
            self.enabled = bool(enabled)
            if not self.enabled:
                self._clear_input_state_locked()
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

    def update_bindings(self, bindings_patch: dict | None = None, touchpad_swipes_patch: dict | None = None) -> dict:
        with self._op_lock:
            data = self.store.update(bindings_patch, touchpad_swipes_patch)
            self.resolver.reset()
            self.hub.publish(
                bindings=data["bindings"],
                touchpad_swipes=data["touchpad_swipes"],
            )
            return data

    def reset_bindings(self) -> dict:
        with self._op_lock:
            data = self.store.reset()
            self.resolver.reset()
            self.hub.publish(
                bindings=data["bindings"],
                touchpad_swipes=data["touchpad_swipes"],
            )
            return data

    def set_touchpad_mode(self, mode: str) -> str:
        with self._op_lock:
            m = self.touchpad.set_mode(mode)
            self.hub.publish(touchpad=self.touchpad.status_dict())
            return m

    def set_capture(self, active: bool) -> bool:
        with self._op_lock:
            target = bool(active)
            if target:
                self._capture_until = time.monotonic() + CAPTURE_TIMEOUT
                self._clear_input_state_locked()
            else:
                self._capture_until = 0.0
                self.resolver.reset()
            self.hub.publish(
                capture_active=target,
                active_actions=[] if target else self.hub.snapshot().get("active_actions", []),
                active_modifiers=[] if target else self.hub.snapshot().get("active_modifiers", []),
            )
            return target

    def select_device(self, device_id: str) -> bool:
        with self._op_lock:
            for i, dev in enumerate(self.devices):
                if dev.device_id == device_id:
                    changed = (self._selected_device_id != dev.device_id) or (self.index != i)
                    self.index = i
                    self._selected_device_id = dev.device_id
                    self._clear_input_state_locked()
                    self.hub.publish(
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
        with self._op_lock:
            self._rescan_at = 0.0
            self._rescan(time.monotonic())
            device = self._device()
            payload = [d.as_dict() for d in self.devices]
            self.hub.publish(
                device=device.as_dict() if device is not None else None,
                devices=payload,
                profile=self._profile(device.kind).as_dict() if device is not None else None,
            )
            return payload

    def rumble(self, strength: float = 0.45, duration: float = 0.22) -> bool:
        with self._op_lock:
            return self.manager.rumble(self._device(), strength=strength, duration=duration)

    def set_haptic_game_events(self, events: dict) -> dict:
        with self._op_lock:
            self.haptic_game_events = dict(events) if isinstance(events, dict) else {}
            return dict(self.haptic_game_events)

    def test_haptics(self) -> bool:
        # 震动功能已按用户要求整体停用：测试按钮也不再向设备发送任何反馈。
        return False

    def test_wheel(self, direction: int = 1, count: int = 3) -> bool:
        """界面诊断用：直接向系统发滚轮事件，不要求游戏前台。"""
        return self.sink.wheel_test(direction, count)

    def _fire_haptics(
        self,
        frame,
        tapped: set[str],
        move_x: float,
        move_y: float,
        now: float,
        rt: float = 0.0,
        *,
        allow: bool,
    ) -> None:
        """把这一帧翻译成情境触觉事件并下发；关闭命令不受前台限制。"""
        # 即使输入没送达游戏也要推进运行时状态，否则松开 RT 后张力不会衰减、震动会残留。
        commands = self.haptic_runtime.frame(
            held=frame.held_actions,
            tapped=frozenset(tapped),
            move_x=move_x,
            move_y=move_y,
            now=now,
            config=self.haptic_store,
            rt=rt,
            game_events=self.haptic_game_events,
        )
        if not commands:
            return
        with self._op_lock:
            device = self._device()
            for fb in commands:
                if fb.clear:
                    # 清理命令必须始终执行，否则切到后台时持续扳机震动会残留。
                    self.manager.clear_feedback(device)
                    continue
                if not allow:
                    continue
                self.manager.feedback(
                    device,
                    fb.rumble,
                    trigger_strength=fb.trigger_strength,
                    trigger_frequency=fb.trigger_frequency,
                    trigger=fb.trigger,
                    trigger_ramp=fb.trigger_ramp,
                    high=fb.high,
                    low=fb.low,
                    duration=fb.duration,
                    auto_off=not fb.sustained,
                )

    def _hotkey(self) -> None:
        if USER32 is None:
            return
        pressed = bool(USER32.GetAsyncKeyState(TOGGLE_HOTKEY) & 0x0001)
        if pressed and time.monotonic() - self._last_toggle > 0.4:
            self._last_toggle = time.monotonic()
            self.set_enabled(not self.enabled)

    def _rescan(self, now: float, pads: list[dict] | None = None) -> bool:
        """同步重扫：界面「重新扫描」与后台线程缺席时的兜底。

        pads 由后台监控线程在锁外预枚举后传入，此时 scan() 跳过 SetupAPI
        全量枚举，锁内只做 discover、reader 管理与 WinMM 独立探测。
        """
        with self._op_lock:
            if now < self._rescan_at:
                return False
            self._rescan_at = now + RESCAN_INTERVAL
            devices = self.manager.scan(pads=pads) if pads is not None else self.manager.scan()
            return self._apply_scanned_devices_locked(devices)

    def _apply_scanned_devices_locked(self, devices: list) -> bool:
        """在 _op_lock 内应用一次扫描结果；不触碰 SetupAPI 枚举。"""
        prev_device = self._device()
        prev_id = prev_device.device_id if prev_device is not None else ""
        changed = [(d.device_id, d.kind) for d in devices] != [(d.device_id, d.kind) for d in self.devices]
        self.devices = devices

        if not self.devices:
            self.index = 0
            new_id = ""
        else:
            target_id = self._selected_device_id or prev_id
            matched_idx = None
            if target_id:
                for idx, dev in enumerate(self.devices):
                    if dev.device_id == target_id:
                        matched_idx = idx
                        break
            if matched_idx is not None:
                self.index = matched_idx
            elif self.index >= len(self.devices):
                self.index = 0
            active = self.devices[self.index]
            self._selected_device_id = active.device_id
            new_id = active.device_id

        if prev_id != new_id:
            self._clear_input_state_locked()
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
        next_rescan = 0.0
        next_status = 0.0
        try:
            while not stop.is_set():
                now = time.monotonic()
                if now >= next_rescan:
                    next_rescan = now + RESCAN_INTERVAL
                    try:
                        pads = list_hid_pads()  # 锁外：慢速 SetupAPI 枚举
                    except Exception:
                        pads = None  # 枚举失败时跳过本次，保持上次设备列表
                    if stop.is_set():
                        break
                    if pads is not None:
                        with self._op_lock:
                            self._rescan_at = time.monotonic() + RESCAN_INTERVAL
                            self._apply_scanned_devices_locked(self.manager.scan(pads=pads))
                if now >= next_status:
                    next_status = now + STATUS_INTERVAL
                    try:
                        gstat = game_status()
                    except Exception:
                        # 中性降级：窗口枚举失败不推断为驱动 / 权限问题，沿用上次结果。
                        gstat = None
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
        while not stop.is_set():
            now = time.monotonic()
            try:
                self.menu_capture.sample(
                    MENU_NAV_AVAILABLE
                    and self.engine.config.menu_navigation and self.enabled and now >= self._capture_until
                )
            except Exception:
                logged += 1
                if logged in (1, 30) or logged % 300 == 0:
                    _log_runtime_error(
                        f"菜单导航采样连续异常 {logged} 次，已跳过本轮并保持线程运行"
                    )
                # 只解除菜单消费态：菜单识别不上了就立刻把输入还给玩家。
                # 不做整管线 reset，避免误松玩家正按着的移动键。
                with self._op_lock:
                    self.menu_selection.reset()
                    self._menu_armed = False
                    self._menu_consuming = False
            stop.wait(max(0, CAPTURE_INTERVAL - (time.monotonic()-now)))

    def _device(self):
        if not self.devices:
            return None
        if self._selected_device_id:
            for dev in self.devices:
                if dev.device_id == self._selected_device_id:
                    return dev
        return self.devices[min(self.index, len(self.devices) - 1)]

    def _maybe_switch_xinput_slot(self, now: float, current, reading) -> bool:
        """当前 XInput 槽位从未有过状态变化、而另一个槽位在动时自动切过去。

        Steam Input / reWASD / DS4Windows 会创建虚拟 XInput 设备并占住 slot 0，
        真实手柄被挤到后面的槽位；此时界面照样显示「已连接」，但读数永远全零。
        """
        if current is None or current.native_hid or current.transport != "xinput":
            return False
        if int(getattr(reading, "activity", 0) or 0) > 0:
            return False
        if now - self._auto_switch_at < 1.5:
            return False
        backend = getattr(self.manager, "xinput", None)
        activity = getattr(backend, "activity", None)
        if not callable(activity):
            return False
        best_id, best_score = "", 0
        for dev in self.devices:
            if dev.native_hid or dev.transport != "xinput" or dev.device_id == current.device_id:
                continue
            score = int(activity(dev.index))
            if score > best_score:
                best_id, best_score = dev.device_id, score
        if not best_id or best_score <= 0:
            return False
        self._auto_switch_at = now
        if self.select_device(best_id):
            self.hub.publish(
                notice="当前手柄槽位一直没有输入，已自动切换到有数据的槽位。",
                notice_at=time.time(),
            )
            return True
        return False

    def _profile(self, kind: Kind):
        profile = self._profile_cache.get(kind)
        if profile is None:
            profile = profile_for(kind)
            self._profile_cache[kind] = profile
        return profile

    def step(self, dt: float) -> None:
        with self._op_lock:
            now = time.monotonic()
            gstat = self._refresh_game_status(now)
            diag = {
                "data_ok": False,
                "frames": 0,
                "last_report_id": "",
                "activity": 0,
                "report_mode": "",
            }
            capturing = now < self._capture_until
            device = self._device()
            if device is None or not self.enabled:
                if self.sink.active:
                    self.sink.release_all()
                self._reset_pipeline_locked()
                self.hub.publish(
                    enabled=self.enabled,
                    device=device.as_dict() if device is not None else None,
                    devices=[d.as_dict() for d in self.devices],
                    profile=self._profile(device.kind).as_dict() if device is not None else None,
                    reading=Reading().as_dict(),
                    config=self.engine.config.as_dict(),
                    bindings=self.store.bindings,
                    touchpad_swipes=self.store.touchpad_swipes,
                    touchpad=self.touchpad.status_dict(),
                    active_actions=[],
                    active_modifiers=[],
                    capture_active=capturing,
                    send_ok=self.sink.last_send_ok,
                    **gstat,
                    **diag,
                )
                return

            reading = self.manager.read(device)
            if not reading.connected:
                # 蓝牙/USB 偶尔只丢一帧，立刻松手会让玩家感觉「断连」和按键卡住。
                self._disconnect_frames += 1
                if self._disconnect_frames >= DISCONNECT_GRACE_FRAMES and self.sink.active:
                    self.sink.release_all()
                self._reset_pipeline_locked()
                self.hub.publish(
                    enabled=self.enabled,
                    device=device.as_dict(),
                    devices=[d.as_dict() for d in self.devices],
                    profile=self._profile(device.kind).as_dict(),
                    reading=reading.as_dict(),
                    config=self.engine.config.as_dict(),
                    bindings=self.store.bindings,
                    touchpad_swipes=self.store.touchpad_swipes,
                    touchpad=self.touchpad.status_dict(),
                    active_actions=[],
                    active_modifiers=[],
                    capture_active=capturing,
                    send_ok=self.sink.last_send_ok,
                    **gstat,
                    **diag,
                )
                return

            self._disconnect_frames = 0
            diag.update(
                data_ok=bool(getattr(reading, "data_ok", True)),
                frames=int(getattr(reading, "frames", 0) or 0),
                last_report_id=str(getattr(reading, "last_report_id", "") or ""),
                activity=int(getattr(reading, "activity", 0) or 0),
                report_mode=str(getattr(reading, "report_mode", "") or "")
                or str(getattr(device, "report_mode", "") or ""),
            )
            # Steam Input 等虚拟设备占住 slot 0 时，自动切到真正在动的槽位。
            if self._maybe_switch_xinput_slot(now, device, reading):
                return
            cmd = self.engine.step(reading, dt)

            # 录制按键模式下只向界面回传实时按键，不向游戏发送控制事件
            if capturing:
                if self.sink.active:
                    self.sink.release_all()
                self.hub.publish(
                    enabled=self.enabled,
                    device=device.as_dict(),
                    devices=[d.as_dict() for d in self.devices],
                    profile=self._profile(device.kind).as_dict(),
                    reading=reading.as_dict(),
                    config=self.engine.config.as_dict(),
                    bindings=self.store.bindings,
                    touchpad_swipes=self.store.touchpad_swipes,
                    touchpad=self.touchpad.status_dict(),
                    active_actions=[],
                    active_modifiers=[],
                    capture_active=True,
                    send_ok=self.sink.last_send_ok,
                    **gstat,
                    **diag,
                )
                return

            tp_event = self.touchpad.step(
                reading,
                sensitivity=self.engine.config.touchpad_sensitivity,
                now=now,
            )
            act_frame = self.resolver.step(cmd.pressed, self.store.bindings, now=now)

            tapped = set(act_frame.tapped_actions)
            held = set(act_frame.held_actions)
            menu_frame = self.menu_capture.latest
            menu_active = bool(
                self.engine.config.menu_navigation and menu_frame
                and (menu_frame.layout.rows or menu_frame.layout.kind == "dialog")
                and now-menu_frame.captured_at <= MAX_FRAME_AGE
            )
            menu_click = False
            if menu_active:
                if not self._menu_consuming:
                    self.sink.release_all()
                if not cmd.pressed:
                    self._menu_armed = True
                self._menu_consuming = True
                self._last_menu_at = now
                close_menu = self._menu_armed and "close_ui" in tapped
                point, click = self.menu_selection.step(
                    menu_frame, cmd.just_pressed if self._menu_armed else frozenset(),
                    self._menu_armed and "confirm_click" in tapped and not close_menu,
                    now, cursor_pos() if self.menu_selection.kind != menu_frame.layout.kind else (0, 0),
                    close=close_menu,
                )
                if point is not None and USER32 is not None and foreground_game_client() == menu_frame.bounds:
                    menu_click = bool(USER32.SetCursorPos(*point)) and click
                tapped = {"close_ui"} if close_menu else set()
                if close_menu:
                    # 玩家主动关闭界面：当帧立即退出消费态。等宽限期会让移动、
                    # 视角和按键在菜单关掉后继续被吞掉，表现为「退出后卡一下」。
                    self.menu_selection.reset()
                    self._menu_armed = False
                    self._menu_consuming = False
            elif (not self.engine.config.menu_navigation
                    or now-self._last_menu_at >= MENU_EXIT_GRACE):
                # 菜单帧消失：只保留极短的防闪烁宽限，宽限过后无条件恢复输入。
                # 原实现按 CONFIRM_TIMEOUT（0.65s）判定，且仍要求「没有按键按住」
                # 才解除，玩家推着摇杆关掉背包时会长时间无法移动。
                self.menu_selection.reset()
                self._menu_armed = False
                self._menu_consuming = False
            if self._menu_consuming:
                held.clear()
                if not menu_active:
                    tapped.clear()
            # 手持工具时抑制 A 键的「确认点击」鼠标左键点击：游戏里左键=使用工具，
            # 拿着鱼竿/锄头按 A 想跳跃/翻越/交互时，这个多余点击会被判成使用工具，
            # 导致无法跳跃。工具使用本身走 RT(use_tool)，不受影响。
            # P2-2：用带短延迟的抑制器覆盖「先按 A、后按 RT」——点击推迟 60ms，
            # 窗口内 RT 进入 held 就追溯性取消。截屏菜单导航激活时 bypass，不改其时序。
            tapped = self.click_suppressor.submit(
                tapped, held, self.engine.config.suppress_click_while_tool, now,
                bypass=self._menu_consuming,
            )
            if tp_event.swipe and not self._menu_consuming:
                swipe_target = self.store.touchpad_swipes.get(tp_event.swipe, "")
                if swipe_target:
                    tapped.add(swipe_target)

            # 仅 DualSense 特殊优化：切到触控板鼠标模式时自动按住 Alt 显现游戏光标。
            menu = self._menu_consuming
            hold_alt = not menu and self._auto_show_mouse_hold(device, tp_event.mode)
            sent = self.sink.apply_actions(
                move_x=0 if menu else cmd.move_x,
                move_y=0 if menu else cmd.move_y,
                look_x=0 if menu else cmd.look_x,
                look_y=0 if menu else cmd.look_y,
                held_actions=held,
                tapped_actions=frozenset(tapped),
                touch_mouse_dx=0 if menu else tp_event.mouse_dx,
                touch_mouse_dy=0 if menu else tp_event.mouse_dy,
                touch_left_tap=menu_click or (not menu and tp_event.mouse_left_tap),
                touch_right_tap=not menu and tp_event.mouse_right_tap,
                hold_alt_override=hold_alt,
                dt=dt,
                allow_any_window=not menu and self.engine.config.target_any_window,
                now=now,
            )

            # 触觉反馈已整体停用：主循环不再调用 _fire_haptics，运行时不会产生任何
            # 手柄震动或扳机效果。底层模块保留，便于以后按需恢复。
            # self._fire_haptics(
            #     act_frame, tapped, cmd.move_x, cmd.move_y, now,
            #     rt=reading.right_trigger,
            #     allow=sent and not capturing,
            # )

            active_actions = sorted(set(held) | tapped)
            if menu_click and sent and self.sink.last_send_ok:
                active_actions.append("confirm_click")
            uipi = bool(gstat.get("uipi_blocked") or (not self.sink.last_send_ok and self.sink.last_error == 5))
            self.hub.publish(
                enabled=self.enabled,
                device=device.as_dict(),
                devices=[d.as_dict() for d in self.devices],
                profile=self._profile(device.kind).as_dict(),
                reading=reading.as_dict(),
                config=self.engine.config.as_dict(),
                bindings=self.store.bindings,
                touchpad_swipes=self.store.touchpad_swipes,
                touchpad=self.touchpad.status_dict(),
                active_actions=active_actions,
                active_modifiers=sorted(m.value for m in act_frame.active_modifiers),
                capture_active=False,
                send_ok=self.sink.last_send_ok,
                **{**gstat, "uipi_blocked": uipi},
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
        bg_stop = threading.Event()
        bg_thread: threading.Thread | None = None
        menu_thread: threading.Thread | None = None
        if not stop.is_set():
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
                bg_stop.set()
                self._bg_monitor_active = False
                if bg_thread is not None and bg_thread.is_alive():
                    bg_thread.join(timeout=1.5)
                if menu_thread is not None:
                    menu_thread.join(timeout=1.0)
                with self._op_lock:
                    self._clear_input_state_locked()
                    self.manager.close()
                    self.hub.publish(active_actions=[], active_modifiers=[])
