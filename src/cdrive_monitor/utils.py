"""通用文件、时间和日志工具。"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any


def configure_logging(logs_dir: Path) -> logging.Logger:
    """配置同时写控制台和项目日志的记录器。"""

    logs_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("cdrive_monitor")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"
    )

    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    logger.addHandler(stream)

    file_handler = logging.FileHandler(
        logs_dir / f"monitor-{datetime.now():%Y-%m-%d}.log",
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    return logger


def atomic_write_text(path: Path, content: str) -> None:
    """在同一目录写临时文件后原子替换目标。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_write_json(path: Path, value: Any) -> None:
    """以 UTF-8 原子写入 JSON。"""

    atomic_write_text(
        path,
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )


def load_json(path: Path) -> dict[str, Any] | None:
    """读取 JSON；文件不存在时返回空值。"""

    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def format_bytes(value: int | None) -> str:
    """把字节数格式化为适合报告阅读的文本。"""

    if value is None:
        return "未知"
    sign = "-" if value < 0 else ""
    size = float(abs(value))
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    unit = units[0]
    for unit in units:
        if size < 1024 or unit == units[-1]:
            break
        size /= 1024
    return f"{sign}{size:.2f} {unit}"


def utc_now_iso() -> str:
    """返回包含时区的当前时间。"""

    return datetime.now().astimezone().isoformat(timespec="seconds")
