"""配置加载、路径解析与安全校验。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class MonitorConfig:
    """解析后的监控配置。"""

    project_root: Path
    scan_root: Path
    database_path: Path
    state_path: Path
    reports_dir: Path
    exports_dir: Path
    logs_dir: Path
    work_dir: Path
    backups_dir: Path
    classification_rules_path: Path
    full_scan_weekday: int
    top_growth_count: int
    top_decrease_count: int
    max_backup_count: int
    max_access_errors_in_report: int
    max_incremental_records: int

    @property
    def lock_path(self) -> Path:
        """返回运行锁路径。"""

        return self.work_dir / "monitor.lock"

    def ensure_runtime_directories(self) -> None:
        """创建所有允许写入的项目内运行目录。"""

        for path in (
            self.database_path.parent,
            self.state_path.parent,
            self.reports_dir,
            self.reports_dir / "history",
            self.exports_dir,
            self.logs_dir,
            self.work_dir,
            self.backups_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


def _resolve_project_path(project_root: Path, raw_value: str) -> Path:
    """解析路径并确保它没有逃逸出项目目录。"""

    candidate = Path(os.path.expandvars(raw_value))
    if not candidate.is_absolute():
        candidate = project_root / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(project_root)
    except ValueError as exc:
        raise ValueError(f"运行数据路径必须位于项目目录内：{resolved}") from exc
    return resolved


def load_config(config_path: Path) -> MonitorConfig:
    """从 JSON 文件加载并验证配置。"""

    config_path = config_path.resolve()
    project_root = config_path.parent.parent.resolve()
    raw: dict[str, Any] = json.loads(config_path.read_text(encoding="utf-8"))

    scan_root = Path(os.path.expandvars(str(raw["scan_root"])))
    if not scan_root.is_absolute():
        raise ValueError("scan_root 必须是绝对路径。")
    scan_root = scan_root.resolve()
    if scan_root.anchor.lower() != str(scan_root).lower():
        raise ValueError("正式监控的 scan_root 必须是卷根目录，例如 C:\\。")
    if scan_root.drive.upper() != "C:":
        raise ValueError("安全策略只允许正式配置扫描 C:\\。")

    weekday = int(raw.get("full_scan_weekday", 6))
    if weekday not in range(7):
        raise ValueError("full_scan_weekday 必须在 0 到 6 之间。")

    return MonitorConfig(
        project_root=project_root,
        scan_root=scan_root,
        database_path=_resolve_project_path(project_root, raw["database_path"]),
        state_path=_resolve_project_path(project_root, raw["state_path"]),
        reports_dir=_resolve_project_path(project_root, raw["reports_dir"]),
        exports_dir=_resolve_project_path(project_root, raw["exports_dir"]),
        logs_dir=_resolve_project_path(project_root, raw["logs_dir"]),
        work_dir=_resolve_project_path(project_root, raw["work_dir"]),
        backups_dir=_resolve_project_path(project_root, raw["backups_dir"]),
        classification_rules_path=_resolve_project_path(
            project_root, raw["classification_rules_path"]
        ),
        full_scan_weekday=weekday,
        top_growth_count=int(raw.get("top_growth_count", 20)),
        top_decrease_count=int(raw.get("top_decrease_count", 10)),
        max_backup_count=int(raw.get("max_backup_count", 7)),
        max_access_errors_in_report=int(
            raw.get("max_access_errors_in_report", 50)
        ),
        max_incremental_records=int(raw.get("max_incremental_records", 500000)),
    )
