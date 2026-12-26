"""Privacy-safe, bounded, opt-in input event tracer for remote troubleshooting.

- Default OFF: zero hot-path overhead when disabled.
- Records ONLY PetitPad's own mapped controller inputs, filter decisions, and
  synthetic SendInput outputs. NEVER records physical keyboard text, passwords,
  chat content, file paths, or device serial numbers.
"""
from __future__ import annotations

from collections import deque
import threading
import time

from . import __version__
from .feedback_diag import sanitize_diag_text

MAX_TRACE_ENTRIES = 400
_TRACKED_BINDING_KEYS = (
    "chat",
    "confirm_click",
    "interact",
    "vault",
    "use_tool",
    "show_mouse",
)


class InputTracer:
    """Thread-safe ring buffer recording PetitPad's input-to-SendInput pipeline."""

    def __init__(self, maxlen: int = MAX_TRACE_ENTRIES) -> None:
        self._lock = threading.Lock()
        self._enabled = False
        self._entries: deque[dict] = deque(maxlen=max(32, int(maxlen)))
        self._trigger_entries = deque(maxlen=self._entries.maxlen)
        self._trigger_sig = None
        self._last_sig: tuple | None = None
        self._stats = {
            "total_records": 0,
            "enter_events": 0,
            "mouse_left_tap_events": 0,
            "mouse_left_hold_events": 0,
            "confirm_suppressed": 0,
            "confirm_allowed": 0,
        }

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> bool:
        with self._lock:
            self._enabled = bool(enabled)
            if self._enabled:
                self._last_sig = None
            return self._enabled

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._trigger_entries.clear()
            self._trigger_sig = None
            self._last_sig = None
            for k in self._stats:
                self._stats[k] = 0

    def record_trigger(self, event, device, sample, engine, sink, preset):
        """Bounded trigger decisions, including releases outside normal mapping frames."""
        backend = getattr(device, "transport", "")
        session = getattr(device, "session_key", "")[:8]
        raw = lt = rt = None
        if sample is not None:
            lt, rt = round(sample.left_trigger, 5), round(sample.right_trigger, 5)
            if backend == "winmm":
                raw = (sample.winmm_axes or {}).get("raw", {}).get("Z")
            elif sample.kind.value == "switch":
                raw = int(bool(lt))
            else:
                raw = round(sample.left_trigger * 255)
        data = dict(event=event, session=session, backend=backend, preset=preset,
                    policy=engine.trigger_policy, rawLT=raw, lt=lt, rt=rt,
                    fresh=engine.report_fresh if sample is not None else None,
                    lowFrames=engine._l2_low_frames,
                    lowMs=round(engine._low_age[0]*1000, 1) if engine._l2_low_frames else 0,
                    ltDown=engine._l2_down, mouseLeft=bool(getattr(sink, "_left", False)),
                    reason=getattr(sink, "release_reason", "") if event == "release"
                    else getattr(sink, "last_left_up", ""))
        with self._lock:
            if self._enabled and (event != "frame" or data != self._trigger_sig):
                self._trigger_sig = data
                self._trigger_entries.append(dict(data, monotonic=round(time.monotonic(), 5)))

    def record_frame(
        self,
        *,
        controller: str,
        protocol: str,
        raw_buttons: list[str],
        lt: float,
        rt: float,
        effective_bindings: dict[str, str],
        held_actions: list[str],
        tapped_before: list[str],
        tapped_after: list[str],
        mouse_mode: bool,
        cursor_visible: bool,
        menu_consuming: bool,
        build_mode: bool,
        foreground: bool,
        confirm_status: str,
        enter_queued: bool,
        outputs: list[str],
        send_ok: bool,
        last_error: int,
        mutex_owner: bool,
        other_instances: int,
    ) -> None:
        """Append one non-redundant trace frame if tracing is enabled."""
        if not self._enabled:
            return

        lt_r = round(float(lt), 2)
        rt_r = round(float(rt), 2)
        non_move_outputs = [ev for ev in outputs if not ev.startswith("MOUSE_MOVE")]
        enter_sent = "KEY_DOWN ENTER" in non_move_outputs
        mouse_left_sent = any("MOUSE_LEFT" in ev for ev in non_move_outputs)

        # Avoid flooding the ring buffer with identical idle frames at 120 Hz.
        sig = (
            tuple(raw_buttons),
            lt_r >= 0.15,
            rt_r >= 0.15,
            tuple(held_actions),
            tuple(tapped_before),
            tuple(tapped_after),
            mouse_mode,
            cursor_visible,
            menu_consuming,
            build_mode,
            foreground,
            confirm_status,
            enter_sent,
            tuple(non_move_outputs),
            send_ok,
        )
        is_idle = (
            not raw_buttons
            and lt_r < 0.15
            and rt_r < 0.15
            and not held_actions
            and not tapped_before
            and not tapped_after
            and not non_move_outputs
            and not enter_sent
            and confirm_status == "none"
        )
        now_wall = time.time()
        ms = int((now_wall % 1.0) * 1000)
        ts_str = f"{time.strftime('%H:%M:%S', time.localtime(now_wall))}.{ms:03d}"

        compact_bindings = {
            k: str(effective_bindings.get(k, ""))
            for k in _TRACKED_BINDING_KEYS
        }
        entry = {
            "ts": ts_str,
            "controller": sanitize_diag_text(controller or "未知手柄"),
            "protocol": sanitize_diag_text(protocol or "unknown"),
            "rawButtons": list(raw_buttons),
            "lt": lt_r,
            "rt": rt_r,
            "bindings": compact_bindings,
            "held": list(held_actions),
            "tappedBefore": list(tapped_before),
            "tappedAfter": list(tapped_after),
            "mouseMode": bool(mouse_mode),
            "cursorVisible": bool(cursor_visible),
            "menu": bool(menu_consuming),
            "buildMode": bool(build_mode),
            "foreground": bool(foreground),
            "confirmStatus": str(confirm_status),
            "enterQueued": bool(enter_queued),
            "enterSent": bool(enter_sent),
            "mouseLeftSent": bool(mouse_left_sent),
            "outputs": non_move_outputs,
            "sendOk": bool(send_ok),
            "lastError": int(last_error or 0),
            "mutexOwner": bool(mutex_owner),
            "otherInstances": int(other_instances),
        }

        with self._lock:
            if not self._enabled:
                return
            if is_idle and self._last_sig == sig:
                return
            if not non_move_outputs and not tapped_before and not tapped_after and self._last_sig == sig:
                return
            self._last_sig = sig
            self._entries.append(entry)
            self._stats["total_records"] += 1
            if enter_sent:
                self._stats["enter_events"] += 1
            if "MOUSE_LEFT_DOWN" in non_move_outputs:
                if "use_tool" in held_actions:
                    self._stats["mouse_left_hold_events"] += 1
                else:
                    self._stats["mouse_left_tap_events"] += 1
            if confirm_status.startswith("suppressed"):
                self._stats["confirm_suppressed"] += 1
            elif confirm_status.startswith("allowed") or confirm_status.startswith("bypassed"):
                self._stats["confirm_allowed"] += 1

    def format_entry_lines(self, e: dict) -> list[str]:
        ts = e["ts"]
        btns = ", ".join(e["rawButtons"]) if e["rawButtons"] else "NONE"
        ctx = (
            "menu" if e["menu"]
            else "mouse_mode" if e["mouseMode"]
            else "build" if e["buildMode"]
            else "gameplay"
        )
        outs = ", ".join(e["outputs"]) if e["outputs"] else "NONE"
        return [
            f"[{ts}] INPUT {e['controller']} ({e['protocol']}): {btns} | LT={e['lt']:.2f} RT={e['rt']:.2f}",
            f"[{ts}] ACTION held=[{', '.join(e['held'])}] tapped_before=[{', '.join(e['tappedBefore'])}] tapped_after=[{', '.join(e['tappedAfter'])}]",
            f"[{ts}] CONTEXT {ctx}, fg={str(e['foreground']).lower()}, cursorVisible={str(e['cursorVisible']).lower()}, mouseMode={str(e['mouseMode']).lower()}, menu={str(e['menu']).lower()}",
            f"[{ts}] FILTER confirm_click={e['confirmStatus']}",
            f"[{ts}] OUTPUT {outs} (ok={str(e['sendOk']).lower()}, err={e['lastError']})",
            f"[{ts}] ENTER {str(e['enterSent']).lower()} | MOUSE_LEFT {str(e['mouseLeftSent']).lower()}",
        ]

    def snapshot(
        self,
        *,
        build_id: str = "",
        config: dict | None = None,
        bindings: dict | None = None,
        mutex_owner: bool = True,
        other_instances: int = 0,
    ) -> dict:
        with self._lock:
            entries = list(self._entries)
            triggers = list(self._trigger_entries)
            stats = dict(self._stats)
            enabled = self._enabled

        cfg = config or {}
        bnd = bindings or {}
        # Derive high-level diagnostic conclusion (A/B/C/D/E)
        if other_instances > 0 or not mutex_owner:
            verdict = "D. 检测到多个 PetitPad 实例同时运行，可能导致重复输入或旧版本残留映射"
        elif stats["enter_events"] > 0:
            verdict = "A. 追踪期间 PetitPad 实际生成或排队了 Enter 事件（请核对下方 ACTION 与绑定）"
        elif stats["mouse_left_tap_events"] > 0:
            verdict = "B. 追踪期间 PetitPad 发送了非工具按住的鼠标左键点击（confirm_click / 菜单点击）"
        elif stats["total_records"] > 0:
            verdict = "C. 追踪期间 PetitPad 仅发送了正常的 F/Space 或工具输入，未发送 Enter 或多余左键（若仍唤出聊天，请排查外部映射软件如 Steam Input 或游戏内自身输入处理）"
        else:
            verdict = "尚未记录到手柄输入事件（请开启追踪后在游戏中按 A / RT 复现问题）"

        header = [
            f"=== PetitPad V{__version__} 输入映射追踪诊断报告 ===",
            f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')} | 构建: {sanitize_diag_text(build_id or 'unknown')}",
            f"实例状态: 映射互斥锁={'已持有' if mutex_owner else '未持有'} | 其他 PetitPad 实例={other_instances}",
            f"关键开关: suppress_click_while_tool={cfg.get('suppress_click_while_tool')} | allow_cursor_visible_a_click={cfg.get('allow_cursor_visible_a_click')} | menu_navigation={cfg.get('menu_navigation')}",
            f"关键绑定: chat={bnd.get('chat', '')!r} | confirm_click={bnd.get('confirm_click', '')!r} | interact={bnd.get('interact', '')!r} | vault={bnd.get('vault', '')!r} | use_tool={bnd.get('use_tool', '')!r}",
            f"统计: 记录={stats['total_records']} | Enter={stats['enter_events']} | 左键点击={stats['mouse_left_tap_events']} | 工具按住左键={stats['mouse_left_hold_events']} | 拦截confirm={stats['confirm_suppressed']} | 放行confirm={stats['confirm_allowed']}",
            f"初步判断: {verdict}",
            "",
            "[事件时间线（最近 80 条，不含任何物理键盘文本/路径/序列号）]",
        ]
        lines = list(header)
        if triggers:
            lines.append("扳机与设备事件（单调时间，匿名会话）")
            lines.extend(str(item) for item in triggers[-80:])
        for item in entries[-80:]:
            lines.extend(self.format_entry_lines(item))

        return {
            "enabled": enabled,
            "stats": stats,
            "verdict": verdict,
            "mutexOwner": bool(mutex_owner),
            "otherInstances": int(other_instances),
            "entries": entries[-80:],
            "triggerEvents": triggers,
            "reportText": sanitize_diag_text("\n".join(lines)),
        }
