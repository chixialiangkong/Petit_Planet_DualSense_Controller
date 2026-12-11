"""Capture and publish stable menu frames from the Windows foreground game client."""
from __future__ import annotations

import time

from .menu_detection import SAMPLE_WIDTH, detect_bag_scroll_edge, detect_layout
from .menu_selection import (
    CONFIRM_TIMEOUT as CONFIRM_TIMEOUT,
    MenuFrame as MenuFrame,
    MenuLayout as MenuLayout,
    MenuSelection as MenuSelection,
    bag_grid,
    same_layout,
)
from .sink import foreground_game_client

CAPTURE_INTERVAL = 0.12
MAX_FRAME_AGE = 0.45
# 菜单帧消失后继续吞掉输入的宽限期：只需要吃掉「界面关闭瞬间的一两帧识别
# 抖动」，不能复用 CONFIRM_TIMEOUT（0.65s）——那会让玩家关掉对话框/背包后
# 半秒多内移动、视角与按键全被清空，明显感觉卡住。
MENU_EXIT_GRACE = 0.15
# 本模块是否真实可用。打包脚本会用空壳替身顶掉本文件（不带 Pillow、成品瘦身），
# 替身里该标志为 False，界面据此把「对话和背包导航」开关置灰并说明原因。
AVAILABLE = True


class MenuCapture:
    """Publish a snapshot only when two successive captures agree."""

    def __init__(self):
        self.latest: MenuFrame | None = None
        self.bag_seen: MenuFrame | None = None
        self.scroll_preview: MenuFrame | None = None
        self._bag_missing_frames = 0
        self._previous: MenuFrame | None = None

    def sample(self, enabled: bool, scroll: tuple[int, MenuFrame] | None = None) -> None:
        try:
            self.scroll_preview = None
            if not enabled:
                self._previous = self.latest = self.bag_seen = None
                self._bag_missing_frames = 0
                return
            bounds = foreground_game_client()
            if bounds is None:
                self._previous = self.latest = self.bag_seen = None
                self._bag_missing_frames = 0
                return
            from PIL import Image, ImageGrab

            picture = ImageGrab.grab(bbox=bounds, all_screens=True)
            captured_at = time.monotonic()
            height = max(1, round(picture.height * SAMPLE_WIDTH / picture.width))
            picture = picture.convert("RGB").resize((SAMPLE_WIDTH, height), Image.Resampling.BILINEAR)
            if scroll:
                direction, reference = scroll
                if reference.bounds == bounds and reference.size == picture.size:
                    edge = detect_bag_scroll_edge(picture, reference.layout, direction)
                    if edge and bounds == foreground_game_client():
                        self.scroll_preview = MenuFrame(bounds, picture.size, MenuLayout("bag", (edge,)), captured_at)
            layout = detect_layout(picture)
            if bounds != foreground_game_client():
                self._previous = self.latest = self.bag_seen = None
                self._bag_missing_frames = 0
                return
            if layout is None or layout.kind not in ("bag", "bag_item"):
                # A slow or missing capture provides no evidence that the bag was
                # closed. Resume ordinary actions after two observed absences.
                if self.bag_seen is not None:
                    self._bag_missing_frames += 1
                    if self._bag_missing_frames >= 2:
                        self.bag_seen = None
            else:
                self.bag_seen = MenuFrame(bounds, picture.size, layout, captured_at)
                self._bag_missing_frames = 0
            if layout is None:
                self._previous = self.latest = None
                return
            frame = MenuFrame(bounds, picture.size, layout, captured_at)
            old = self._previous
            self._previous = frame
            stable = old and old.bounds == bounds and old.size == frame.size
            stable_layout = stable and same_layout(old.layout, layout)
            if (stable and not stable_layout and old.layout.kind == layout.kind == "bag_item"
                    and old.layout.grid_rows and layout.grid_rows):
                stable_layout = same_layout(bag_grid(old).layout, bag_grid(frame).layout)
            self.latest = frame if stable_layout else None
        except (ImportError, OSError, ValueError):
            self._previous = self.latest = None
