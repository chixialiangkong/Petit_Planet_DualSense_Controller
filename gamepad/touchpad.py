"""DualSense / DualShock 4 触控板双模式引擎。

两种模式通过「物理按下触控板」无缝切换：
1. 快捷手势模式（默认，对马岛之魂风格）：
   - 单指快速上/下/左/右滑动分别触发 4 个自定义游戏功能（默认：上地图、下相机、左络米足迹、右备忘录）；
   - 每次滑动仅触发一次，不连发、不误触。
2. 触控板鼠标模式：
   - 单指在触控板移动直接平滑控制鼠标指针；
   - 轻点左半触控板 (x < 0.5) = 鼠标左键点击；
   - 轻点右半触控板 (x >= 0.5) = 鼠标右键点击；
   - 再次物理按下触控板 -> 切回快捷手势模式。
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from .model import Button, Reading

SWIPE_THRESHOLD = 0.22       # 归一化滑动触发阈值（约 22% 触控板宽/高）
TAP_MAX_SECONDS = 0.25       # 轻点判定最大按触时长
TAP_MAX_TRAVEL = 0.065       # 轻点判定最大位移（防移动鼠标误判成轻点）
MOUSE_BASE_SCALE = 1550.0    # 整块触控板宽度对应的鼠标基准位移像素


@dataclass(frozen=True)
class TouchpadEvent:
    """单帧触控板解析结果。"""

    mode: str                     # "gesture" | "mouse"
    mode_changed: bool = False
    swipe: str = ""               # "" | "up" | "down" | "left" | "right"
    mouse_dx: float = 0.0
    mouse_dy: float = 0.0
    mouse_left_tap: bool = False
    mouse_right_tap: bool = False


class TouchpadProcessor:
    """有状态的触控板手势与分半鼠标状态机。"""

    def __init__(self) -> None:
        self.mode: str = "gesture"
        self.last_event: str = ""
        self.last_event_at: float = 0.0

        self._prev_click = False
        self._touching = False
        self._touch_id = -1
        self._start_x = 0.0
        self._start_y = 0.0
        self._prev_x = 0.0
        self._prev_y = 0.0
        self._start_time = 0.0
        self._max_travel = 0.0
        self._swipe_fired = False
        self._clicked_during_touch = False

    def set_mode(self, mode: str) -> str:
        if mode in ("gesture", "mouse"):
            self.mode = mode
            self._swipe_fired = True
            self._clicked_during_touch = True
            self._mark(f"mode_{mode}")
        return self.mode

    def reset(self) -> None:
        self._prev_click = False
        self._touching = False
        self._touch_id = -1
        self._swipe_fired = False
        self._clicked_during_touch = False

    def _mark(self, label: str, now: float | None = None) -> None:
        self.last_event = label
        self.last_event_at = time.time() if now is None else now

    def status_dict(self) -> dict:
        return {
            "mode": self.mode,
            "last_event": self.last_event,
            "last_event_at": self.last_event_at,
        }

    def step(
        self,
        reading: Reading,
        *,
        sensitivity: float = 1.0,
        now: float | None = None,
    ) -> TouchpadEvent:
        ts = time.monotonic() if now is None else now
        if not reading.connected:
            self.reset()
            return TouchpadEvent(mode=self.mode)

        clicked = Button.TOUCHPAD in reading.pressed
        mode_changed = False
        if clicked and not self._prev_click:
            self.mode = "mouse" if self.mode == "gesture" else "gesture"
            mode_changed = True
            self._clicked_during_touch = True
            self._swipe_fired = True
            self._mark(f"mode_{self.mode}")
        self._prev_click = clicked

        if clicked:
            self._clicked_during_touch = True

        active = reading.touch_active
        tx, ty, tid = reading.touch_x, reading.touch_y, reading.touch_id

        swipe = ""
        mouse_dx = 0.0
        mouse_dy = 0.0
        left_tap = False
        right_tap = False

        if active:
            is_new_touch = (not self._touching) or (tid != self._touch_id)
            if is_new_touch:
                self._touching = True
                self._touch_id = tid
                self._start_x = tx
                self._start_y = ty
                self._prev_x = tx
                self._prev_y = ty
                self._start_time = ts
                self._max_travel = 0.0
                self._swipe_fired = False
                self._clicked_during_touch = clicked
            else:
                dx_total = tx - self._start_x
                dy_total = ty - self._start_y
                dist = (dx_total * dx_total + dy_total * dy_total) ** 0.5
                if dist > self._max_travel:
                    self._max_travel = dist

                if self.mode == "gesture":
                    if not self._swipe_fired and not self._clicked_during_touch:
                        if abs(dx_total) >= SWIPE_THRESHOLD or abs(dy_total) >= SWIPE_THRESHOLD:
                            if abs(dy_total) >= abs(dx_total):
                                swipe = "up" if dy_total < 0 else "down"
                            else:
                                swipe = "left" if dx_total < 0 else "right"
                            self._swipe_fired = True
                            self._mark(f"swipe_{swipe}")
                else:
                    # 鼠标模式：单指平滑移动指针（触控板物理按下瞬间屏蔽抖动）
                    if not clicked:
                        step_dx = tx - self._prev_x
                        step_dy = ty - self._prev_y
                        # 过滤极端跳点
                        if abs(step_dx) < 0.35 and abs(step_dy) < 0.35:
                            scale = MOUSE_BASE_SCALE * max(0.3, min(2.5, sensitivity))
                            # 触控板纵横比约 16:9，Y 轴按 0.62 缩放保证横纵手感一致
                            mouse_dx = step_dx * scale
                            mouse_dy = step_dy * scale * 0.62

                self._prev_x = tx
                self._prev_y = ty
        else:
            if self._touching:
                # 抬手时判断是否为鼠标模式下的左/右分区轻点
                elapsed = ts - self._start_time
                if (
                    self.mode == "mouse"
                    and not self._clicked_during_touch
                    and not mode_changed
                    and elapsed <= TAP_MAX_SECONDS
                    and self._max_travel <= TAP_MAX_TRAVEL
                ):
                    if self._start_x < 0.5:
                        left_tap = True
                        self._mark("tap_left")
                    else:
                        right_tap = True
                        self._mark("tap_right")
                self._touching = False
                self._touch_id = -1
                self._swipe_fired = False
                self._clicked_during_touch = False

        return TouchpadEvent(
            mode=self.mode,
            mode_changed=mode_changed,
            swipe=swipe,
            mouse_dx=mouse_dx,
            mouse_dy=mouse_dy,
            mouse_left_tap=left_tap,
            mouse_right_tap=right_tap,
        )
