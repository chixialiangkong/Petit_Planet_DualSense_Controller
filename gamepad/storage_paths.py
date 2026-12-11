"""持久化配置的统一路径解析。

打包版把 bindings.json / config.json / haptics.json 从 exe 同目录迁到
``%LOCALAPPDATA%/PetitPad``（非 Windows 回退到临时目录）：

- 多个 exe 副本（下载目录、桌面、旧版本）共用同一份配置，改键不再因为
  "写进 A 副本旁、重开 B 副本" 而看起来恢复默认；
- 下载目录 / Program Files 等位置常有写入限制，LOCALAPPDATA 是当前用户的
  私有可写目录，不会出现保存静默失败；
- 首次启动时把 exe 旁的旧文件复制过去（保留旧文件，不删），已存在的目标
  绝不覆盖，避免新版本的配置被旧文件回滚。

源码运行（``python -m gamepad``）仍用项目根目录，保持开发 / 测试行为不变。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

APP_DIR_NAME = "PetitPad"


def user_data_dir() -> Path:
    """当前用户的 PetitPad 配置目录（不创建）。"""
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return Path(base) / APP_DIR_NAME


def _legacy_dir() -> Path:
    """旧版（exe 同目录 / 项目根目录）配置所在目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def persistent_path(filename: str) -> Path:
    """解析配置文件的实际读写路径，必要时迁移旧文件。

    源码模式直接返回项目根目录下的文件；打包模式返回用户数据目录下的文件，
    并在目标不存在、旧位置存在时复制旧文件。目录不可写时回退旧路径，绝不
    让路径问题阻断启动。
    """
    legacy = _legacy_dir() / filename
    if not getattr(sys, "frozen", False):
        return legacy

    target_dir = user_data_dir()
    target = target_dir / filename
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        probe = target_dir / f".{filename}.write-test"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError:
        # 用户目录不可用（权限 / 磁盘异常）：退回旧行为，保证程序仍能启动。
        return legacy

    if not target.exists() and legacy.is_file():
        try:
            shutil.copy2(legacy, target)
        except OSError:
            # 迁移失败不阻断：本轮继续用旧文件，下次启动再试。
            return legacy
    return target
