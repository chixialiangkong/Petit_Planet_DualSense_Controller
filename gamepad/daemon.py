"""手柄守护进程：热插拔识别多协议手柄、组合键解析、DualSense 触控板双模式与游戏输入送达。"""
from __future__ import annotations

import contextlib
import ctypes
import sys
import threading
import time

from .bindings import ACTION_CATALOG, BindingStore, ChordResolver
from .devices import GamepadManager, list_hid_pads
from .engine import Engine, EngineConfig
from .haptic_config import HapticStore
from .haptic_runtime import HapticRuntime
from .hid_native import DUALSENSE_PIDS, SONY_VID
from .model import Button, Kind, Reading
from .profiles import profile_for
from .sink import USER32, InputSink, game_status, is_admin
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
    ) -> None:
        self.hub = hub or Hub()
        self.hub.owner = self
        self.manager = GamepadManager()
        self.backend = self.manager.xinput
        self.engine = Engine()
        self.store = store or BindingStore()
        self.haptic_store = haptic_store or HapticStore()
        self.haptic_runtime = HapticRuntime()
        # 真实游戏事件注入点；没有检测器时保持为空，触觉层绝不凭 A 键猜钓鱼事件。
        self.haptic_game_events: dict = {}
        self.resolver = ChordResolver()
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

    def _clear_input_state_locked(self) -> None:
        """在锁内统一释放输出并重置引擎、组合键和触控板状态。"""
        self.sink.release_all()
        self.engine.reset()
        self.resolver.reset()
        self.touchpad.reset()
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
                self.engine.reset()
                self.resolver.reset()
                self.touchpad.reset()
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
                self.engine.reset()
                self.resolver.reset()
                self.touchpad.reset()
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
            if tp_event.swipe:
                swipe_target = self.store.touchpad_swipes.get(tp_event.swipe, "")
                if swipe_target:
                    tapped.add(swipe_target)

            # 仅 DualSense 特殊优化：切到触控板鼠标模式时自动按住 Alt 显现游戏光标。
            hold_alt = self._auto_show_mouse_hold(device, tp_event.mode)
            sent = self.sink.apply_actions(
                move_x=cmd.move_x,
                move_y=cmd.move_y,
                look_x=cmd.look_x,
                look_y=cmd.look_y,
                held_actions=held,
                tapped_actions=frozenset(tapped),
                touch_mouse_dx=tp_event.mouse_dx,
                touch_mouse_dy=tp_event.mouse_dy,
                touch_left_tap=tp_event.mouse_left_tap,
                touch_right_tap=tp_event.mouse_right_tap,
                hold_alt_override=hold_alt,
                dt=dt,
                allow_any_window=self.engine.config.target_any_window,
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
        if not stop.is_set():
            self._bg_monitor_active = True
            bg_thread = threading.Thread(
                target=self._background_monitor,
                args=(bg_stop,),
                name="petitpad-monitor",
                daemon=True,
            )
            bg_thread.start()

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
                    self._hotkey()
                    # 后台线程缺席（异常退出 / 单测）时才在主循环兜底重扫。
                    if not self._bg_monitor_active:
                        self._rescan(now)
                    self.step(dt)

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
                with self._op_lock:
                    self._clear_input_state_locked()
                    self.manager.close()
                    self.hub.publish(active_actions=[], active_modifiers=[])
