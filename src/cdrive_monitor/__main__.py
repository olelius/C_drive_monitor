"""命令行入口。"""

from __future__ import annotations

import argparse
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
        logger = configure_logging(config.logs_dir)
        lower_process_priority()
        with RunLock(config.lock_path):
            context = MonitorRunner(config, logger).run(args.force_full)
        print(
            f"CDriveMonitor 完成：{context.scan_type}, "
            f"{context.status}, {context.run_id}"
        )
        return 0
    except AlreadyRunningError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except Exception as exc:
        print(f"CDriveMonitor 失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
