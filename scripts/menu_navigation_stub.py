"""截屏菜单导航的空壳替身（仅用于打包时顶替，勿在日常源码中启用）。

用途：打包正式 exe 时临时替换 gamepad/menu_navigation.py，让成品不带 Pillow、
体积回到 ~9MB，且界面上的「对话和背包导航」开关点了也不会有任何行为（安全空转）。

接口与原模块完全一致，daemon.py 无需改动即可 import。所有方法都是安全 no-op：
- MenuCapture.sample() 永远把 latest 置 None → daemon 的 menu_active 恒为 False；
- MenuSelection.step() 永远返回 (None, False, 0) → 不移动光标、不点击、不滚动。

打包脚本 scripts/build_clean.ps1 会在打包前把本文件复制成 gamepad/menu_navigation.py，
打包完成（无论成功失败）后用备份还原原文件。用户源码里的半成品保持原样。
"""
from __future__ import annotations

from dataclasses import dataclass

# 与原模块相同的常量，保证 daemon 的 _menu_monitor 计时代码可正常运行。
CAPTURE_INTERVAL = 0.12
FAST_CAPTURE_INTERVAL = 0.03
MAX_FRAME_AGE = 0.45
CONFIRM_TIMEOUT = 0.65
MENU_EXIT_GRACE = 0.15
# 空壳构建：功能不存在，界面据此置灰开关并提示「本版本未包含该功能」。
AVAILABLE = False


@dataclass(frozen=True)
class MenuLayout:
    kind: str = ""
    rows: tuple = ()
    categories: tuple = ()


@dataclass(frozen=True)
class MenuFrame:
    bounds: tuple = ()
    size: tuple = (0, 0)
    layout: MenuLayout = None
    captured_at: float = 0.0


class MenuCapture:
    """空壳：永不发布菜单帧。"""

    def __init__(self) -> None:
        self.latest: MenuFrame | None = None
        self.bag_seen: MenuFrame | None = None
        self.scroll_preview: MenuFrame | None = None

    dialog_candidate = bubble = None
    checked_at = -float('inf')
    capturing = False

    def failed_capture(self):
        pass

    def sample(self, enabled: bool, scroll=None, *, dialogs=True, bags=True) -> None:
        self.latest = None


class MenuSelection:
    """空壳：不移动、不点击。"""

    def __init__(self) -> None:
        self.kind = ""

    def reset(self) -> None:
        self.kind = ""

    def cancel_confirm(self) -> None:
        pass

    @property
    def scroll_reference(self) -> None:
        return None

    def preview_scroll_position(self, frame: MenuFrame, now: float, *, fast: bool = False) -> None:
        return None

    def step(self, *args, **kwargs):
        return None, False, 0
