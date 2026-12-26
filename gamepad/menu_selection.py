"""Menu layout coordinates and per-session selection state."""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from .model import Button

CONFIRM_TIMEOUT = 0.65
BAG_SCROLL_SETTLE = 0.20
BAG_SCROLL_LAYOUT_WAIT = 0.65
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
    categories: tuple[Point, ...] = ()
    grid_rows: tuple[tuple[Point, ...], ...] = ()
    lettering: tuple[int, ...] = field(default=(), repr=False)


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


def same_layout(old: MenuLayout, new: MenuLayout) -> bool:
    if (old.kind != new.kind or tuple(map(len, old.rows)) != tuple(map(len, new.rows))
            or tuple(map(len, old.grid_rows)) != tuple(map(len, new.grid_rows))
            or len(old.categories) != len(new.categories)):
        return False
    if len(old.lettering) != len(new.lettering):
        return False
    for a, b in zip(old.lettering, new.lettering):
        # Allow a pixel of drift around the detected centre. A new label at
        # identical coordinates must invalidate the old confirmation.
        if a != b and not any(
                (shifted ^ b).bit_count() <= max(6, (shifted | b).bit_count() // 16)
                for n in (0, -1, 1, 144, -144, 143, -143, 145, -145)
                for shifted in (a << n if n >= 0 else a >> -n,)):
            return False
    return all(abs(x-a) <= 4 and abs(y-b) <= 4
               for old_row, new_row in zip((*old.rows, *old.grid_rows, old.categories),
                                           (*new.rows, *new.grid_rows, new.categories))
               for (x, y), (a, b) in zip(old_row, new_row))


def bag_grid(frame: MenuFrame) -> MenuFrame:
    return replace(frame, layout=MenuLayout("bag", frame.layout.grid_rows, frame.layout.categories))


class MenuSelection:
    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.kind = ""
        self._row = self._col = 0
        self._category: int | None = None
        self._clicked_at = 0.0
        self._scrolled_at = -float("inf")
        self._scroll_target: tuple[int, Point, MenuFrame] | None = None
        self._scroll_preview_at = 0.0
        self._cursor_anchor: Point | None = None
        self._digits_down: frozenset[int] = frozenset()
        self._pending: tuple[MenuFrame, float] | None = None
        self._dialog_repeats: list[tuple[MenuFrame, float]] = []
        self._dialog_frame: MenuFrame | None = None

    def cancel_confirm(self) -> None:
        self._pending = None
        self._dialog_repeats.clear()

    @property
    def scroll_reference(self) -> tuple[int, MenuFrame] | None:
        target = self._scroll_target
        return (target[0], target[2]) if target else None

    def preview_scroll_position(self, frame: MenuFrame, now: float, *, fast: bool = False) -> Point | None:
        """Follow an observed post-scroll row without enabling a click or wheel action."""
        settle = .055 if fast else BAG_SCROLL_SETTLE
        if (self._scroll_target is None or frame.captured_at <= self._scroll_preview_at
                or frame.captured_at <= self._scrolled_at
                or now - self._scrolled_at < settle):
            return None
        if frame.layout.kind == "bag_item":
            frame = bag_grid(frame)
        if frame.layout.kind != "bag" or not frame.layout.rows:
            return None
        self._scroll_preview_at = frame.captured_at
        direction, prior_point, reference = self._scroll_target
        if frame.bounds != reference.bounds or same_layout(reference.layout, frame.layout):
            return None
        row = frame.layout.rows[-1 if direction > 0 else 0]
        point = frame.screen_point(row[min(self._col, len(row)-1)])
        if sum((a-b)**2 for a, b in zip(point, prior_point)) <= (6 if fast else 0)**2:
            return None
        return point

    def _target(self, frame: MenuFrame, point: Point) -> Point:
        self._cursor_anchor = frame.screen_point(point)
        return self._cursor_anchor

    def _nearest_cell(self, frame: MenuFrame, cursor: Point) -> tuple[int, int, int]:
        return min(
            (sum((a-b)**2 for a, b in zip(frame.screen_point(point), cursor)), row, col)
            for row, line in enumerate(frame.layout.rows)
            for col, point in enumerate(line)
        )

    def _dialog_step(self, frame: MenuFrame, edges: frozenset[Button], confirm: bool,
                     now: float, cursor: Point, close: bool) -> tuple[Point | None, bool, int]:
        # Direction changes must work even during the button pulse cooldown.
        prior = self._dialog_frame
        rows = frame.layout.rows
        if (self.kind != frame.layout.kind or prior is None or prior.bounds != frame.bounds
                or prior.size != frame.size or not same_layout(prior.layout, frame.layout)):
            self.reset()
            self.kind = frame.layout.kind
            if rows:
                _, self._row, _ = self._nearest_cell(frame, cursor)
        self._dialog_frame = frame
        if close or not rows:
            self.cancel_confirm()
            return None, False, 0
        point = None
        if self.kind == "dialog":
            direction = int(Button.DPAD_DOWN in edges) - int(Button.DPAD_UP in edges)
            if direction:
                self.cancel_confirm()
                self._row = max(0, min(len(rows)-1, self._row + direction))
                point = self._target(frame, rows[self._row][0])
        if self._pending:
            before, pressed = self._pending
            if now - pressed > CONFIRM_TIMEOUT or not same_layout(before.layout, frame.layout):
                self.cancel_confirm()
        if confirm:
            if self._pending is None:
                self._pending = (frame, now)
            elif len(self._dialog_repeats) < 3:
                self._dialog_repeats.append((frame, now))
        if self._pending:
            before, pressed = self._pending
            # Exactly one pulse per fresh capture. Never reuse the previous
            # choice if the next screen moved, vanished or has different rows.
            if (frame.captured_at > max(pressed, self._clicked_at)
                    and now - self._clicked_at >= .08):
                self._pending = self._dialog_repeats.pop(0) if self._dialog_repeats else None
                self._clicked_at = now
                return self._target(frame, rows[self._row][0]), True, 0
        return point, False, 0

    def step(self, frame: MenuFrame, edges: frozenset[Button], confirm: bool,
             now: float, cursor: Point, *, close: bool = False,
             digits: frozenset[int] = frozenset(), sync_cursor: bool = False) -> tuple[Point | None, bool, int]:
        layout = frame.layout
        if layout.kind in ("dialog", "dialog_continue"):
            return self._dialog_step(frame, edges, confirm, now, cursor, close)
        if layout.kind != "bag_item" or not layout.grid_rows or close:
            return self._step(frame, edges, confirm, now, cursor, close=close,
                              digits=digits, sync_cursor=sync_cursor)

        grid = bag_grid(frame)
        grid_left, _ = frame.screen_point(layout.grid_rows[0][0])
        grid_has_focus = self.kind != "bag_item"
        # The game may restore its mouse position after a focus change. Only
        # an explicit layer-navigation action changes the controller's focus.
        if not self.kind and Button.DPAD_RIGHT in edges:
            grid_has_focus = cursor[0] >= grid_left - (frame.bounds[3]-frame.bounds[1])*.025

        if not grid_has_focus and Button.DPAD_RIGHT in edges:
            _, row, col = self._nearest_cell(grid, cursor)
            point = grid.layout.rows[row][col]
            self._step(grid, frozenset(), False, now, grid.screen_point(point))
            return self._target(grid, point), False, 0

        if grid_has_focus:
            digit_edges = digits - self._digits_down
            enter_details = (Button.DPAD_LEFT in edges and self._nearest_cell(grid, cursor)[2] == 0)
            if layout.rows and (enter_details or len(digit_edges) == 1):
                index = 0 if enter_details else next(iter(digit_edges))-1
                if 0 <= index < len(layout.rows):
                    point = layout.rows[index][0]
                    self._step(frame, frozenset(), False, now, frame.screen_point(point), digits=digits)
                    return self._target(frame, point), False, 0
            return self._step(grid, edges, confirm, now, cursor, digits=digits, sync_cursor=sync_cursor)
        return self._step(frame, edges, confirm, now, cursor, digits=digits)

    def _step(self, frame: MenuFrame, edges: frozenset[Button], confirm: bool,
              now: float, cursor: Point, *, close: bool = False,
              digits: frozenset[int] = frozenset(), sync_cursor: bool = False) -> tuple[Point | None, bool, int]:
        rows = frame.layout.rows
        categories = frame.layout.categories
        if self.kind != frame.layout.kind:
            self.reset()
            self.kind = frame.layout.kind
            self._digits_down = digits
            if rows:
                _, self._row, self._col = self._nearest_cell(frame, cursor)
                self._cursor_anchor = cursor
        digit_edges = digits-self._digits_down
        self._digits_down = digits
        if not rows:
            self.cancel_confirm()
            return None, False, 0
        if close:
            self.cancel_confirm()
            self._scroll_target = None
            return None, False, 0
        cursor_update = None
        if self._scroll_target is not None:
            direction, prior_point, reference = self._scroll_target
            elapsed = now - self._scrolled_at
            if (frame.captured_at <= self._scrolled_at or elapsed < BAG_SCROLL_SETTLE
                    or (elapsed < BAG_SCROLL_LAYOUT_WAIT and same_layout(reference.layout, frame.layout))):
                return None, False, 0
            self._row = len(rows)-1 if direction > 0 else 0
            self._col = min(self._col, len(rows[self._row])-1)
            new_point = self._target(frame, rows[self._row][self._col])
            if new_point != prior_point:
                cursor_update = new_point
            self._scroll_target = None
        elif sync_cursor and self.kind == "bag" and cursor != self._cursor_anchor and self._pending is None:
            distance, row, col = self._nearest_cell(frame, cursor)
            # Only a mouse position on the grid replaces the controller selection.
            radius = (frame.bounds[3]-frame.bounds[1]) * .035
            if distance <= radius**2:
                self._row, self._col, self._category = row, col, None
                self._cursor_anchor = cursor
        self._row = min(self._row, len(rows)-1)
        self._col = min(self._col, len(rows[self._row])-1)
        if self._category is not None and categories:
            self._category = min(self._category, len(categories)-1)
        else:
            self._category = None
        cell = rows[self._row][self._col] if self._category is None else categories[self._category]
        if self.kind == "bag_item" and digit_edges:
            self._pending = None
            if len(digit_edges) == 1:
                number, = digit_edges
                if 1 <= number <= len(rows):
                    self._row = number-1
                    return frame.screen_point(rows[self._row][0]), False, 0
            return None, False, 0
        if self._pending is not None:
            prior, pressed_at = self._pending
            if (frame.bounds != prior.bounds or not same_layout(prior.layout, frame.layout)
                    or now-pressed_at > CONFIRM_TIMEOUT):
                self._pending = None
            elif frame.captured_at > pressed_at:
                self._pending = None
                self._clicked_at = now
                return self._target(frame, cell), True, 0
            else:
                return None, False, 0
        if frame.captured_at <= self._clicked_at or now-self._clicked_at < .28:
            return None, False, 0
        for button in (() if self.kind == "dialog_continue" else DIRECTIONS):
            if button in edges:
                dr, dc = DIRECTIONS[button]
                if self._category is not None:
                    if dc < 0:
                        self._category = None
                        return self._target(frame, rows[self._row][self._col]), False, 0
                    self._category = max(0, min(len(categories)-1, self._category+dr))
                    return self._target(frame, categories[self._category]), False, 0
                next_row = self._row+dr
                if self.kind == "bag" and not 0 <= next_row < len(rows):
                    self._scrolled_at = now
                    target = self._target(frame, cell)
                    self._scroll_target = (dr, target, frame)
                    return target, False, -dr
                if dc > 0 and self._col == len(rows[self._row])-1 and categories:
                    self._category = min(
                        range(len(categories)), key=lambda index: abs(categories[index][1]-cell[1]),
                    )
                    return self._target(frame, categories[self._category]), False, 0
                self._row = max(0, min(len(rows)-1, next_row))
                self._col = max(0, min(len(rows[self._row])-1, self._col+dc))
                return self._target(frame, rows[self._row][self._col]), False, 0
        if confirm and frame.captured_at > self._scrolled_at and now-self._scrolled_at >= BAG_SCROLL_SETTLE:
            self._pending = (frame, now)
        return cursor_update, False, 0
