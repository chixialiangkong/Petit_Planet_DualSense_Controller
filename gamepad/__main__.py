"""命令行与打包后桌面端入口：python -m gamepad [--port 8765] [--open] [--admin] [--no-ui]"""
from __future__ import annotations

import argparse
import http.client
import ctypes
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.client import HTTPConnection
from pathlib import Path

from . import __version__
from .daemon import Daemon, Hub
from .engine import ConfigStore, EngineConfig
from .instance_lock import (
    InstanceShutdownSignal,
    MappingInstanceLock,
    clear_instance_info,
    is_instance_record_alive,
    last_workbench,
    other_petitpad_count,
    read_instance_info,
    signal_instance_shutdown,
    write_instance_info,
)
from .sink import is_admin
from .tray import TrayIcon, default_icon_path, request_tray_exit
from .ui import build_fingerprint, serve


def _project_root() -> str:
    """项目根目录（含 gamepad 包与 petitpad_entry.py）。"""
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable).resolve().parent)
    return str(Path(__file__).resolve().parent.parent)


def _relaunch_as_admin() -> None:
    """使用 Windows UAC 以管理员权限重启 PetitPad，解决向高权限游戏窗口发键被 UIPI 拦截的问题。

    关键：UAC 提权会把新进程工作目录重置为 C:\\Windows\\System32，旧写法
    `python -m gamepad` 在那里找不到包，表现为黑窗口一闪而过 / 退出码 9009。
    改为传「入口脚本绝对路径」并显式指定工作目录，petitpad_entry.py 也会把
    自身目录加入 sys.path，双保险，跨机器不再依赖 PATH 与当前目录。
    """
    root = _project_root()
    passthrough = [a for a in sys.argv[1:] if a != "--admin"]
    if getattr(sys, "frozen", False):
        exe = sys.executable
        args = passthrough
    else:
        exe = sys.executable
        entry = str(Path(root) / "petitpad_entry.py")
        args = [entry, *passthrough]
    params = subprocess.list2cmdline(args)
    result = ctypes.WinDLL("shell32").ShellExecuteW(
        None, "runas", exe, params, root, 1
    )
    # ShellExecuteW 成功返回 >32 的句柄值；失败返回 <=32（用户取消 UAC = 5）。
    if result <= 32:
        _log_startup_note(f"UAC 提权重启失败，ShellExecuteW 返回 {result}")


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.25)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _log_startup_note(text: str) -> None:
    """windowed 模式下没有控制台，启动异常必须落盘用户才查得到。"""
    try:
        base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "PetitPad"
        base.mkdir(parents=True, exist_ok=True)
        with (base / "error.log").open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {text}\n")
    except Exception:
        pass


_LAST_PROBE_BUILD = ""


def _probe_petitpad(port: int, timeout: float = 2.2) -> bool:
    """确认端口上确实是一个「活着且能正常回包」的 PetitPad。

    过去只用 connect_ex 判断端口占用，结果任何程序（甚至僵死的旧实例）占住
    8765 都会让新进程直接开个窗口退出、守护进程根本不启动，表现为页面空响应、
    手柄断连、摇杆失灵。这里改为请求轻量探活端点，并顺带记录对端构建指纹。
    """
    global _LAST_PROBE_BUILD
    try:
        # Direct loopback only. Do not follow proxy settings or redirects.
        _LAST_PROBE_BUILD = ""
        conn = HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            conn.request("GET", "/api/health")
            response = conn.getresponse()
            if response.status != 200:
                return False
            health = json.loads(response.read(4096))
            if health.get("ok") is not True or health.get("service") != "petitpad":
                return False
            if (health.get("mapping") in ("stalled", "stopping")
                    or health.get("scan_stalled") or health.get("window_stalled")
                    or health.get("io_stalled")
                    or health.get("recovery_exhausted") is True
                    or health.get("pacer_alive") is False):
                return False
            # A responsive listener deserves at least the workbench's state timeout.
            conn.timeout = 2.2
            if conn.sock:
                conn.sock.settimeout(conn.timeout)
            conn.request("GET", "/api/state")
            response = conn.getresponse()
            if response.status != 200:
                return False
            state = json.loads(response.read(1024 * 1024))
            if type(state.get("enabled")) is not bool or state.get("build_id") != health.get("build_id"):
                return False
            if state.get("updated") and time.time() - state["updated"] > 10:
                return False
            _LAST_PROBE_BUILD = str(health.get("build_id") or "")
            return True
        finally:
            conn.close()
    except Exception:
        _LAST_PROBE_BUILD = ""
        return False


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


