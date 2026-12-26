"""V2.0.4 热路径微基准：确认修复未引入阻塞或显著退化。

不向真实游戏/桌面发送输入：所有 SendInput 调用被替换为无操作桩。
"""
from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gamepad import sink as sm
from gamepad.daemon import Daemon, Hub
from gamepad.devices import Device, XInputBackend
from gamepad.model import Kind, Reading


def bench_apply_actions(iterations: int = 5000) -> dict:
    sink = sm.InputSink()
    sink._is_target_foreground = lambda _ts: True
    sink._wheel = lambda _d: True
    call = dict(move_x=0.5, move_y=0.0, look_x=2.0, look_y=1.0,
                held_actions=frozenset({"wheel_down"}), tapped_actions=frozenset())
    samples = []
    with mock.patch.object(sm.USER32, "SendInput", lambda n, p, cb: 1):
        for i in range(iterations):
            t0 = time.perf_counter()
            sink.apply_actions(now=100.0 + i * (1 / 120), dt=1 / 120, **call)
            samples.append((time.perf_counter() - t0) * 1000)
    samples.sort()
    return {
        "iterations": iterations,
        "median_ms": round(statistics.median(samples), 4),
        "p95_ms": round(samples[int(len(samples) * 0.95)], 4),
        "max_ms": round(samples[-1], 4),
    }


def bench_device_activity(iterations: int = 20000) -> dict:
    d = Daemon(Hub())
    dev = Device(index=0, kind=Kind.XBOX, name="p", transport="xinput")
    d.devices = [dev]
    samples = []
    for i in range(iterations):
        t0 = time.perf_counter()
        d._device_activity_score(dev)
        samples.append((time.perf_counter() - t0) * 1000)
    samples.sort()
    return {
        "iterations": iterations,
        "median_ms": round(statistics.median(samples), 6),
        "p95_ms": round(samples[int(len(samples) * 0.95)], 6),
    }


def main():
    print("=== V2.0.4 热路径微基准（桩 SendInput，不向游戏发送输入）===")
    print("apply_actions(含滚轮加速状态机):", bench_apply_actions())
    print("device_activity_score:", bench_device_activity())


if __name__ == "__main__":
    main()
