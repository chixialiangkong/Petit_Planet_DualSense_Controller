"""手柄守护进程：热插拔识别多协议手柄、组合键解析、DualSense 触控板双模式与游戏输入送达。"""
from __future__ import annotations

import threading
import time

from .bindings import ACTION_CATALOG, BindingStore, ChordResolver
from .devices import GamepadManager
from .engine import Engine, EngineConfig
from .haptic_config import HapticStore
from .haptic_runtime import HapticRuntime
from .model import Kind, Reading
from .profiles import profile_for
from .sink import USER32, InputSink, game_status, is_admin
from .touchpad import TouchpadProcessor

TOGGLE_HOTKEY = 0x77  # F8
RESCAN_INTERVAL = 0.65
CAPTURE_TIMEOUT = 30.0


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
            snap.update(sink.wheel_stats())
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
        self._status_at = 0.0
        self._capture_until = 0.0
        self._last_toggle = 0.0
        self._profile_cache: dict = {}
        self._cached_game_status: dict = game_status()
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

    def _rescan(self, now: float) -> bool:
        with self._op_lock:
            if now < self._rescan_at:
                return False
            self._rescan_at = now + RESCAN_INTERVAL
            prev_device = self._device()
            prev_id = prev_device.device_id if prev_device is not None else ""
            devices = self.manager.scan()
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
        if now >= self._status_at:
            self._status_at = now + 0.35
            self._cached_game_status = game_status()
        return self._cached_game_status

    def _device(self):
        if not self.devices:
            return None
        if self._selected_device_id:
            for dev in self.devices:
                if dev.device_id == self._selected_device_id:
                    return dev
        return self.devices[min(self.index, len(self.devices) - 1)]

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
                )
                return

            reading = self.manager.read(device)
            if not reading.connected:
                if self.sink.active:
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
                )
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
                )
                return

            tp_event = self.touchpad.step(
                reading,
                sensitivity=self.engine.config.touchpad_sensitivity,
                now=now,
            )
            act_frame = self.resolver.step(cmd.pressed, self.store.bindings)

            tapped = set(act_frame.tapped_actions)
            if tp_event.swipe:
                swipe_target = self.store.touchpad_swipes.get(tp_event.swipe, "")
                if swipe_target:
                    tapped.add(swipe_target)

            hold_alt = bool(tp_event.mode == "mouse" and self.engine.config.auto_alt_mouse_mode)
            sent = self.sink.apply_actions(
                move_x=cmd.move_x,
                move_y=cmd.move_y,
                look_x=cmd.look_x,
                look_y=cmd.look_y,
                held_actions=act_frame.held_actions,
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

            active_actions = sorted(set(act_frame.held_actions) | tapped)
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
            )

    def run(self, stop: threading.Event | None = None) -> None:
        stop = stop or self.hub.stop_event
        last = time.monotonic()
        try:
            while not stop.is_set():
                now = time.monotonic()
                dt = min(0.05, now - last)
                last = now
                self._hotkey()
                self._rescan(now)
                self.step(dt)
                time.sleep(self.interval)
        finally:
            with self._op_lock:
                self._clear_input_state_locked()
                self.manager.close()
                self.hub.publish(active_actions=[], active_modifiers=[])