def _running_record() -> dict:
    """Prefer a verified live installation over missing or stale instance metadata.

    Supports both UI mode (port > 0) and --no-ui mode (port == 0), while rejecting
    expired / PID-reused instance.json records when process_create_time is present.
    """
    record = read_instance_info()
    pid = record.get("pid")
    port_rec = record.get("port")
    valid_port = type(port_rec) is int and 0 <= port_rec <= 65535
    is_no_ui = (port_rec == 0 and (record.get("mode") == "no-ui" or bool(record.get("shutdown_event"))))
    if not (type(pid) is int and pid > 0 and valid_port and (port_rec > 0 or is_no_ui)):
        record = {}
    elif record.get("process_create_time") and not is_instance_record_alive(record):
        # 进程已退出或 PID 已被无关程序复用，视为过期记录
        record = {}
    route = last_workbench()
    if not route:
        return record
    installation, port = route
    conn = HTTPConnection("127.0.0.1", port, timeout=2.5)
    try:
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        data = json.loads(response.read(4096))
        if (response.status == 200 and data.get("ok") is True
                and data.get("service") == "petitpad" and data.get("port") == port
                and data.get("installation") == installation and data.get("build_id")
                and type(data.get("pid")) is int and data["pid"] > 0):
            if (record.get("port") == port and record.get("pid") == data["pid"]
                    and record.get("build_id") == data["build_id"]):
                return record
            return dict(port=port, build_id=data["build_id"], pid=data["pid"],
                        installation=installation)
    except (OSError, ValueError, TypeError, AttributeError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    return record


def _find_running_petitpad_port(preferred_port: int) -> int | None:
    """探测已运行的 PetitPad 实例端口（优先检查首选端口与 instance.json，再扫描回退范围）。"""
    candidates: list[int] = [int(preferred_port)]
    info = _running_record()
    recorded = info.get("port")
    if type(recorded) is int and 0 < recorded <= 65535 and recorded not in candidates:
        candidates.append(recorded)
    for offset in range(1, 9):
        p = int(preferred_port) + offset
        if p <= 65535 and p not in candidates:
            candidates.append(p)
    for port in candidates:
        if _probe_petitpad(port, timeout=2.2 if port == recorded else 0.6 if port == preferred_port else 0.15):
            return port
    return None


def _mapping_status(info: dict) -> str:
    """Lightweight final probe independent of the potentially slow state snapshot."""
    port = info.get("port")
    if port == 0 and info.get("pid") and (info.get("mode") == "no-ui" or info.get("shutdown_event")):
        return "no_ui_alive" if (not info.get("process_create_time") or is_instance_record_alive(info)) else "unknown"
    if type(port) is not int or not 0 < port <= 65535 or not info.get("build_id"):
        return "unknown"
    conn = HTTPConnection("127.0.0.1", port, timeout=2.5)
    try:
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        data = json.loads(response.read(4096))
        if (response.status == 200 and data.get("service") == "petitpad"
                and data.get("ok") is True and data.get("build_id") == info["build_id"]):
            if data.get("recovery_exhausted") is True:
                return "recovery_exhausted"
            if data.get("pacer_alive") is False:
                return "pacer_stopped"
            if data.get("scan_stalled") and data.get("mapping") == "running":
                return "scan_stalled"
            if data.get("window_stalled") and data.get("mapping") == "running":
                return "window_stalled"
            if data.get("io_stalled") and data.get("mapping") == "running":
                return "io_stalled"
            return data.get("mapping", "legacy")
    except Exception:
        pass
    finally:
        conn.close()
    return "unknown"


def _fresh_state(info: dict) -> bool:
    """A slow health endpoint alone must not interrupt an active mapper."""
    port = info.get("port")
    if not info.get("build_id") or type(port) is not int or not 0 < port < 65536:
        return False
    conn = HTTPConnection("127.0.0.1", port, timeout=2.2)
    try:
        conn.request("GET", "/api/state")
        response = conn.getresponse()
        state = json.loads(response.read(1024 * 1024))
        return (response.status == 200 and type(state.get("enabled")) is bool
                and state.get("build_id") == info["build_id"]
                and 0 <= time.time() - state.get("updated", 0) < 3)
    except (OSError, ValueError, TypeError, AttributeError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def _request_local_exit(info: dict) -> bool:
    """Fallback when the tray is missing. Only a matching instance accepts it."""
    if not info.get("build_id") or not info.get("pid") or info != _running_record():
        return False
    conn = HTTPConnection("127.0.0.1", info["port"], timeout=2.5)
    try:
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        data = json.loads(response.read(4096))
        if (response.status != 200 or data.get("service") != "petitpad"
                or data.get("pid") != info["pid"] or data.get("build_id") != info["build_id"]):
            return False
        conn.request("POST", "/api/shutdown", json.dumps({"pid": info["pid"], "build_id": info["build_id"]}),
                     {"Content-Type": "application/json"})
        reply = conn.getresponse()
        return reply.status == 200 and json.loads(reply.read(4096)).get("ok") is True
    except (OSError, ValueError, TypeError, AttributeError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def _watch_shutdown(hub, finished, *, grace=10., deadline=4.) -> None:
    """Only this EXE can finish its own explicitly requested, blocked shutdown."""
    hub.stop_event.wait()
    if finished.wait(grace):
        return
    _log_startup_note("退出清理超时，正在尝试停止震动、释放按键。")
    owner = hub.owner
    def stop_feedback():
        if owner is not None and owner.feedback is not None:
            owner.feedback.stop(emergency=True)

    def release_inputs():
        if owner is not None:
            owner.sink.release_all_bounded(3)

    for cleanup in (stop_feedback, release_inputs):
        threading.Thread(target=cleanup, daemon=True).start()
    if not finished.wait(deadline) and getattr(sys, "frozen", False):
        # Do not kill by PID or drop the mapping lock before this process exits.
        _log_startup_note("已请求退出但驱动仍未返回，本实例结束运行，允许重新打开。")
        os._exit(1)


def _recover_instance(lock, info: dict) -> bool:
    """Never start a second mapper or terminate a process by name/PID.

    Supports both UI instances (port > 0) and --no-ui instances (port == 0) via
    named Win32 shutdown Event -> tray WM_COMMAND -> local HTTP /api/shutdown.
    """
    port = info.get("port")
    if (type(port) is int and 0 <= port <= 65535 and info.get("pid")
            and info == _running_record()):
        notified = (
            signal_instance_shutdown(info)
            or request_tray_exit(info.get("pid"))
            or (port > 0 and _request_local_exit(info))
        )
        if not notified and port > 0 and info.get("build_id"):
            # The first loopback response may have timed out. Recheck
            # ownership on retry, including after a simultaneous restart.
            notified = _request_local_exit(info)
        if notified:
            _log_startup_note("已通知原实例正常退出，等待释放手柄和映射锁。")
            for attempt in range(180):
                if attempt == 15 and port > 0 and info.get("build_id"):
                    _request_local_exit(info)
                time.sleep(0.1)
                if lock.acquire():
                    return True
    return lock.acquire()


def _reuse_or_recover(lock, port: int, *, interactive: bool) -> bool | None:
    """True starts a new mapper, None reuses a healthy one, False reports failure."""
    info = _running_record()
    live = _find_running_petitpad_port(port)
    if not live:
        # A simultaneous launch or a closing tray may not yet answer HTTP.
        time.sleep(0.45)
        live = _find_running_petitpad_port(port)
    if live:
        different = bool(_LAST_PROBE_BUILD and _LAST_PROBE_BUILD != build_fingerprint())
        if (interactive and different and info.get("port") == live
                and info.get("build_id") == _LAST_PROBE_BUILD
                and ctypes.windll.user32.MessageBoxW(
                    None, "检测到另一版本正在运行。是否退出原版并启动当前版本？切换期间手柄映射会短暂暂停。",
                    "PetitPad 版本切换", 0x24) == 6):
            return _recover_instance(lock, info)
        if interactive:
            _open_app_window(f"http://127.0.0.1:{live}/" + ("#old-build" if different else ""))
        return None
    if not interactive:
        return lock.acquire()
    status = _mapping_status(info)
    if status == "no_ui_alive":
        if ctypes.windll.user32.MessageBoxW(
                None, "检测到无界面模式（--no-ui）的 PetitPad 正在后台运行。是否请求其退出并启动带工作台的实例？",
                "PetitPad 无界面实例运行中", 0x124) == 6:
            return _recover_instance(lock, info)
        return None
    if status in ("scan_stalled", "window_stalled", "io_stalled", "recovery_exhausted", "pacer_stopped"):
        operation = {"scan_stalled": "手柄扫描", "window_stalled": "游戏窗口查询",
                     "io_stalled": "输入读取或画面采样",
                     "recovery_exhausted": "底层驱动读取线程恢复已达上限",
                     "pacer_stopped": "视角输出线程已停止"}[status]
        if ctypes.windll.user32.MessageBoxW(
                None, f"{operation}异常，是否请求原后台退出并重启映射服务以恢复？",
                f"PetitPad {operation}异常", 0x124) == 6:
            return _recover_instance(lock, info)
        if info.get("port"):
            _open_app_window(f"http://127.0.0.1:{info['port']}/")
        return None
    if status == "unknown" and info.get("build_id"):
        if _fresh_state(info):
            _open_app_window(f"http://127.0.0.1:{info['port']}/")
            return None
        if lock.acquire():
            return True
        if ctypes.windll.user32.MessageBoxW(
                None, "暂时无法确定原实例的状态。是否请求它正常退出并重新启动？",
                "PetitPad 后台未响应", 0x124) != 6:
            return None
    if status in ("running", "starting", "legacy"):
        # Health reports the mapping heartbeat separately. Do not
        # interrupt live inputs just because the full UI snapshot was slow.
        if status != "starting" and not _probe_petitpad(info["port"], timeout=2.5) and not _fresh_state(info):
            if ctypes.windll.user32.MessageBoxW(
                    None, "后台仍在线，但连续多次无法读取工作台状态。是否退出原实例并重启？切换时手柄映射会短暂暂停。",
                    "PetitPad 后台响应缓慢", 0x124) == 6:
                return _recover_instance(lock, info)
        _open_app_window(f"http://127.0.0.1:{info['port']}/")
        return None
    if status == "stopping":
        for _ in range(180):
            if lock.acquire():
                return True
            time.sleep(.1)
        return False
    return _recover_instance(lock, info)


def main() -> None:
    frozen = bool(getattr(sys, "frozen", False))
    parser = argparse.ArgumentParser(prog="gamepad", description="PetitPad 星布谷地原生手柄适配")
    parser.add_argument("--port", type=int, default=8765, help="本地界面端口")
    parser.add_argument("--fps", type=int, default=120, help="采样频率")
    parser.add_argument("--no-ui", action="store_true", help="只运行适配，不启动界面")
    parser.add_argument("--no-browser", action="store_true", help="启动本地界面服务但不自动打开窗口")
    parser.add_argument("--open", action="store_true", help="启动后自动打开界面")
    parser.add_argument("--admin", action="store_true", help="以管理员权限重启（供高权限游戏窗口使用）")
    parser.add_argument("--build-info", type=Path, metavar="FILE", help="写入构建与菜单功能信息后退出")
    args = parser.parse_args()

    if args.build_info:
        status = Hub().snapshot()
        config = ConfigStore().load(EngineConfig())
        info = {
            "version": __version__,
            "build_id": status["build_id"],
            "menu_nav_available": status["menu_nav_available"],
            "menu_navigation": config.menu_navigation and status["menu_nav_available"],
            "dialog_navigation": config.dialog_navigation and status["menu_nav_available"],
        }
        with args.build_info.open("x", encoding="utf-8") as output:
            json.dump(info, output, ensure_ascii=False, indent=2)
        return

    if args.admin and sys.platform == "win32" and not is_admin():
        _relaunch_as_admin()
        return

    url = f"http://127.0.0.1:{args.port}/"
    if not 0 <= args.port <= 65535:
        parser.error("端口超出范围")
    # Standalone UI hosts (including source-mode integrations) may have no mutex.
    if not args.no_ui and _probe_petitpad(args.port):
        different = bool(_LAST_PROBE_BUILD and _LAST_PROBE_BUILD != build_fingerprint())
        if not different or not frozen or args.no_browser:
            if not args.no_browser:
                _open_app_window(url + ("#old-build" if different else ""))
            return

    instance_lock = MappingInstanceLock()
    if not instance_lock.acquire():
        interactive = frozen and not args.no_browser and not args.no_ui
        if not instance_lock.already_running:
            note = f"无法获取手柄映射锁（错误码 {instance_lock.last_error}），请重新启动 PetitPad。"
            _log_startup_note(note)
            if interactive:
                ctypes.windll.user32.MessageBoxW(None, note, "PetitPad 启动失败", 0x30)
            return
        outcome = False if args.no_ui else _reuse_or_recover(
            instance_lock, args.port, interactive=interactive,
        )
        if outcome is None:
            return
        if not outcome:
            note = ("原 PetitPad 仍占用映射，无法完成切换。请从托盘退出原程序。"
                    "若托盘无响应，请在任务管理器结束原 PetitPad 后重试。")
            _log_startup_note(note)
            if interactive:
                ctypes.windll.user32.MessageBoxW(None, note, "PetitPad 后台未退出", 0x30)
            elif not frozen:
                print(note)
            return

    hub = Hub()
    hub.starting_at = time.monotonic()
    server = None
    finished = threading.Event()
    shutdown_signal = InstanceShutdownSignal()
    signal_stop = threading.Event()

    def _watch_signal() -> None:
        while not signal_stop.is_set() and not hub.stop_event.is_set():
            if shutdown_signal.wait(0.25):
                hub.request_shutdown()
                return

    if shutdown_signal.active:
        threading.Thread(target=_watch_signal, name="petitpad-signal", daemon=True).start()
    if frozen:
        threading.Thread(target=_watch_shutdown, args=(hub, finished),
                         name="petitpad-shutdown", daemon=True).start()
    actual_port = 0
    written_started_at: float | None = None
    try:
        if not args.no_ui:
            # 端口被非 PetitPad 程序占用：自动向后找可用端口，守护进程照常启动。
            try:
                server = serve(hub, args.port)
            except OSError as exc:
                _log_startup_note(f"常用端口不可用，尝试系统分配端口：{exc}")
                try:
                    server = serve(hub, 0)
                except OSError as failure:
                    note = f"无法启动本地工作台，请检查系统回环网络后重试。{failure}"
                    _log_startup_note(note)
                    if frozen and not args.no_browser:
                        ctypes.windll.user32.MessageBoxW(None, note, "PetitPad 启动失败", 0x30)
                    elif not frozen:
                        print(note)
                    return
            if server is not None:
                actual_port = server.server_address[1]
                url = f"http://127.0.0.1:{actual_port}/"
                if actual_port != args.port:
                    url += "#port-conflict"
                    _log_startup_note(
                        f"端口 {args.port} 被其它程序占用，界面改用 {actual_port}；"
                        "若旧 PetitPad 仍驻留后台，请在任务管理器中结束它。"
                    )
                if not frozen:
                    print(f"界面: {url}")

        written = write_instance_info(
            port=actual_port,
            build_id=build_fingerprint(),
            version=__version__,
            mode="no-ui" if args.no_ui else "ui",
            shutdown_event=shutdown_signal.name if shutdown_signal.active else "",
            installation=getattr(server, "installation", "") if server is not None else "",
        )
        written_started_at = written.get("started_at")

        if server is not None and not args.no_browser and (args.open or frozen):
            _open_app_window(url)

        others = other_petitpad_count()
        if others > 0:
            warn = (
                f"警告：检测到后台同时存在 {others} 个其他 PetitPad 实例（可能是旧版本），"
                "建议先退出旧版，避免重复映射输入。"
            )
            _log_startup_note(warn)
            if not frozen:
                print(warn)

        if not frozen:
            role = "管理员模式（可控制高权限游戏窗口）" if is_admin() else "普通权限（若游戏以管理员运行，请用 --admin 或双击 PetitPad.exe）"
            print(f"权限: {role}")
            print(f"构建: {build_fingerprint()}")
            print("插上手柄即自动识别型号（支持 DualSense / Switch Pro / Xbox 与国产手柄）；F8 暂停 / 恢复，Ctrl+C 退出。")

        tray = TrayIcon(
            on_open=(lambda: _open_app_window(url)) if server is not None else None,
            on_toggle=lambda: hub.set_enabled(not bool(hub.snapshot().get("enabled", True))),
            on_rescan=lambda: threading.Thread(target=hub.rescan, daemon=True).start(),
            on_restart_service=lambda: threading.Thread(target=hub.restart_mapping_service, daemon=True).start(),
            is_enabled=lambda: bool(hub.snapshot().get("enabled", True)),
            on_exit=hub.request_shutdown,
            icon_path=default_icon_path(),
        )
        tray.start()

        try:
            Daemon(hub, fps=args.fps).run()
        finally:
            tray.stop()
            if server is not None:
                server.shutdown()
                server.server_close()
    finally:
        signal_stop.set()
        shutdown_signal.close()
        finished.set()
        clear_instance_info(started_at=written_started_at)
        instance_lock.release()


if __name__ == "__main__":
    main()
