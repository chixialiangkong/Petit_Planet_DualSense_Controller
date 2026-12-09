"""本地状态服务：给界面提供设备、原生协议状态、调校参数与实时按键。

只监听 127.0.0.1，不对外暴露，也不读写游戏进程。
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

MAX_REQUEST_BYTES = 64 * 1024  # 64 KiB
# 提前拒绝（403/413/415/400/404）时最多丢弃的请求体，避免无界读取。
MAX_DRAIN_BYTES = 2 * 1024 * 1024  # 2 MiB


def _resolve_ui_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "ui"
    return Path(__file__).resolve().parent.parent / "ui"


UI_DIR = _resolve_ui_dir()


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


class _RequestError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class _Handler(BaseHTTPRequestHandler):
    hub = None

    def log_message(self, *args) -> None:  # 静默
        return

    def handle_one_request(self) -> None:
        # 每个请求独立记账：请求体是否已被读取。
        self._body_consumed = False
        super().handle_one_request()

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
        }
        if port == 80:
            hosts.update({"127.0.0.1", "localhost", "[::1]"})
        return hosts

    def _allowed_origins(self) -> set[str]:
        return {f"http://{host}" for host in self._allowed_hosts()}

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
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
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
            if length > MAX_REQUEST_BYTES:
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
        if path == "/api/state":
            self._json(self.hub.snapshot())
            return
        if path == "/api/haptics":
            self._json(self.hub.haptics())
            return
        if path in ("/", "/index.html"):
            target = UI_DIR / "index.html"
            if target.is_file():
                html = target.read_text(encoding="utf-8")
                boot = safe_json_for_script(self.hub.snapshot())
                html = html.replace("<!--BOOT-->", f"<script>window.__BOOT__={boot};</script>")
                self._write(200, html.encode("utf-8"), "text/html; charset=utf-8")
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

        if path == "/api/toggle":
            current = bool(self.hub.snapshot().get("enabled"))
            target = bool(payload.get("enabled", not current))
            self.hub.set_enabled(target)
            self._json({"enabled": target})
            return

        if path == "/api/config":
            updated = self.hub.update_config(payload)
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

        if path == "/api/bindings":
            bindings_patch = payload.get("bindings") if isinstance(payload.get("bindings"), dict) else None
            swipes_patch = payload.get("touchpad_swipes") if isinstance(payload.get("touchpad_swipes"), dict) else None
            try:
                data = self.hub.update_bindings(bindings_patch, swipes_patch)
            except ValueError as exc:
                snap = self.hub.snapshot()
                self._json(
                    {
                        "ok": False,
                        "error": str(exc),
                        "bindings": snap.get("bindings", {}),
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

        if path == "/api/shutdown":
            self._json({"ok": True})
            threading.Thread(target=self.hub.request_shutdown, daemon=True).start()
            return

        self._write(404, b"not found", "text/plain; charset=utf-8")


def serve(hub, port: int = 8765) -> ThreadingHTTPServer:
    handler = type("Handler", (_Handler,), {"hub": hub})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=server.serve_forever, name="petitpad-ui", daemon=True)
    thread.start()
    return server
