"""PetitPad 打包变体的原生手柄注入启动器。

AutoInject 变体会等待游戏进程出现，然后调用随包携带的 .NET 注入宿主，
把 petitpad_mode_hook.dll 载入游戏进程并调用 ChangeControlModeByGM(2)。
NoInject 变体不会调用本模块。所有结果写入 %LOCALAPPDATA%\\PetitPad\\native-inject.log。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import threading
import uuid
import time
from pathlib import Path


def _log(text: str) -> None:
    try:
        base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "PetitPad"
        base.mkdir(parents=True, exist_ok=True)
        with (base / "native-inject.log").open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {text}\n")
    except Exception:
        pass


def _payload_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass) / "native"
    return Path(__file__).resolve().parent / "native-gamepad-prototype" / "GamepadInject" / "publish-selfcontained"


def _run(args: list[str]) -> str:
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return f"exit={result.returncode} out={result.stdout.strip()} err={result.stderr.strip()}"
    except Exception as exc:
        return f"exception={type(exc).__name__}: {exc}"


def _parse_pid(status: str) -> int | None:
    match = re.search(r"PID=(\d+)", status)
    return int(match.group(1)) if match else None


def _write_hook_config() -> Path:
    """照 PetitPad 1.3.43 的做法写 pp_hook 配置：第一行屏蔽掩码，第二行手柄会话。"""
    directory = Path(os.environ.get("TEMP") or tempfile.gettempdir()) / "pp_hook"
    directory.mkdir(parents=True, exist_ok=True)
    config = directory / "config.txt"
    config.write_text("0\r\npad=" + uuid.uuid4().hex + "\r\n", encoding="utf-8")
    log = directory / "hook.log"
    (directory / "logpath.txt").write_bytes(str(log).encode("utf-16-le"))
    return config


def _auto_inject_worker() -> None:
    """持续跟踪游戏进程：发现新 PID 就重新注入，避免注入到正在退出的旧进程。"""
    payload = _payload_dir()
    host = payload / "PetitPadGamepadInject.exe"
    dll = payload / "pp_hook.dll"
    if not host.is_file() or not dll.is_file():
        _log(f"注入载荷缺失：host={host.exists()} dll={dll.exists()} dir={payload}")
        return

    injected_pid: int | None = None
    _log(f"自动注入守护启动，等待游戏进程；payload={payload}")
    while True:
        try:
            status = _run([str(host), "ready"])
            pid = _parse_pid(status)

            if pid is None:
                if injected_pid is not None:
                    _log(f"游戏进程 {injected_pid} 已退出，等待新进程")
                injected_pid = None
                time.sleep(3)
                continue

            if pid != injected_pid:
                # 等 2 秒再确认，避免抓到正在退出的旧进程
                time.sleep(2)
                confirm = _run([str(host), "ready"])
                confirmed_pid = _parse_pid(confirm)
                if confirmed_pid != pid:
                    continue

                config = _write_hook_config()
                _log(f"发现游戏 PID={pid}；hook 配置={config}")
                result = _run([str(host), "inject", str(dll)])
                injected_pid = pid
                _log(f"inject PID={pid}: " + result)
                _log("DLL 侧日志：%TEMP%\\PetitPad_mode_hook.log")

            time.sleep(3)
        except Exception as exc:
            _log(f"auto-inject loop exception={type(exc).__name__}: {exc}")
            time.sleep(3)


def start_auto_inject() -> None:
    threading.Thread(target=_auto_inject_worker, name="petitpad-native-inject", daemon=True).start()
