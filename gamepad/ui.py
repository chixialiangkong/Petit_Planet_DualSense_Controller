"""本地状态服务：给界面提供设备、原生协议状态、调校参数与实时按键。

只监听 127.0.0.1，不对外暴露，也不读写游戏进程。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import traceback
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .instance_lock import get_process_handle_count, workbench_routes

WORKBENCH_PORTS = (*range(8765, 8774), 18765, 18766)
MAX_REQUEST_BYTES = 64 * 1024  # 64 KiB
# 提前拒绝（403/413/415/400/404）时最多丢弃的请求体，避免无界读取。
MAX_DRAIN_BYTES = 2 * 1024 * 1024  # 2 MiB


def _resolve_ui_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "ui"
    return Path(__file__).resolve().parent.parent / "ui"


UI_DIR = _resolve_ui_dir()
UI_ASSET_TYPES = {
    "/feedback.js": "text/javascript; charset=utf-8",
    "/feedback.css": "text/css; charset=utf-8",
    "/workbench.css": "text/css; charset=utf-8",
    "/workbench-api.js": "text/javascript; charset=utf-8",
    "/workbench.js": "text/javascript; charset=utf-8",
}


@lru_cache(maxsize=1)
def build_fingerprint() -> str:
    """构建指纹：让界面和探活端点能确认用户拿到的是哪一版程序。

    打包后取 exe 内容的短哈希（重新打包即变化，可识别「下到旧附件」），
    源码运行显示 src-<版本号>。
    """
    if not getattr(sys, "frozen", False):
        from . import __version__
        return f"src-{__version__}"
    try:
        digest = hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()[:10]
        return f"exe-{digest}"
    except OSError:
        return "exe-unknown"


def _log_exception(exc: BaseException) -> None:
    """windowed 打包没有控制台，服务端异常必须落盘，否则用户只看到空白页却查不到原因。"""
    try:
        base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "PetitPad"
        base.mkdir(parents=True, exist_ok=True)
        with (base / "error.log").open("a", encoding="utf-8") as fh:
            fh.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] {type(exc).__name__}: {exc}\n")
            traceback.print_exc(file=fh)
    except Exception:
        pass


def safe_json_for_script(payload: object) -> str:
    """安全序列化用于内联 <script> 的 JSON，防止 </script> 与行分隔符注入。"""
    text = json.dumps(payload, ensure_ascii=False)
    return (
        text.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _discovery_path(installation: str, origin: str) -> str:
    # Bind an already-open page to its original port even after the history
    # rolls over. This path only enables reading the minimal discovery reply.
    if not installation:
        return "/api/discover"
    tag = hashlib.sha256(f"{installation}|{origin}".encode("ascii")).hexdigest()
    return "/api/discover?route=" + tag


class _RequestError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class _Handler(BaseHTTPRequestHandler):
    hub = None
    # 界面每 60ms 轮询一次 /api/state。HTTP/1.1 keep-alive 让浏览器复用连接，
    # 避免每秒新建十余个线程和 socket（Windows 上容易触发 TIME_WAIT 与瞬时空响应）。
    protocol_version = "HTTP/1.1"
    timeout = 15  # Reclaim idle keep-alive and incomplete request threads.
    disable_nagle_algorithm = True

    def log_message(self, *args) -> None:  # 静默
        return

    def handle_one_request(self) -> None:
        # 每个请求独立记账：请求体是否已被读取、响应头是否已发出。
        self._body_consumed = False
        self._responded = False
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            # 客户端提前断开，无法也无需再回包。
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001 - 必须兜住所有异常，否则连接零字节关闭
            _log_exception(exc)
            self.close_connection = True
            if not self._responded:
                try:
                    self._json({"ok": False, "error": "internal error"}, code=500)
                except Exception:
                    pass

    def _drain_body(self) -> None:
        """响应前排空未读请求体。

        Windows 上若 socket 仍有未读的入站数据就关闭，内核会发 RST 而非 FIN，
        客户端读取状态行会得到 ConnectionAbortedError(WinError 10053)。
        所有提前拒绝路径（403/413/415/400/404）以及未带 Content-Length 的 POST
        都必须先排空再回包；读取带上限与超时，避免恶意声明超大长度造成阻塞。
        """
        if getattr(self, "_body_consumed", False):
            return
        if (self.headers.get("Transfer-Encoding") or "").strip():
            # chunked 无法安全排空，直接标记断连。
            self.close_connection = True
            return
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            self._body_consumed = True
            return
        try:
            remaining = int(raw_len.strip())
        except (AttributeError, ValueError):
            self.close_connection = True
            return
        if remaining <= 0:
            self._body_consumed = True
            return

        sock = self.connection
        previous_timeout = sock.gettimeout()
        try:
            sock.settimeout(1.0)
            budget = min(remaining, MAX_DRAIN_BYTES)
            while budget > 0:
                chunk = self.rfile.read(min(budget, 65536))
                if not chunk:
                    self.close_connection = True
                    break
                budget -= len(chunk)
            if budget > 0 or remaining > MAX_DRAIN_BYTES:
                self.close_connection = True
        except (OSError, TimeoutError):
            self.close_connection = True
        finally:
            try:
                sock.settimeout(previous_timeout)
            except OSError:
                pass
        self._body_consumed = True

    def _allowed_hosts(self) -> set[str]:
        port = self.server.server_address[1]
        hosts = {
            f"127.0.0.1:{port}",
            f"localhost:{port}",
            f"[::1]:{port}",
            # 请求能到达本服务端口就说明端口正确。部分浏览器/代理会省略端口，
            # 或把 Host 写成 localhost，这类情况不应被 403 挡在门外。
            "127.0.0.1",
            "localhost",
            "[::1]",
        }
        return hosts

    def _allowed_origins(self) -> set[str]:
        # Origin/Referer 保持严格：只接受带真实端口的同源值，
        # 不因 Host 头放宽而削弱跨站请求的防护。
        port = self.server.server_address[1]
        return {
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}",
            f"http://[::1]:{port}",
        }

    def _check_host(self) -> bool:
        raw_host = (self.headers.get("Host") or "").strip().lower()
        if not raw_host or raw_host not in self._allowed_hosts():
            self._json({"ok": False, "error": "forbidden host"}, code=403)
            return False
        return True

    def _check_post_origin(self) -> bool:
        allowed_origins = self._allowed_origins()

        sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch_site and sec_fetch_site != "same-origin":
            self._json({"ok": False, "error": "cross-site request rejected"}, code=403)
            return False

        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin:
            if origin not in allowed_origins:
                self._json({"ok": False, "error": "forbidden origin"}, code=403)
                return False

        referer = (self.headers.get("Referer") or "").strip()
        if referer:
            parsed = urlsplit(referer)
            ref_origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}" if parsed.scheme and parsed.netloc else ""
            if ref_origin not in allowed_origins:
                self._json({"ok": False, "error": "forbidden referer"}, code=403)
                return False

        return True

    def _write(self, code: int, body: bytes, content_type: str) -> None:
        self._drain_body()  # 必须在写响应头之前，否则 RST 会先于响应到达
        self.send_response(code)
        self._responded = True
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        if self.path.partition("?")[0] == "/api/discover" and self.command == "GET":
            origin = self.headers.get("Origin", "")
            known = origin in {f"http://127.0.0.1:{p}" for p in self.server.discovery_ports}
            port = origin.removeprefix("http://127.0.0.1:")
            signed_route = (origin != port and 1 <= len(port) <= 5 and port.isascii()
                            and port.isdecimal() and 0 < int(port) < 65536
                            and self.server.installation
                            and self.path == _discovery_path(self.server.installation, origin))
            if known or signed_route:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: dict, code: int = 200) -> None:
        self._write(
            code,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def _read_json(self) -> dict:
        raw_ct = (self.headers.get("Content-Type") or "").strip()
        media_type = raw_ct.split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            raise _RequestError(415, "content-type must be application/json")

        if (self.headers.get("Transfer-Encoding") or "").strip():
            raise _RequestError(400, "chunked transfer encoding is not supported")

        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            length = 0
        else:
            try:
                length = int(raw_len.strip())
            except ValueError as exc:
                raise _RequestError(400, "invalid content-length") from exc
            if length < 0:
                raise _RequestError(400, "invalid content-length")
            if length > (1600000 if self.path == "/api/feedback/import" else MAX_REQUEST_BYTES):
                raise _RequestError(413, "request body too large")

        raw = self.rfile.read(length) if length else b"{}"
        self._body_consumed = True
        try:
            text = raw.decode("utf-8") if raw else "{}"
            data = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _RequestError(400, "invalid json payload") from exc
        if not isinstance(data, dict):
            raise _RequestError(400, "json payload must be an object")
        return data

    def do_GET(self) -> None:  # noqa: N802
        if not self._check_host():
            return
        path = self.path.split("?", 1)[0]
        # An HTTP worker can still respond while the mapping thread is stuck.
        if path in ("/api/health", "/api/discover", "/api/state"):
            tick = self.hub.last_tick
            age = max(0., time.monotonic() - tick) if tick is not None else None
            now = time.monotonic()
            starting_at = self.hub.starting_at
            scan_started = self.hub.scan_started
            window_delay = self.hub.window_delay_since
            window_stalled = window_delay is not None and now-window_delay > 15
            io_stalled = any(stamp is not None and now-stamp > 15 for stamp in
                             (self.hub.driver_delay_since, self.hub.capture_delay_since))
            startup_stuck = tick is None and starting_at is not None and now-starting_at > 15
            delay = self.hub.hid_delay_since
            scan_stuck = ((scan_started is not None and now-scan_started > 15)
                          or (delay is not None and now-delay > 15)
                          or any(stamp is not None and now-stamp > 15 for stamp in
                                 (self.hub.scan_progress_at, self.hub.monitor_progress_at)))
            mapping = ("stopping" if self.hub.stop_event.is_set() else
                       "stalled" if startup_stuck or (age is not None and age > 8) else
                       "starting" if tick is None else "running")
            if path == "/api/health":
                # A stalled mapping thread or exhausted reader must not look healthy.
                owner = getattr(self.hub, "owner", None)
                with self.hub._lock:
                    snap_brief = dict(self.hub._state) if isinstance(self.hub._state, dict) else {}
                dev_brief = snap_brief.get("device")
                xi = getattr(getattr(owner, "manager", None), "xinput", None) if owner is not None else None
                exhausted_fn = getattr(xi, "recovery_exhausted", None) if xi is not None else None
                recovery_exhausted = bool(exhausted_fn()) if callable(exhausted_fn) else bool(snap_brief.get("recovery_exhausted", False))
                sink_obj = getattr(owner, "sink", None) if owner is not None else None
                daemon_running = bool(getattr(owner, "_daemon_running", False)) if owner is not None else False
                pacer_thread = getattr(sink_obj, "_pacer_thread", None) if sink_obj is not None else None
                if sink_obj is not None and (daemon_running or pacer_thread is not None):
                    pacer_alive = bool(getattr(sink_obj, "pacer_active", False))
                else:
                    pacer_alive = None
                fb_obj = getattr(owner, "feedback", None) if owner is not None else None
                fb_worker = getattr(fb_obj, "worker", None) if fb_obj is not None else None
                feedback_alive = bool(fb_worker.is_alive()) if fb_worker is not None else None
                started_wall = getattr(self.hub, "started_wall", None)
                uptime_sec = round(max(0.0, time.time() - started_wall), 1) if isinstance(started_wall, (int, float)) else 0.0
                self._json({"ok": True, "service": "petitpad", "build_id": build_fingerprint(),
                            "mapping": mapping, "tick_age": age, "pid": os.getpid(),
                            "installation": self.server.installation,
                            "io_stalled": io_stalled, "window_stalled": window_stalled,
                            "scan_stalled": scan_stuck, "port": self.server.server_address[1],
                            "recovery_exhausted": recovery_exhausted,
                            "driver_stalled": bool(snap_brief.get("driver_stalled", False)),
                            "connection_status": str(snap_brief.get("connection_status", "disconnected")),
                            "connection_mode": str((dev_brief or {}).get("connection_mode", "")),
                            "device_connected": bool(dev_brief),
                            "pacer_alive": pacer_alive,
                            "monitor_alive": bool(getattr(owner, "_bg_monitor_active", False)) if owner is not None else None,
                            "feedback_alive": feedback_alive,
                            "uptime_sec": uptime_sec,
                            "threads": threading.active_count(),
                            "handles": get_process_handle_count(),
                            "other_instances": int(snap_brief.get("other_instances", 0) or 0)})
                return
            if mapping in ("stalled", "stopping"):
                self._json({"ok": False, "error": "mapping unavailable", "mapping": mapping}, 503)
                return
            if path == "/api/discover":
                self._json({"ok": True, "service": "petitpad", "build_id": build_fingerprint(),
                            "installation": self.server.installation, "port": self.server.server_address[1]})
                return
        if path == "/api/diagnostics/export":
            # 一键导出：仅返回已脱敏文本附件，绝不自动上传、不含隐私字段。
            try:
                from .diagnostics_export import build_diagnostic_text

                snap = dict(self.hub.snapshot())
                snap.setdefault("build_id", build_fingerprint())
                owner = getattr(self.hub, "owner", None)
                service = getattr(owner, "feedback", None) if owner is not None else None
                fb_state = service.state(full=True) if service is not None else {}
                text = build_diagnostic_text(snap, fb_state)
                body = text.encode("utf-8")
                self._drain_body()
                self.send_response(200)
                self._responded = True
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Disposition",
                                 'attachment; filename="petitpad-diagnostics.txt"')
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
            except Exception:
                self._json({"error": "诊断导出失败"}, 500)
            return
        if path == "/api/state":
            self._json(dict(self.hub.snapshot(), scan_stalled=scan_stuck,
                            window_stalled=window_stalled, scan_failures=self.hub.scan_failures))
            return
        if path in ("/api/feedback", "/api/feedback/state"):
            owner = self.hub.owner
            service = getattr(owner, "feedback", None)
            if service:
                self._json(service.state(full=path == "/api/feedback"))
            else:
                self._json({"error": getattr(owner, "feedback_error", "") or "反馈服务未就绪"}, 503)
            return
        if path == "/api/haptics":
            self._json(self.hub.haptics())
            return
        if path == "/api/input-trace":
            self._json(self.hub.input_trace_snapshot())
            return
        if path in ("/", "/index.html"):
            target = UI_DIR / "index.html"
            if target.is_file():
                html = target.read_text(encoding="utf-8")
                html = html.replace(
                    "</head>",
                    '<link rel="stylesheet" href="feedback.css"></head>',
                )
                html = html.replace(
                    "</body>",
                    '<script src="feedback.js"></script></body>',
                )
                boot = safe_json_for_script(dict(self.hub.snapshot(),
                                                 installation=self.server.installation,
                                                 discovery_path=_discovery_path(self.server.installation,
                                                      f"http://127.0.0.1:{self.server.server_port}"),
                                                 discovery_ports=self.server.discovery_ports[:19]))
                html = html.replace("<!--BOOT-->", f"<script>window.__BOOT__={boot};</script>")
                self._write(200, html.encode("utf-8"), "text/html; charset=utf-8")
                return
        content_type = UI_ASSET_TYPES.get(path)
        if content_type:
            target = UI_DIR / path[1:]
            if target.is_file():
                self._write(200, target.read_bytes(), content_type)
                return
        self._write(404, b"not found", "text/plain; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        if not self._check_host():
            return
        if not self._check_post_origin():
            return
        path = self.path.split("?", 1)[0]
        try:
            payload = self._read_json()
        except _RequestError as exc:
            self._json({"ok": False, "error": exc.message}, code=exc.status)
            return

        if path.startswith("/api/feedback/"):
            service = getattr(self.hub.owner, "feedback", None)
            if not service:
                self._json({"error": "反馈服务未就绪"}, 503)
                return
            op = path[14:]
            if op == "set_device_preset" and "deviceSession" not in payload:
                payload = dict(payload, deviceSession="")
            if op == "diagnose":
                payload = dict(payload, daemon=self.hub.snapshot())
            try:
                self._json(service.command(op, payload))
            except (ValueError, TypeError, KeyError, OverflowError, OSError) as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            return

        if path == "/api/toggle":
            current = bool(self.hub.snapshot().get("enabled"))
            target = bool(payload.get("enabled", not current))
            self.hub.set_enabled(target)
            self._json({"enabled": target})
            return

        if path == "/api/winmm/axes":
            try:
                if self.hub.owner is None:
                    raise ValueError("手柄服务尚未就绪")
                self.hub.owner.configure_winmm(payload)
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except OSError:
                self._json({"ok": False, "error": "校准文件保存失败，请检查目录权限"}, 500)
            else:
                self._json({"ok": True})
            return

        if path == "/api/config":
            try:
                updated = self.hub.update_config(payload)
            except (TypeError, ValueError):
                # 前端/手工请求塞进非数字值时按 400 返回，绝不让异常穿透成
                # 请求线程崩溃（HTTPServer 会把 traceback 打到无控制台的 stderr）。
                self._json({"ok": False, "error": "invalid config values"}, code=400)
                return
            self._json({"config": updated})
            return

        if path == "/api/device":
            ok = self.hub.select_device(str(payload.get("id", "")))
            self._json({"ok": ok})
            return

        if path == "/api/rescan":
            devices = self.hub.rescan()
            self._json({"devices": devices})
            return

        if path == "/api/rumble":
            try:
                strength = float(payload.get("strength", 0.45))
                duration = float(payload.get("duration", 0.22))
            except (TypeError, ValueError):
                self._json({"ok": False, "error": "invalid rumble parameters"}, code=400)
                return
            detailed = getattr(self.hub, "rumble_detailed", None)
            if callable(detailed):
                ok, reason, blocked = detailed(strength=strength, duration=duration)
                body = {"ok": ok, "blocked": blocked}
                if not ok and reason:
                    body["error"] = reason
                self._json(body)
            else:
                ok = self.hub.rumble(strength=strength, duration=duration)
                self._json({"ok": ok})
            return

        if path == "/api/haptics":
            self._json({"haptics": self.hub.set_haptics(payload)})
            return

        if path == "/api/haptics/reset":
            self._json({"haptics": self.hub.reset_haptics()})
            return

        if path == "/api/haptics/test":
            self._json({"ok": self.hub.test_haptics()})
            return

        if path == "/api/haptics/events":
            # 供后续屏幕/内存检测器注入真实游戏事件；不是手动触发按钮。
            self._json({"events": self.hub.set_haptic_game_events(payload)})
            return

        if path == "/api/wheel/test":
            try:
                direction = int(payload.get("direction", 1))
                count = int(payload.get("count", 3))
            except (TypeError, ValueError):
                self._json({"ok": False, "error": "invalid wheel parameters"}, code=400)
                return
            self._json({"ok": self.hub.test_wheel(direction, count)})
            return

        if path == "/api/input-trace":
            enabled_arg = payload.get("enabled") if "enabled" in payload else None
            clear_arg = bool(payload.get("clear", False))
            self._json(
                self.hub.set_input_trace(
                    enabled=(None if enabled_arg is None else bool(enabled_arg)),
                    clear=clear_arg,
                )
            )
            return

        if path == "/api/bindings":
            bindings_patch = payload.get("bindings") if isinstance(payload.get("bindings"), dict) else None
            swipes_patch = payload.get("touchpad_swipes") if isinstance(payload.get("touchpad_swipes"), dict) else None
            build_patch = payload.get("build_overrides") if isinstance(payload.get("build_overrides"), dict) else None
            try:
                data = self.hub.update_bindings(bindings_patch, swipes_patch, build_patch)
            except ValueError as exc:
                snap = self.hub.snapshot()
                self._json(
                    {
                        "ok": False,
                        "error": str(exc),
                        "bindings": snap.get("bindings", {}),
                        "build_overrides": snap.get("build_overrides", {}),
                        "touchpad_swipes": snap.get("touchpad_swipes", {}),
                    },
                    code=400,
                )
                return
            except OSError as exc:
                snap = self.hub.snapshot()
                self._json(
                    {
                        "ok": False,
                        "error": f"保存改键失败：{exc}",
                        "bindings": snap.get("bindings", {}),
                        "build_overrides": snap.get("build_overrides", {}),
                        "touchpad_swipes": snap.get("touchpad_swipes", {}),
                    },
                    code=500,
                )
                return
            self._json(data)
            return

        if path == "/api/bindings/reset":
            try:
                data = self.hub.reset_bindings()
            except OSError as exc:
                snap = self.hub.snapshot()
                self._json(
                    {
                        "ok": False,
                        "error": f"重置改键失败：{exc}",
                        "bindings": snap.get("bindings", {}),
                        "build_overrides": snap.get("build_overrides", {}),
                        "touchpad_swipes": snap.get("touchpad_swipes", {}),
                    },
                    code=500,
                )
                return
            self._json(data)
            return

        if path == "/api/touchpad/mode":
            mode = self.hub.set_touchpad_mode(str(payload.get("mode", "gesture")))
            self._json({"mode": mode})
            return

        if path == "/api/capture":
            active = self.hub.set_capture(bool(payload.get("active", False)))
            self._json({"capture_active": active})
            return

        if path == "/api/context-button/calibrate":
            owner = self.hub.owner
            if owner is None or not hasattr(owner, "calibrate_context_button"):
                self._json({"ok": False, "error": "服务未就绪"}, code=503)
                return
            try:
                res = owner.calibrate_context_button()
                self._json({"ok": True, **res})
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, code=400)
            return

        if path == "/api/service/restart":
            fn = getattr(self.hub, "restart_mapping_service", None)
            if not callable(fn):
                self._json({"ok": False, "error": "映射服务不支持在线重启"}, code=503)
                return
            try:
                res = fn()
                self._json(res, code=200 if res.get("ok") else 503)
            except Exception as exc:
                self._json({"ok": False, "error": str(exc)}, code=500)
            return

        if path == "/api/shutdown":
            if ("pid" in payload or "build_id" in payload) and (
                    payload.get("pid") != os.getpid() or payload.get("build_id") != build_fingerprint()):
                self._json({"ok": False, "error": "instance changed"}, 409)
                return
            self._json({"ok": True})
            threading.Thread(target=self.hub.request_shutdown, daemon=True).start()
            return

        self._write(404, b"not found", "text/plain; charset=utf-8")


class _DiscoveryHandler(_Handler):
    """Read-only rendezvous for a workbench whose new port was unknown at boot."""

    def do_GET(self):
        if not self._check_host():
            return
        if self.path.partition("?")[0] != "/api/discover":
            self._json({"ok": False}, 404)
            return
        target = self.server.target
        self._json({"ok": True, "service": "petitpad", "port": self.server.server_port,
                    "workbench_port": target.server_port, "installation": target.installation})

    def do_POST(self):
        self._json({"ok": False}, 405)


class _LocalHTTPServer(ThreadingHTTPServer):
    # Windows 上 SO_REUSEADDR 允许多个进程绑同一 127.0.0.1:port，
    # 会造成「旧僵死进程抢走连接、页面得到空响应」。关闭它让端口独占。
    allow_reuse_address = False
    daemon_threads = True
    request_queue_size = 32
    discovery_server = None

    def shutdown(self):
        if self.discovery_server is not None:
            self.discovery_server.shutdown()
        super().shutdown()

    def server_close(self):
        if self.discovery_server is not None:
            self.discovery_server.server_close()
        super().server_close()

    def handle_error(self, request, client_address):
        # A windowed executable has no stderr. Keep accepting new requests.
        exc = sys.exc_info()[1]
        if exc is not None and not isinstance(exc, ConnectionError):
            _log_exception(exc)


def serve(hub, port: int = 8765) -> ThreadingHTTPServer:
    """启动本地界面服务；端口被占用时自动向后寻找可用端口。

    返回 server，实际端口用 ``server.server_address[1]`` 读取（port=0 时由系统分配）。
    """
    handler = type("Handler", (_Handler,), {"hub": hub})
    candidates = ([port] if port == 0 else WORKBENCH_PORTS if port == 8765
                  else range(port, min(port + 9, 65536)))
    last_error: OSError | None = None
    server = None
    for candidate in candidates:
        try:
            server = _LocalHTTPServer(("127.0.0.1", candidate), handler)
            break
        except OSError as exc:
            last_error = exc
            if port == 0:
                raise
    if server is None:
        raise last_error or OSError("failed to bind local UI port")

    # Only the actual packaged mapper owns a persistent route history.
    server.installation, recent = ("", [])
    if getattr(sys, "frozen", False):
        server.installation, recent = workbench_routes(server.server_port)
    # Predictable within a single installation. Old pages already know these
    # two ports even before a move to a never-before-seen ephemeral port.
    rendezvous = []
    if server.installation:
        base = int(server.installation[:8], 16) % 8000
        rendezvous = [23000 + base, 33000 + base]
    server.discovery_ports = list(dict.fromkeys((*WORKBENCH_PORTS, *rendezvous, *recent)))
    if server.server_port not in WORKBENCH_PORTS:
        for address in rendezvous:
            if address == server.server_port:
                continue
            try:
                relay = _LocalHTTPServer(("127.0.0.1", address), _DiscoveryHandler)
            except OSError:
                continue
            relay.target = server
            relay.installation = server.installation
            relay.discovery_ports = server.discovery_ports
            server.discovery_server = relay
            threading.Thread(target=relay.serve_forever, args=(.1,), daemon=True,
                             name="petitpad-discovery").start()
            break
    thread = threading.Thread(target=server.serve_forever, name="petitpad-ui", daemon=True)
    thread.start()
    return server
