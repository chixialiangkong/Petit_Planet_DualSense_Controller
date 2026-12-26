"""Device-only rendering, after action gates. Times in seconds, frequencies in Hz."""
from dataclasses import replace

# Left HF/LF, right HF/LF, end/start ratio, levels. Windows Nintendo HID only.
SWITCH_CUES = {
    "SlowWalk": (230, 105, 250, 115, .90, .76, .74),
    "Walk": (260, 120, 286, 135, .85, .90, .88),
    "Run": (310, 142, 360, 154, .77, 1., .96),
    "JumpTakeoff": (195, 90, 260, 110, 1.65, .86, 1.),
    "Landing": (238, 98, 284, 125, .64, 1., .72),
    "TreeChop": (252, 109, 312, 156, .63, 1., .85),
    "MiningHit": (422, 173, 550, 206, .78, .85, 1.),
    "FishingCast": (210, 102, 290, 130, 1.48, .85, 1.),
    "FishingBite": (376, 155, 460, 186, .82, 1., 1.),
    "FishingPull": (238, 124, 332, 155, 1.28, 1., .88),
    "ItemPickup": (366, 180, 462, 190, 1.16, .72, .88),
}
SWITCH_DEFAULT = (280, 140, 340, 170, 1., 1., 1.)
# XInput speed balance. Keep calibrated/vendor/manual profiles outside this map.
ERM = {"Landing": (1., .69), "TreeChop": (1., .81), "MiningHit": (.75, 1.),
       "FishingCast": (.78, 1.), "FishingBite": (1., 1.), "FishingPull": (1., .82),
       "JumpTakeoff": (.8, 1.), "ItemPickup": (.70, .91)}


def switch_output(out, voice):
    if not voice or voice.manual or not (out.left or out.right):
        return out
    effect = voice.effect
    hf, lf, hr, lr, end, left, right = SWITCH_CUES.get(effect["id"], SWITCH_DEFAULT)
    duration = max(1, 48 * effect["ms"] / effect["repeats"])
    phase = ((voice.position - 480) % duration) / duration
    ratio = 1. + (end - 1.) * phase
    # 合法弱事件经过动作倍率和多级缩放后可能低于初代 Pro 编码下限。
    # 仅对被门控接受的离散动作做有限补偿；零值、停止、取消绝不补偿。
    def lift(value):
        return .012 + .25 * value if 0. < value < .015 else value
    return replace(out, left=lift(out.left * left), right=lift(out.right * right),
                   cue=effect["id"], switch_hz=tuple(round(x * ratio) for x in (hf, lf, hr, lr)))


def xbox_output(out, voice, cfg, boost):
    key = voice.effect["id"] if voice and not voice.manual else ""
    l, r = ERM.get(key, (1., 1.))
    start = cfg["xinputStart"]
    def channel(level):
        # A real short pulse may not clear the ERM converter dead zone.
        return .015 if key and .005 <= level < .015 else level

    return replace(out, left=channel(out.left * l), right=channel(out.right * r),
                   xinput_start=start, xinput_boost=boost,
                   right_start=cfg["xinputRight"] if cfg["xinputSeparate"] else start,
                   cue=key)


class SwitchWindow:
    """Coalesce one native report window without dropping valid short peaks.

    A short pulse must survive a ~30 ms send window even when the mixer has
    already returned to zero. Only an explicit cancel (stop/menu/focus/device
    switch) or its short validity budget may discard a pending peak.
    """
    SHORT_PULSE_BUDGET = .05

    def __init__(self):
        self.pending = None       # (state, deadline, generation)

    def cancel(self):
        """Discard the whole queued peak (stop / emergency / device change)."""
        self.pending = None

    def cancel_sides(self, *, left: bool = True, right: bool = True):
        """Drop only the disabled motor(s) from an already queued peak.

        A single grip being switched off must not replay that grip from the
        coalescing window while the other grip is still allowed to finish.
        """
        peak = self.pending
        if peak is None or (left and right):
            if left and right:
                self.pending = None
            return
        state = replace(peak[0],
                        left=peak[0].left if left else 0.,
                        right=peak[0].right if right else 0.)
        self.pending = (state, peak[1], peak[2]) if (state.left or state.right) else None

    def select(self, state, remaining, now=None, generation=None, cancel=False):
        import time as _time
        now = _time.perf_counter() if now is None else now
        if cancel:
            self.cancel()
            return state
        peak = self.pending
        if peak is not None and (now > peak[1] or
                                 (generation is not None and peak[2] != generation)):
            self.pending = None
            peak = None
        if state.left or state.right:
            if peak and peak[0].cue and peak[0].cue == state.cue:
                state = replace(state,
                                left=max(peak[0].left, state.left) if state.left else 0.,
                                right=max(peak[0].right, state.right) if state.right else 0.)
            if remaining > 0:
                self.pending = (state, now + self.SHORT_PULSE_BUDGET, generation)
                return None
            self.pending = None
            return state
        # 动作自然结束：窗口内仍保留合法短脉冲，窗口到期后只补一次峰值。
        if peak is not None and remaining > 0:
            return None
        if peak is not None:
            self.pending = None
            return peak[0]
        return state
