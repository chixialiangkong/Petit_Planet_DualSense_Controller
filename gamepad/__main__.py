"""命令行与打包后桌面端入口：python -m gamepad [--port 8765] [--open] [--admin] [--no-ui]"""
from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from .daemon import Daemon, Hub
from .sink import is_admin
from .ui import serve


def _relaunch_as_admin() -> None:
    """使用 Windows UAC 以管理员权限重启 PetitPad，解决向高权限游戏窗口发键被 UIPI 拦截的问题。"""
    if getattr(sys, "frozen", False):
        exe = sys.executable
        args = [a for a in sys.argv[1:] if a != "--admin"]
    else:
        exe = sys.executable
        args = ["-m", "gamepad", *[a for a in sys.argv[1:] if a != "--admin"]]
    params = subprocess.list2cmdline(args)
    ctypes.WinDLL("shell32").ShellExecuteW(None, "runas", exe, params, os.getcwd(), 1)


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.25)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _open_app_window(url: str) -> None:
    """优先使用系统 Edge/Chrome 应用窗口模式打开（无标签页地址栏，体验接近原生桌面程序）。"""
    if sys.platform != "win32":
        return
    browser_candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ]
    for candidate in browser_candidates:
        if candidate.is_file():
            try:
                subprocess.Popen(
                    [str(candidate), f"--app={url}", "--window-size=1280,820"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except OSError:
                break
    if shutil.which("msedge"):
        try:
            subprocess.Popen(["msedge", f"--app={url}", "--window-size=1280,820"])
            return
        except OSError:
            pass
    os.startfile(url)  # noqa: S606


def main() -> None:
    frozen = bool(getattr(sys, "frozen", False))
    parser = argparse.ArgumentParser(prog="gamepad", description="PetitPad 星布谷地原生手柄适配")
    parser.add_argument("--port", type=int, default=8765, help="本地界面端口")
    parser.add_argument("--fps", type=int, default=120, help="采样频率")
    parser.add_argument("--no-ui", action="store_true", help="只运行适配，不启动界面")
    parser.add_argument("--open", action="store_true", help="启动后自动打开界面")
    parser.add_argument("--admin", action="store_true", help="以管理员权限重启（供高权限游戏窗口使用）")
    args = parser.parse_args()

    if args.admin and sys.platform == "win32" and not is_admin():
        _relaunch_as_admin()
        return

    url = f"http://127.0.0.1:{args.port}/"
    # 单实例保护：若 8765 端口已有 PetitPad 在运行，直接重新弹出界面窗口并退出
    if not args.no_ui and _port_in_use(args.port):
        _open_app_window(url)
        return

    hub = Hub()
    server = None
    if not args.no_ui:
        server = serve(hub, args.port)
        if not frozen:
            print(f"界面: {url}")
        if args.open or frozen:
            _open_app_window(url)

    if not frozen:
        role = "管理员模式（可控制高权限游戏窗口）" if is_admin() else "普通权限（若游戏以管理员运行，请用 --admin 或双击 PetitPad.exe）"
        print(f"权限: {role}")
        print("插上手柄即自动识别型号（支持 DualSense / Switch Pro / Xbox 与国产手柄）；F8 暂停 / 恢复，Ctrl+C 退出。")

    try:
        Daemon(hub, fps=args.fps).run()
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    main()
