"""Filter mapped actions and prepare the inputs to send for one frame."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from .engine import Command
    from .touchpad import TouchpadEvent


# P2-2：A 键的「确认点击」延迟窗口（秒）。玩家先按 A、随后才按下 RT（使用工具）
# 时，点击已在 A 按下帧发出，抑制来不及。把点击推迟一小段时间再提交，窗口内
# 若 RT 进入 held 就追溯性取消。60ms 约 7 帧@120Hz，覆盖常见的先后按节奏，
# 又不会让菜单确认有可感知的迟滞。
CLICK_SUPPRESS_WINDOW = 0.06

# 这些动作生效时，A 附带的「确认点击」鼠标左键必须让位：
# - use_tool(RT)：左键就是使用工具，点击会与工具使用重复 / 打架；
# - interact(A 的 F)：配肥、收获肥料等交互由 F 完成，多余的左键会被游戏
#   优先判成「使用工具」，把 F 交互挤掉。
CLICK_BLOCK_ACTIONS = frozenset({"use_tool", "interact"})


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

    - 提交时 RT(use_tool) 或 F 交互(interact) 已生效 → 整批追溯性取消；
    - 窗口走完 → 逐帧放行，每记仍是完整 down→up；
    - 关掉开关或 bypass=True（截屏菜单导航激活等场景）→ 完全透传：既不延迟
      也不取消，**已挂起的点击必须放行，不能被丢弃**（否则玩家那一次
      「确认」凭空消失）。

    菜单确认在 daemon 的 _route_menu_input 里先于本抑制器处理，因此这里把
    游戏世界里的 A 点击清掉不会误伤背包 / 对话框的鼠标确认。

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

        # 先处理挂起队列：窗口内 RT 或 F 交互生效才取消，其余情况一律放行。
        if self._pending:
            if held & CLICK_BLOCK_ACTIONS:
                self.reset()
            elif (not suppress or bypass
                    or now - self._pending[-1] >= CLICK_SUPPRESS_WINDOW):
                result.add("confirm_click")
                self._pending.pop(0)

        if bypass or not suppress:
            return result

        if held & CLICK_BLOCK_ACTIONS:
            # RT 或 F 交互已生效：同步丢弃本次点击（覆盖「先按 RT / 先交互」）。
            result.discard("confirm_click")
            return result

        if "confirm_click" in tapped:
            # 工具与交互都未生效：挂起，等一个短窗口看玩家是否会补按 RT。新点按刷新窗口
            # 末位时间戳（整批顺延），保证最后一次点按后仍有完整窗口等待 RT。
            result.discard("confirm_click")
            if len(self._pending) >= self.MAX_PENDING:
                self._pending.pop(0)
            self._pending.append(now)
        return result


@dataclass
class _Press:
    down: float
    up: float | None = None
    ready: float | None = None
    sent: float | None = None
    moved_during: bool = False


class DeferredHolds:
    """Keep both edges and relative ordering of gameplay holds while checking dialogue."""

    def __init__(self):
        self.queues: dict[str, list[_Press]] = {}
        self._last_release: dict[str, tuple[float, float]] = {}
        self._group_last_release: tuple[float, float] | None = None

    def clear(self):
        self.queues.clear()
        self._last_release.clear()
        self._group_last_release = None

    @staticmethod
    def _window_end(prior: tuple[float, float]) -> float:
        phys_up, sent_up = prior
        debt = max(0.0, sent_up - phys_up)
        return sent_up + 2.0 * debt

    @staticmethod
    def _min_ready_for(down: float, prior: tuple[float, float]) -> float:
        """Monotonic catch-up schedule preserving release gaps without time inversions.

        - While ``down <= sent_up`` (pressed before the delayed release finished),
          keep the full physical gap ``down - phys_up``.
        - For ``sent_up < down < sent_up + 2 * debt``, advance at 0.5x slope so a
          later physical press never executes earlier than an earlier one and
          smoothly catches back up to real time with zero residual delay at
          ``sent_up + 2 * debt``.
        """
        phys_up, sent_up = prior
        debt = sent_up - phys_up
        if debt <= 1e-9:
            return down
        if down <= sent_up + 1e-9:
            return down + debt
        if down < sent_up + 2.0 * debt:
            return (sent_up + debt) + 0.5 * (down - sent_up)
        return down

    def _prune_releases(self, now: float) -> None:
        for action, prior in list(self._last_release.items()):
            if now >= self._window_end(prior) - 1e-9:
                del self._last_release[action]
        if self._group_last_release is not None and now >= self._window_end(self._group_last_release) - 1e-9:
            self._group_last_release = None

    def has_active_window(self, now: float) -> bool:
        """True while delayed holds are playing or within their monotonic tail window."""
        if self.queues:
            return True
        self._prune_releases(now)
        return self._group_last_release is not None or bool(self._last_release)

    def has_live_playback(self) -> bool:
        return any(p.sent is not None for q in self.queues.values() for p in q)

    def tool_timing(self, now):
        queue = self.queues.get("use_tool")
        if not queue or queue[0].sent is None:
            return None
        press = queue[0]
        return now - press.down, None if press.up is None else now - press.up

    def step(self, now, held, capture, waiting, *, moving: bool = False):
        self._prune_releases(now)
        for action in capture:
            self.queues.setdefault(action, [])
        for action, queue in list(self.queues.items()):
            down = action in held
            held.discard(action)
            if down and (not queue or queue[-1].up is not None):
                if len(queue) < 32:
                    queue.append(_Press(now, moved_during=moving))
            elif down and queue and queue[-1].up is None:
                if moving:
                    queue[-1].moved_during = True
            elif not down and queue and queue[-1].up is None:
                queue[-1].up = now

            if not queue:
                del self.queues[action]

        if not waiting:
            # Give every edge in the unresolved group ONE unified time origin.
            # Preserve both same-action gaps (even after a queue empties) and
            # cross-action separation (e.g. A released before RT).
            pending = [p for q in self.queues.values() for p in q if p.ready is None]
            if pending:
                shift = max(0.0, now - min(p.down for p in pending))
                for queue in self.queues.values():
                    for press in queue:
                        if press.ready is not None:
                            eff_shift = (press.sent - press.down) if press.sent is not None else (press.ready - press.down)
                            shift = max(shift, eff_shift)
                for action, queue in self.queues.items():
                    action_prior = self._last_release.get(action)
                    for press in queue:
                        if press.ready is not None:
                            continue
                        for prior in (action_prior, self._group_last_release):
                            if prior is not None:
                                target = self._min_ready_for(press.down, prior)
                                shift = max(shift, target - press.down)
                for press in pending:
                    press.ready = press.down + shift

        for action, queue in list(self.queues.items()):
            # Avoid re-triggering an already-released stationary A press on top
            # of newly started movement (which cannot be delayed).
            if not waiting and moving and action in ("interact", "vault"):
                while queue and queue[0].up is not None and not queue[0].moved_during:
                    stale = queue.pop(0)
                    if stale.sent is not None:
                        self._last_release[action] = (stale.up, now)
                        if self._group_last_release is None or now >= self._group_last_release[1]:
                            self._group_last_release = (stale.up, now)
                if not queue:
                    del self.queues[action]
                    continue
            press = queue[0]
            if press.ready is None or press.ready > now + 1e-7:
                continue
            if press.sent is None:
                press.sent = now
            elif press.up is not None and now - press.sent + 1e-7 >= press.up - press.down:
                queue.pop(0)
                self._last_release[action] = (press.up, now)
                if self._group_last_release is None or now >= self._group_last_release[1]:
                    self._group_last_release = (press.up, now)
                if queue and queue[0].ready is not None:
                    queue[0].ready = max(queue[0].ready, now + queue[0].down - press.up)
                if not queue:
                    del self.queues[action]
                # Even adjacent taps need a full release frame.
                continue
            held.add(action)


class FrameInput(TypedDict):
    move_x: float
    move_y: float
    look_x: float
    look_y: float
    held_actions: set[str]
    tapped_actions: frozenset[str]
    touch_mouse_dx: float
    touch_mouse_dy: float
    touch_left_tap: bool
    touch_right_tap: bool
    hold_alt_override: bool
    allow_any_window: bool


def plan_frame_input(
    cmd: Command,
    touchpad: TouchpadEvent,
    held: set[str],
    tapped: set[str],
    swipes: Mapping[str, str],
    *,
    menu_consuming: bool,
    menu_click: bool,
    hold_alt: bool,
    allow_any_window: bool,
) -> FrameInput:
    swipe_target = swipes.get(touchpad.swipe, "") if touchpad.swipe and not menu_consuming else ""
    if swipe_target:
        tapped = tapped | {swipe_target}

    return FrameInput(
        move_x=0 if menu_consuming else cmd.move_x,
        move_y=0 if menu_consuming else cmd.move_y,
        look_x=0 if menu_consuming else cmd.look_x,
        look_y=0 if menu_consuming else cmd.look_y,
        held_actions=held,
        tapped_actions=frozenset(tapped),
        touch_mouse_dx=0 if menu_consuming else touchpad.mouse_dx,
        touch_mouse_dy=0 if menu_consuming else touchpad.mouse_dy,
        touch_left_tap=menu_click or (not menu_consuming and touchpad.mouse_left_tap),
        touch_right_tap=not menu_consuming and touchpad.mouse_right_tap,
        hold_alt_override=hold_alt,
        allow_any_window=not menu_consuming and allow_any_window,
    )
