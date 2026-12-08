"""本地状态服务：给界面提供设备、原生协议状态、调校参数与实时按键。

只监听 127.0.0.1，不对外暴露，也不读写游戏进程。
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def _resolve_ui_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "ui"
    return Path(__file__).resolve().parent.parent / "ui"


UI_DIR = _resolve_ui_dir()


class _Handler(BaseHTTPRequestHandler):
    hub = None

    def log_message(self, *args) -> None:  # 静默
        return

    def _write(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: dict, code: int = 200) -> None:
        self._write(
            code,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw or b"{}")
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/state":
            self._json(self.hub.snapshot())
            return
        if path in ("/", "/index.html"):
            target = UI_DIR / "index.html"
            if target.is_file():
                html = target.read_text(encoding="utf-8")
                boot = json.dumps(self.hub.snapshot(), ensure_ascii=False)
                html = html.replace("<!--BOOT-->", f"<script>window.__BOOT__={boot};</script>")
                self._write(200, html.encode("utf-8"), "text/html; charset=utf-8")
                return
        self._write(404, b"not found", "text/plain; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        payload = self._read_json()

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
            strength = float(payload.get("strength", 0.45))
            duration = float(payload.get("duration", 0.22))
            ok = self.hub.rumble(strength=strength, duration=duration)
            self._json({"ok": ok})
            return

        if path == "/api/bindings":
            bindings_patch = payload.get("bindings") if isinstance(payload.get("bindings"), dict) else None
            swipes_patch = payload.get("touchpad_swipes") if isinstance(payload.get("touchpad_swipes"), dict) else None
            data = self.hub.update_bindings(bindings_patch, swipes_patch)
            self._json(data)
            return

        if path == "/api/bindings/reset":
            data = self.hub.reset_bindings()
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
