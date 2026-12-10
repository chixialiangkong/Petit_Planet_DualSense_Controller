"""Windows menu navigation using pixels from the foreground game window."""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median
import time

from .model import Button
from .sink import foreground_game_client

CAPTURE_INTERVAL = 0.12
MAX_FRAME_AGE = 0.45
CONFIRM_TIMEOUT = 0.65
# 菜单帧消失后继续吞掉输入的宽限期：只需要吃掉「界面关闭瞬间的一两帧识别
# 抖动」，不能复用 CONFIRM_TIMEOUT（0.65s）——那会让玩家关掉对话框/背包后
# 半秒多内移动、视角与按键全被清空，明显感觉卡住。
MENU_EXIT_GRACE = 0.15
# 本模块是否真实可用。打包脚本会用空壳替身顶掉本文件（不带 Pillow、成品瘦身），
# 替身里该标志为 False，界面据此把「对话和背包导航」开关置灰并说明原因。
AVAILABLE = True
SAMPLE_WIDTH = 550
DIRECTIONS = {
    Button.DPAD_UP: (-1, 0),
    Button.DPAD_DOWN: (1, 0),
    Button.DPAD_LEFT: (0, -1),
    Button.DPAD_RIGHT: (0, 1),
}
Point = tuple[int, int]
Bounds = tuple[int, int, int, int]


@dataclass(frozen=True)
class MenuLayout:
    kind: str
    rows: tuple[tuple[Point, ...], ...]


@dataclass(frozen=True)
class MenuFrame:
    bounds: Bounds
    size: tuple[int, int]
    layout: MenuLayout
    captured_at: float

    def screen_point(self, point: Point) -> Point:
        left, top, right, bottom = self.bounds
        width, height = self.size
        return (
            left + int((point[0] + 0.5) * (right - left) / width),
            top + int((point[1] + 0.5) * (bottom - top) / height),
        )


def _segments(mask):
    start = None
    for i, item in enumerate(mask):
        if item and start is None:
            start = i
        elif not item and start is not None:
            yield start, i
            start = None
    if start is not None:
        yield start, i + 1


