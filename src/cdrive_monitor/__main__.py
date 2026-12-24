"""命令行入口。"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .config import load_config
from .monitor import MonitorRunner
from .run_lock import AlreadyRunningError, RunLock
from .utils import configure_logging
from .windows import lower_process_priority


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cdrive_monitor",
        description="只读监控 Windows C 盘空间增长。",
    )
    parser.add_argument(
        "--config",
        type=Path,
        required=True,
        help="monitor.json 的绝对路径。",
    )
    parser.add_argument(
        "--force-full",
        action="store_true",
        help="忽略有效增量状态并执行完整扫描。",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        config = load_config(args.config)
        config.ensure_runtime_directories()
        # 仅影响本次采集进程及其子进程，避免 SQLite 等使用 C 盘的默认临时目录。
        for name in ("TMP", "TEMP", "TMPDIR"):
            os.environ[name] = str(config.work_dir)
        logger = configure_logging(config.logs_dir)
    except Exception as exc:
        print(f"CDriveMonitor 失败：{exc}", file=sys.stderr)
        return 1

    try:
        lower_process_priority()
        with RunLock(config.lock_path):
            logger.info("已取得运行锁，准备检查并备份数据库。")
            context = MonitorRunner(config, logger).run(args.force_full)
        print(
            f"CDriveMonitor 完成：{context.scan_type}, "
            f"{context.status}, {context.run_id}"
        )
        return 0
    except AlreadyRunningError as exc:
        logger.warning("%s", exc)
        return 3
    except Exception as exc:
        logger.exception("CDriveMonitor 失败：%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
