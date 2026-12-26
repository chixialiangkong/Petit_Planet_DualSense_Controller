"""低开销、隐私安全的内存环形缓冲区诊断记录与一键导出。

设计约束：
- 运行时只在内存固定上限环形缓冲区（deque）中 O(1) 追加，严禁每帧同步写盘或无限增长；
- 仅在断连、持续超时或自动恢复时触发节流异步落盘（受大小上限保护），以及用户显式点击
  「一键导出诊断日志」时生成脱敏报告；
- 不含隐私：不写入设备序列号、完整文件路径、账号信息、实体键盘输入内容或聊天内容。
"""
from __future__ import annotations

from collections import deque
import os
import platform
import tempfile
import threading
import time
from pathlib import Path

from . import __version__
from .betop_kunpeng20 import infer_kunpeng20_connection, is_betop_kunpeng20
from .feedback_diag import sanitize_diag_text

MAX_ASYNC_LOG_BYTES = 256 * 1024
ASYNC_DUMP_COOLDOWN_SEC = 5.0


def _safe(value, default=""):
    if isinstance(value, dict):
        value = {k: value[k] for k in ("ok", "attempts", "at") if k in value}
    text = str(default if value is None else value)
    return sanitize_diag_text(text.replace("\n", " ").replace("\r", " "))