def _dialog_layout(image) -> MenuLayout | None:
    w, h = image.size
    pixels = image.load()

    def paper(pixel):
        r, g, b = pixel
        return r >= 222 and g >= 220 and 183 <= b <= 224 and 12 <= r - b <= 36

    # Verify the dialogue bubble independently of the dark choice backgrounds.
    bubble_samples = [
        paper(pixels[int(w*x), int(h*y)])
        for x in (.32, .43, .54, .65, .70)
        for y in (.81, .89, .93)
    ]
    if sum(bubble_samples) < 10:
        return None

    def choice(pixel):
        r, g, b = pixel
        return 30 <= r <= 95 and 2 <= r - g <= 17 and 1 <= g - b <= 15

    def lettering(pixel):
        r, g, b = pixel
        return r >= 150 and g >= 140 and b >= 110 and -5 <= r-g <= 32 and g-b >= 0

    x0, x1 = int(w*.60), int(w*.89)
    y0, y1 = int(h*.29), int(h*.73)
    spans = []
    for y in range(y0, y1):
        groups = []
        for start, end in _segments(choice(pixels[x, y]) for x in range(x0, x1)):
            if end-start < 3:
                continue
            if groups and start-groups[-1][1] <= w*.095:
                left, _, count = groups[-1]
                groups[-1] = (left, end, count+end-start)
            else:
                groups.append((start, end, end-start))
        candidates = [
            (left, right, count) for left, right, count in groups
            if w*.078 <= right-left <= w*.24 and count >= (right-left)*.28
        ]
        l, r, _ = max(candidates, key=lambda area: area[2], default=(0, 0, 0))
        spans.append((l+x0, r+x0))
    centers = []
    bands: list[tuple[int, int]] = []
    for a, b in _segments(r > l for l, r in spans):
        if bands and a-bands[-1][1] <= max(1, round(h*.005)):
            bands[-1] = (bands[-1][0], b)
        else:
            bands.append((a, b))
    for a, b in bands:
        if not h*.026 <= b-a <= h*.075:
            continue
        lefts, rights = zip(*((l, r) for l, r in spans[a:b] if r > l))
        l, r = int(median(lefts)), int(median(rights))
        # Choices have pale lettering inside a dark capsule.
        if sum(lettering(pixels[x, y]) for x in range(l, r)
               for y in range(a+y0, b+y0)) < w*.026:
            continue
        centers.append(((l+r)//2, (a+b)//2+y0))
    if 2 <= len(centers) <= 5:
        if all(abs(x-centers[0][0]) < w*.085 for x, _ in centers):
            return MenuLayout("dialog", tuple((p,) for p in centers))
    return MenuLayout("dialog", ())


def detect_layout(image) -> MenuLayout | None:
    if image.width != SAMPLE_WIDTH or not 190 <= image.height <= 440:
        return None
    return _dialog_layout(image) or _bag_layout(image)


class MenuCapture:
    """Publish a snapshot only when two successive captures agree."""

    def __init__(self):
        self.latest: MenuFrame | None = None
        self._previous: MenuFrame | None = None

    def sample(self, enabled: bool) -> None:
        try:
            if not enabled:
                self._previous = self.latest = None
                return
            bounds = foreground_game_client()
            if bounds is None:
                self._previous = self.latest = None
                return
            from PIL import Image, ImageGrab

            captured_at = time.monotonic()
            picture = ImageGrab.grab(bbox=bounds, all_screens=True)
            height = max(1, round(picture.height * SAMPLE_WIDTH / picture.width))
            picture = picture.convert("RGB").resize((SAMPLE_WIDTH, height), Image.Resampling.BILINEAR)
            layout = detect_layout(picture)
            if layout is None or bounds != foreground_game_client():
                self._previous = self.latest = None
                return
            frame = MenuFrame(bounds, picture.size, layout, captured_at)
            old = self._previous
            self._previous = frame
            stable = old and old.bounds == bounds and old.size == frame.size
            self.latest = frame if stable and _same_layout(old.layout, layout) else None
        except (ImportError, OSError, ValueError):
            self._previous = self.latest = None


def _same_layout(old: MenuLayout, new: MenuLayout) -> bool:
    if old.kind != new.kind or tuple(map(len, old.rows)) != tuple(map(len, new.rows)):
        return False
    return all(abs(x-a) <= 4 and abs(y-b) <= 4
               for old_row, new_row in zip(old.rows, new.rows)
               for (x, y), (a, b) in zip(old_row, new_row))


class MenuSelection:
    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.kind = ""
        self._row = self._col = 0
        self._clicked_at = 0.0
        self._pending: tuple[MenuFrame, float] | None = None

    def step(self, frame: MenuFrame, edges: frozenset[Button], confirm: bool,
             now: float, cursor: Point, *, close: bool = False) -> tuple[Point | None, bool]:
        rows = frame.layout.rows
        if self.kind != frame.layout.kind:
            self.reset()
            self.kind = frame.layout.kind
            if rows:
                self._row, self._col = min(
                    ((row, col) for row, line in enumerate(rows) for col in range(len(line))),
                    key=lambda index: sum(
                        (a-b)**2 for a, b in zip(frame.screen_point(rows[index[0]][index[1]]), cursor)
                    ),
                )
        if not rows:
            return None, False
        self._row = min(self._row, len(rows)-1)
        self._col = min(self._col, len(rows[self._row])-1)
        if close:
            self._pending = None
            return None, False
        if self._pending is not None:
            prior, pressed_at = self._pending
            if (frame.bounds != prior.bounds or not _same_layout(prior.layout, frame.layout)
                    or now-pressed_at > CONFIRM_TIMEOUT):
                self._pending = None
            elif frame.captured_at > pressed_at:
                self._pending = None
                self._clicked_at = now
                return frame.screen_point(rows[self._row][self._col]), True
            else:
                return None, False
        if frame.captured_at <= self._clicked_at or now-self._clicked_at < .28:
            return None, False
        for button in DIRECTIONS:
            if button in edges:
                dr, dc = DIRECTIONS[button]
                self._row = max(0, min(len(rows)-1, self._row+dr))
                self._col = max(0, min(len(rows[self._row])-1, self._col+dc))
                return frame.screen_point(rows[self._row][self._col]), False
        if confirm:
            self._pending = (frame, now)
        return None, False


def _bag_layout(image) -> MenuLayout | None:
    w, h = image.size
    px = image.load()

    def cream(pixel):
        r, g, b = pixel
        return 205 <= r <= 250 and 0 <= r-g <= 16 and 12 <= r-b <= 40

    # The bag has a cream panel at the right and a darker currency pill
    # in its header. The panel alone also occurs in other game menus.
    panel = [(int(w*x), int(h*y)) for x in (.93, .98) for y in (.15, .31, .49, .68, .84)]
    pill = [px[int(w*x), int(h*.036)] for x in (.865, .88, .895, .907)]
    if sum(cream(px[x, y]) for x, y in panel) < 8 or sum(max(p) < 115 for p in pill) < 3:
        return None

    directions = ((1, 0), (0, 1), (-1, 0), (0, -1),
                  (.707, .707), (-.707, .707), (-.707, -.707), (.707, -.707))
    radius = max(4, round(h*.034))

    def cell_score(x, y):
        score = 0
        for dx, dy in directions:
            a = px[x+round(dx*(radius+3)), y+round(dy*(radius+3))]
            if not cream(a):
                continue
            for d in range(radius-2, radius+2):
                b = px[x+round(dx*d), y+round(dy*d)]
                if max(abs(v-u) for v, u in zip(a, b)) >= 5:
                    score += 1
                    break
        return score

    # Look for repeated circular cells, anchored to the right panel. Confirm
    # each row with the screenshot rather than clicking a guessed grid.
    reach = max(2, round(h*.014))
    margin = radius+3+reach
    for offset, pitch_x, first_y, pitch_y in (
        (.428, .086, .128, .085),
        (.477, .0964, .138, .0955),
        (.606, .0889, .111, .0889),
    ):
        cols = [round(w-h*(offset-col*pitch_x)) for col in range(4)]
        if cols[0] <= margin or cols[-1] >= w-margin:
            continue
        rows = []
        row = 0
        while (y := round(h*(first_y+row*pitch_y))) <= h*.84:
            line = []
            for x in cols:
                candidates = (
                    (cell_score(x+dx, y+dy), -(dx*dx+dy*dy), x+dx, y+dy)
                    for dx in range(-reach, reach+1, 2) for dy in range(-reach, reach+1, 2)
                )
                score, _, cx, cy = max(candidates)
                if score >= 5:
                    line.append((cx, cy))
            if len(line) == 4:
                rows.append(tuple(line))
            elif rows:
                break
            row += 1
        if len(rows) >= 3:
            return MenuLayout("bag", tuple(rows))
    return None