def _percentiles_ms(samples) -> dict:
    vals = sorted(float(x) for x in samples if x is not None and x >= 0.0)
    if not vals:
        return {"count": 0, "p50": None, "p95": None, "p99": None, "max": None, "avg": None}
    n = len(vals)
    return {
        "count": n,
        "p50": round(vals[n // 2], 3),
        "p95": round(vals[min(n - 1, int(n * 0.95))], 3),
        "p99": round(vals[min(n - 1, int(n * 0.99))], 3),
        "max": round(vals[-1], 3),
        "avg": round(sum(vals) / n, 3),
    }


def default_diag_log_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "PetitPad"
    return base / "diagnostics-events.log"


class DiagnosticRingBuffer:
    """固定上限内存环形诊断缓冲 + 故障/恢复异步节流落盘。"""

    def __init__(self, *, log_path: Path | None = None) -> None:
        self._lock = threading.Lock()
        self.log_path = log_path
        self.input_intervals_ms: deque[float] = deque(maxlen=600)
        self.scan_ms: deque[float] = deque(maxlen=64)
        self.events: deque[dict] = deque(maxlen=256)
        self.device_switches: deque[dict] = deque(maxlen=64)
        self.lifecycle_events: deque[dict] = deque(maxlen=64)
        self._last_input_ts: float = 0.0
        self.read_gaps: int = 0
        self.auto_recoveries: int = 0
        self.auto_recovery_failures: int = 0
        self.service_restarts: int = 0
        self.last_disconnect_reason: str = ""
        self.last_recovery_result: str = ""
        self.recovery_state: str = "normal"
        self.foreground_changes: int = 0
        self._last_fg: bool | None = None
        self._last_dump_at: float = 0.0
        self._dump_in_flight: bool = False
        self.async_dumps: int = 0

    def record_input_tick(self, now: float | None = None) -> None:
        ts = time.perf_counter() if now is None else float(now)
        prev = self._last_input_ts
        self._last_input_ts = ts
        if prev > 0.0 and ts > prev:
            dt_ms = (ts - prev) * 1000.0
            if dt_ms < 5000.0:
                self.input_intervals_ms.append(dt_ms)

    def record_scan_duration(self, duration_ms: float) -> None:
        if duration_ms >= 0.0:
            self.scan_ms.append(float(duration_ms))

    def note_foreground(self, fg: bool) -> None:
        cur = bool(fg)
        if self._last_fg is None:
            self._last_fg = cur
            return
        if cur != self._last_fg:
            self._last_fg = cur
            self.foreground_changes += 1
            self.record_event("foreground_change", f"foreground={cur}")

    def record_event(self, kind: str, detail: str = "", *, generation: int = 0, slot: int | None = None) -> None:
        entry = {
            "at": time.strftime("%H:%M:%S"),
            "mono": round(time.monotonic(), 3),
            "kind": str(kind),
            "detail": _safe(detail),
            "generation": int(generation),
            "slot": slot,
        }
        with self._lock:
            self.events.append(entry)

    def record_device_switch(self, prev_desc: str, next_desc: str, reason: str = "") -> None:
        entry = {
            "at": time.strftime("%H:%M:%S"),
            "from": _safe(prev_desc, "无"),
            "to": _safe(next_desc, "无"),
            "reason": _safe(reason),
        }
        with self._lock:
            self.device_switches.append(entry)
        self.record_event("device_switch", f"{entry['from']} -> {entry['to']} ({entry['reason']})")

    def record_lifecycle(self, kind: str, detail: str = "") -> None:
        entry = {
            "at": time.strftime("%H:%M:%S"),
            "kind": _safe(kind),
            "detail": _safe(detail),
        }
        with self._lock:
            self.lifecycle_events.append(entry)
        self.record_event(f"lifecycle:{entry['kind']}", entry["detail"])

    def set_recovery_state(self, state: str, detail: str = "", *, generation: int = 0, slot: int | None = None) -> None:
        prev = self.recovery_state
        self.recovery_state = str(state)
        if prev != self.recovery_state or detail:
            self.record_event(f"recovery:{self.recovery_state}", detail, generation=generation, slot=slot)

    def snapshot(self) -> dict:
        with self._lock:
            in_stats = _percentiles_ms(self.input_intervals_ms)
            scan_stats = _percentiles_ms(self.scan_ms)
            recent = list(self.events)[-32:]
            switches = list(self.device_switches)[-16:]
            lifecycle = list(self.lifecycle_events)[-16:]
        hz = round(1000.0 / in_stats["avg"], 1) if in_stats["avg"] and in_stats["avg"] > 0 else 0.0
        return {
            "version": __version__,
            "input_hz": hz,
            "input_interval_ms": in_stats,
            "scan_ms": scan_stats,
            "read_gaps": self.read_gaps,
            "auto_recoveries": self.auto_recoveries,
            "auto_recovery_failures": self.auto_recovery_failures,
            "service_restarts": self.service_restarts,
            "last_disconnect_reason": self.last_disconnect_reason,
            "last_recovery_result": self.last_recovery_result,
            "recovery_state": self.recovery_state,
            "foreground_changes": self.foreground_changes,
            "async_dumps": self.async_dumps,
            "log_path": str(self.log_path or default_diag_log_path()),
            "recent_events": recent,
            "device_switches": switches,
            "lifecycle_events": lifecycle,
        }

    def schedule_async_dump(self, hub_snapshot: dict, feedback_state: dict | None, reason: str) -> bool:
        """在断连、持续超时或自动恢复时异步落盘，绝不阻塞主循环且带节流与体积上限。"""
        now = time.monotonic()
        with self._lock:
            if self._dump_in_flight or (now - self._last_dump_at) < ASYNC_DUMP_COOLDOWN_SEC:
                return False
            self._dump_in_flight = True
            self._last_dump_at = now
        target = self.log_path or default_diag_log_path()
        snap_copy = dict(hub_snapshot)
        fb_copy = dict(feedback_state) if isinstance(feedback_state, dict) else {}
        reason_safe = _safe(reason)

        def _worker() -> None:
            try:
                text = build_diagnostic_text(snap_copy, fb_copy)
                block = f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] TRIGGER={reason_safe}\n{text}\n"
                target.parent.mkdir(parents=True, exist_ok=True)
                encoded = block.encode("utf-8")
                if target.is_file() and target.stat().st_size + len(encoded) > MAX_ASYNC_LOG_BYTES:
                    # 保留后半段避免日志文件无限增长
                    old = target.read_bytes()[-(MAX_ASYNC_LOG_BYTES // 2):]
                    target.write_bytes(old + encoded)
                else:
                    with target.open("ab") as fh:
                        fh.write(encoded)
                with self._lock:
                    self.async_dumps += 1
            except OSError:
                pass
            finally:
                with self._lock:
                    self._dump_in_flight = False

        threading.Thread(target=_worker, name="petitpad-diag-dump", daemon=True).start()
        return True


def _device_confidence(dev: dict) -> tuple[str, str]:
    """优先采用设备识别层产出的统一三模结果，禁止二次用空路径重推导致跨模块口径冲突。"""
    unified_mode = str(dev.get("connection_mode") or "").strip()
    unified_conf = str(dev.get("connection_confidence") or "").strip()
    if unified_mode and unified_conf:
        label = str(dev.get("connection_label") or unified_mode)
        return f"{unified_mode} ({label})", unified_conf
    vid_s = str(dev.get("usb_id") or "")
    vid = pid = 0
    if ":" in vid_s:
        parts = vid_s.split(":", 1)
        try:
            vid = int(parts[0], 16)
            pid = int(parts[1], 16)
        except ValueError:
            vid = pid = 0
    name = str(dev.get("name") or "")
    transport = str(dev.get("transport") or "")
    conn = str(dev.get("connection") or transport or "未知")
    if is_betop_kunpeng20(vid, pid, name):
        mode, conf = infer_kunpeng20_connection(vid, pid, "", name, transport)
        return mode, conf
    if vid and pid:
        return conn, "high"
    if name and "通用" not in name and "xbox 360" not in name.lower():
        return conn, "medium"
    return conn, "generic"


def build_diagnostic_text(hub_snapshot: dict, feedback_state: dict | None = None) -> str:
    """把当前状态快照与环形缓冲区遥测拼成可复制/可下载的安全诊断文本。"""
    fb = feedback_state or {}
    dev = hub_snapshot.get("device") or {}
    ring = hub_snapshot.get("diagnostics") or {}
    xi = hub_snapshot.get("xinput_diag") or {}
    look = hub_snapshot.get("look_stats") or {}
    conn_mode, confidence = _device_confidence(dev)

    lines: list[str] = []
    add = lines.append

    add("=== PetitPad 诊断报告 ===")
    add(f"生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    add(f"程序版本: {_safe(ring.get('version'), __version__)}")
    add(f"构建标识: {_safe(hub_snapshot.get('build_id'), 'src')}")
    add(f"主映射 PID: {_safe(hub_snapshot.get('pid'), os.getpid())} | 运行时长(秒): {_safe(hub_snapshot.get('uptime_sec'), 0)}")
    add(f"线程数 / 句柄数 / 其他映射实例: {_safe(hub_snapshot.get('process_threads'), threading.active_count())} / "
        f"{_safe(hub_snapshot.get('process_handles'), 0)} / {_safe(hub_snapshot.get('other_instances'), 0)}")
    add(f"系统: {platform.system()} {platform.release()} ({platform.version()} / {platform.machine()})")
    add("")

    add("--- 手柄与连接 ---")
    add(f"连接状态: {_safe(hub_snapshot.get('connection_status_label') or hub_snapshot.get('connection_status'), '未知')}")
    add(f"设备名称: {_safe(dev.get('name'), '未连接')}")
    add(f"型号 ID: {_safe(dev.get('usb_id'))}")
    add(f"输入后端 / 输出后端: {_safe(dev.get('input_backend') or dev.get('transport'))} / {_safe(dev.get('output_backend'), '未知')}")
    add(f"连接方式: {_safe(conn_mode)} (识别可信度: {confidence})")
    add(f"XInput 槽位: {_safe(dev.get('index') if dev.get('transport') == 'xinput' else '不适用')}")
    add(f"会话代次: {_safe(dev.get('session_generation') or xi.get('generation'), 0)}")
    idle_rx = hub_snapshot.get("idle_receivers") or []
    if idle_rx:
        add(f"待机无线接收器: {len(idle_rx)} 个 (手柄未开机或未配对)")
    add(f"HID 报告 ID: {_safe(dev.get('last_report_id'))}")
    add(f"报告模式: {_safe(dev.get('report_mode'))}")
    add(f"有效输入帧: {_safe(dev.get('frames'), 0)}")
    add(f"数据正常: {_safe(hub_snapshot.get('data_ok', dev.get('data_ok')))}")
    add(f"映射启用: {_safe(hub_snapshot.get('enabled'))}")
    add(f"录键中: {_safe(hub_snapshot.get('capture_active'))}")
    add(f"当前允许输出: {_safe(hub_snapshot.get('output_allowed'))}")
    add("")

    axes = (hub_snapshot.get("reading") or {}).get("winmm_axes")
    if axes:
        add(f"DirectInput 右摇杆: {axes['pair'] or '未启用'} · {axes['status']}")
        for a, value in axes["raw"].items():
            add(f"{a} 原始值 {value} / 范围 {axes['ranges'].get(a, '未确认')} / 中心 {axes['centers'].get(a, '默认')}")
        add("")

    add("--- 输入采样与底层 I/O 遥测 ---")
    in_ms = ring.get("input_interval_ms") or {}
    add(f"实际输入采样频率: {_safe(ring.get('input_hz'), 0)} Hz "
        f"(间隔 ms P50={_safe(in_ms.get('p50'), '-')} / P95={_safe(in_ms.get('p95'), '-')} / "
        f"P99={_safe(in_ms.get('p99'), '-')} / Max={_safe(in_ms.get('max'), '-')})")
    gs = xi.get("get_state_ms") or {}
    add(f"XInputGetState 耗时(ms): P50={_safe(gs.get('p50'), '-')} / P95={_safe(gs.get('p95'), '-')} / "
        f"P99={_safe(gs.get('p99'), '-')} / Max={_safe(gs.get('max'), '-')} | 最近返回码: {_safe(xi.get('last_get_state_rc'), '-')}")
    ss = xi.get("set_state_ms") or {}
    add(f"XInputSetState 耗时(ms): P50={_safe(ss.get('p50'), '-')} / P95={_safe(ss.get('p95'), '-')} / "
        f"P99={_safe(ss.get('p99'), '-')} / Max={_safe(ss.get('max'), '-')} | 最近返回码: {_safe(xi.get('last_set_state_rc'), '-')} | 震动频率: {_safe(xi.get('rumble_hz'), 0)} Hz")
    bt = xi.get("battery_ms") or {}
    add(f"电量查询耗时(ms): P50={_safe(bt.get('p50'), '-')} / Max={_safe(bt.get('max'), '-')} | 最近返回码: {_safe(xi.get('last_battery_rc'), '-')}")
    sc = ring.get("scan_ms") or {}
    add(f"设备扫描耗时(ms): P50={_safe(sc.get('p50'), '-')} / Max={_safe(sc.get('max'), '-')}")
    add(f"工作线程数: {_safe(xi.get('active_workers'), 0)} (废弃阻塞线程: {_safe(xi.get('abandoned_stuck'), 0)}, "
        f"进程滞留阻塞线程: {_safe(xi.get('global_stuck_threads'), 0)}, "
        f"恢复上限耗尽: {_safe(xi.get('recovery_exhausted'), False)}, 最长阻塞: {_safe(xi.get('max_block_sec'), 0.0)} s)")
    if "kp20_receiver_camera" in hub_snapshot:
        add("Win10 鲲鹏20 接收器视角优化 " + ("已启用" if hub_snapshot["kp20_receiver_camera"] else "未启用"))
    add(f"漏读次数: {_safe(ring.get('read_gaps'), 0)} | 过期快照丢弃: {_safe(xi.get('stale_drops'), 0)} | 视角中断次数: {_safe(look.get('interrupts'), 0)}")
    add(f"震动写入超时 / 丢弃过期命令: {_safe(xi.get('rumble_timeouts'), 0)} / {_safe(xi.get('rumble_dropped'), 0)}")
    add(f"500Hz 视角输出间隔(ms): P50={_safe(look.get('p50_ms'), '-')} / P95={_safe(look.get('p95_ms'), '-')} / "
        f"P99={_safe(look.get('p99_ms'), '-')} / Max={_safe(look.get('max_ms'), '-')} | "
        f"视角发送成功/拒绝: {_safe(look.get('accepted'), 0)}/{_safe(look.get('rejected'), 0)} (错误码: {_safe(look.get('last_error'), 0)})")
    add("")

    add("--- 自动恢复与断连诊断 ---")
    add(f"恢复状态机: {_safe(ring.get('recovery_state'), 'normal')}")
    add(f"驱动超时标记 (driver_stalled): {_safe(hub_snapshot.get('driver_stalled'), False)}")
    add(f"自动恢复次数: {_safe(ring.get('auto_recoveries'), 0)} (失败: {_safe(ring.get('auto_recovery_failures'), 0)}, 服务重建: {_safe(ring.get('service_restarts'), 0)})")
    add(f"最近断连原因: {_safe(ring.get('last_disconnect_reason'), '无')}")
    add(f"最近恢复结果: {_safe(ring.get('last_recovery_result'), '无')}")
    add(f"前台切换次数: {_safe(ring.get('foreground_changes'), 0)}")
    add(f"异步落盘次数: {_safe(ring.get('async_dumps'), 0)}")
    add("")

    add("--- 当前状态 ---")
    add(f"活动设备 ID: {_safe(dev.get('id'))}")
    add(f"自动选择原因: {_safe(hub_snapshot.get('autoSelectReason'), '未提供')}")
    add(f"游戏运行: {_safe(hub_snapshot.get('game_running'))}")
    add(f"游戏前台: {_safe(hub_snapshot.get('foreground'))}")
    blocked = hub_snapshot.get("permission_mismatch", hub_snapshot.get("uipi_blocked"))
    matched = not blocked if isinstance(blocked, bool) else "未知"
    add(f"权限匹配: {matched}")
    add(f"建造模式: {_safe(hub_snapshot.get('build_mode'))}")
    add(f"鼠标模式: {_safe(hub_snapshot.get('mouse_mode'))}")
    add(f"菜单导航: {_safe(hub_snapshot.get('menu_consuming'))}")
    add("")

    add("--- 输入发送 ---")
    stats = hub_snapshot.get("send_stats") or {}
    if stats:
        add(f"本次运行 SendInput 成功 / 失败: {stats.get('accepted')} / {stats.get('rejected')}")
        add(f"距上次成功 / 失败（秒）: {_safe(stats.get('accepted_age'))} / {_safe(stats.get('rejected_age'))}")
        kc = stats.get("key_channel") or {}
        lc = stats.get("look_channel") or {}
        if kc or lc:
            add(f"按键通道 成功/失败/正常: {kc.get('accepted', 0)}/{kc.get('rejected', 0)}/{kc.get('ok', True)} (错误码 {kc.get('error', 0)})")
            add(f"视角通道 成功/失败/正常: {lc.get('accepted', 0)}/{lc.get('rejected', 0)}/{lc.get('ok', True)} "
                f"(错误码 {lc.get('error', 0)}, 连续失败 {lc.get('consecutive_failures', 0)}, 持续 {lc.get('fail_duration_sec', 0)}s)")
        for name, label in (("left_channel", "鼠标左键"), ("right_channel", "鼠标右键"),
                            ("middle_channel", "鼠标中键"), ("wheel_channel", "滚轮"),
                            ("pointer_channel", "光标定位")):
            channel = stats.get(name)
            if channel:
                add(f"{label} 成功/失败/正常: {channel['accepted']}/{channel['rejected']}/{channel['ok']} "
                    f"(最近失败错误码 {channel['error']})")
        if stats.get("rejected"):
            add(f"最近失败错误码: {stats.get('error')}")
    add(f"整体发送正常: {_safe(hub_snapshot.get('send_ok'))}")
    add(f"当前错误码: {_safe(hub_snapshot.get('last_error'))}")
    add(f"滚轮上/下格数: {_safe(hub_snapshot.get('wheel_up_sent'), 0)} / {_safe(hub_snapshot.get('wheel_down_sent'), 0)}")
    add("")

    add("--- 震动 ---")
    add(f"震动输出协议: {_safe(fb.get('outputProtocol'))}")
    add(f"震动写入错误数: {_safe(fb.get('hidErrors'), 0)}")
    add(f"上次写入错误: {_safe(fb.get('lastWriteError'))}")
    add(f"停震重试中: {_safe(fb.get('stopRetrying'))}")
    add(f"上次停震: {_safe(fb.get('lastStop'))}")
    add("")

    add("--- 性能 ---")
    add(f"震动处理耗时(ms): {_safe(fb.get('delay'))}")
    add(f"最大输入延迟(ms): {_safe(fb.get('maxInputLagMs'))}")
    add(f"异常卡顿次数: {_safe(fb.get('stalls'), 0)}")

    switches = ring.get("device_switches") or []
    if switches:
        add("")
        add("--- 设备切换历史 ---")
        for sw in switches[-10:]:
            add(f"[{_safe(sw.get('at'))}] {_safe(sw.get('from'))} -> {_safe(sw.get('to'))} ({_safe(sw.get('reason'))})")

    recent = ring.get("recent_events") or []
    if recent:
        add("")
        add("--- 最近事件环形缓冲 ---")
        for ev in recent[-20:]:
            add(f"[{_safe(ev.get('at'))}] {ev.get('kind')} gen={ev.get('generation')} slot={ev.get('slot')} {_safe(ev.get('detail'))}")

    add("")
    add("说明: 本报告不含序列号、完整路径、账号或键盘输入内容；如需深度排查请附描述复现步骤。")
    return "\n".join(lines)
