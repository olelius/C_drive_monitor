"""SQLite 架构、状态更新和事务边界。"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .full_scan import aggregate_file_state, record_for_path
from .models import (
    AccessError,
    Change,
    DirectoryUsage,
    FileRecord,
    Finding,
    UsnRecord,
)

SCHEMA_VERSION = 2
USN_REASON_FILE_DELETE = 0x00000200
USN_REASON_RENAME_OLD_NAME = 0x00001000
USN_REASON_RENAME_NEW_NAME = 0x00002000


class IncrementalApplyError(RuntimeError):
    """USN 记录无法安全应用，需要回退完整扫描。"""


def connect_database(path: Path) -> sqlite3.Connection:
    """打开数据库并启用可靠性选项。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = FULL")
    connection.execute("PRAGMA busy_timeout = 30000")
    return connection


def initialize_schema(connection: sqlite3.Connection) -> None:
    """创建当前版本所需的全部表和索引。"""

    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS scan_runs (
            run_id TEXT PRIMARY KEY,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            scan_type TEXT NOT NULL,
            status TEXT NOT NULL,
            volume_used_bytes INTEGER NOT NULL,
            volume_free_bytes INTEGER NOT NULL,
            journal_id TEXT,
            start_usn INTEGER,
            end_usn INTEGER,
            collector_version TEXT NOT NULL,
            coverage_status TEXT NOT NULL DEFAULT 'unknown',
            error_summary TEXT
        );

        CREATE TABLE IF NOT EXISTS file_state (
            path TEXT PRIMARY KEY COLLATE NOCASE,
            file_id TEXT NOT NULL,
            parent_file_id TEXT,
            is_directory INTEGER NOT NULL,
            logical_size INTEGER NOT NULL,
            allocated_size INTEGER,
            attributes INTEGER NOT NULL,
            is_reparse_point INTEGER NOT NULL,
            last_write_time REAL NOT NULL,
            last_seen_run_id TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS file_state_stage (
            path TEXT PRIMARY KEY COLLATE NOCASE,
            file_id TEXT NOT NULL,
            parent_file_id TEXT,
            is_directory INTEGER NOT NULL,
            logical_size INTEGER NOT NULL,
            allocated_size INTEGER,
            attributes INTEGER NOT NULL,
            is_reparse_point INTEGER NOT NULL,
            last_write_time REAL NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_file_state_parent
            ON file_state(parent_file_id);
        CREATE INDEX IF NOT EXISTS idx_file_state_id
            ON file_state(file_id);
        CREATE INDEX IF NOT EXISTS idx_stage_parent
            ON file_state_stage(parent_file_id);
        CREATE INDEX IF NOT EXISTS idx_stage_id
            ON file_state_stage(file_id);

        CREATE TABLE IF NOT EXISTS directory_usage (
            run_id TEXT NOT NULL,
            path TEXT NOT NULL,
            logical_size INTEGER NOT NULL,
            allocated_size INTEGER NOT NULL,
            file_count INTEGER NOT NULL,
            directory_count INTEGER NOT NULL,
            inaccessible_count INTEGER NOT NULL,
            PRIMARY KEY (run_id, path),
            FOREIGN KEY (run_id) REFERENCES scan_runs(run_id)
        );

        CREATE INDEX IF NOT EXISTS idx_directory_usage_path
            ON directory_usage(path);

        CREATE TABLE IF NOT EXISTS findings (
            run_id TEXT NOT NULL,
            path TEXT NOT NULL,
            delta_bytes INTEGER NOT NULL,
            category TEXT NOT NULL,
            recommendation TEXT NOT NULL,
            risk_level TEXT NOT NULL,
            evidence TEXT NOT NULL,
            FOREIGN KEY (run_id) REFERENCES scan_runs(run_id)
        );

        CREATE TABLE IF NOT EXISTS access_errors (
            run_id TEXT NOT NULL,
            path TEXT NOT NULL,
            error_type TEXT NOT NULL,
            message TEXT NOT NULL,
            FOREIGN KEY (run_id) REFERENCES scan_runs(run_id)
        );
        """
    )
    current = connection.execute(
        "SELECT value FROM metadata WHERE key = 'schema_version'"
    ).fetchone()
    if current and int(current["value"]) == 1:
        _migrate_schema_v1_to_v2(connection)
        current = None
    if current and int(current["value"]) != SCHEMA_VERSION:
        raise RuntimeError(
            f"数据库结构版本不兼容：{current['value']} != {SCHEMA_VERSION}"
        )
    connection.execute(
        """
        INSERT INTO metadata(key, value) VALUES('schema_version', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (str(SCHEMA_VERSION),),
    )
    connection.commit()


def _migrate_schema_v1_to_v2(connection: sqlite3.Connection) -> None:
    """把按文件 ID 唯一的旧表迁移为按路径唯一，等待完整扫描补齐硬链接。"""

    with connection:
        connection.executescript(
            """
            DROP INDEX IF EXISTS idx_file_state_parent;
            DROP INDEX IF EXISTS idx_file_state_path;
            DROP INDEX IF EXISTS idx_file_state_id;
            DROP INDEX IF EXISTS idx_stage_parent;
            DROP INDEX IF EXISTS idx_stage_id;

            ALTER TABLE file_state RENAME TO file_state_v1;
            ALTER TABLE file_state_stage RENAME TO file_state_stage_v1;

            CREATE TABLE file_state (
                path TEXT PRIMARY KEY COLLATE NOCASE,
                file_id TEXT NOT NULL,
                parent_file_id TEXT,
                is_directory INTEGER NOT NULL,
                logical_size INTEGER NOT NULL,
                allocated_size INTEGER,
                attributes INTEGER NOT NULL,
                is_reparse_point INTEGER NOT NULL,
                last_write_time REAL NOT NULL,
                last_seen_run_id TEXT NOT NULL
            );

            CREATE TABLE file_state_stage (
                path TEXT PRIMARY KEY COLLATE NOCASE,
                file_id TEXT NOT NULL,
                parent_file_id TEXT,
                is_directory INTEGER NOT NULL,
                logical_size INTEGER NOT NULL,
                allocated_size INTEGER,
                attributes INTEGER NOT NULL,
                is_reparse_point INTEGER NOT NULL,
                last_write_time REAL NOT NULL
            );

            INSERT INTO file_state(
                path, file_id, parent_file_id, is_directory,
                logical_size, allocated_size, attributes,
                is_reparse_point, last_write_time, last_seen_run_id
            )
            SELECT path, file_id, parent_file_id, is_directory,
                   logical_size, allocated_size, attributes,
                   is_reparse_point, last_write_time, last_seen_run_id
            FROM file_state_v1;

            DROP TABLE file_state_v1;
            DROP TABLE file_state_stage_v1;

            CREATE INDEX idx_file_state_parent ON file_state(parent_file_id);
            CREATE INDEX idx_file_state_id ON file_state(file_id);
            CREATE INDEX idx_stage_parent ON file_state_stage(parent_file_id);
            CREATE INDEX idx_stage_id ON file_state_stage(file_id);
            """
        )


def integrity_ok(connection: sqlite3.Connection) -> bool:
    """执行 SQLite 完整性检查。"""

    row = connection.execute("PRAGMA integrity_check").fetchone()
    return bool(row and row[0] == "ok")


def backup_database(
    connection: sqlite3.Connection,
    database_path: Path,
    backups_dir: Path,
    max_backup_count: int,
) -> Path | None:
    """在变更前创建一致性备份，并清理超出保留数的旧备份。"""

    if not database_path.exists() or database_path.stat().st_size == 0:
        return None
    backups_dir.mkdir(parents=True, exist_ok=True)
    destination = backups_dir / f"monitor-{datetime.now():%Y%m%d-%H%M%S}.db"
    backup_connection = sqlite3.connect(destination)
    try:
        connection.backup(backup_connection)
    finally:
        backup_connection.close()
    backups = sorted(
        backups_dir.glob("monitor-*.db"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )
    for stale in backups[max_backup_count:]:
        stale.unlink(missing_ok=True)
    return destination


def begin_run(
    connection: sqlite3.Connection,
    run_id: str,
    started_at: str,
    scan_type: str,
    volume_used: int,
    volume_free: int,
    collector_version: str,
    journal_id: int | None,
    start_usn: int | None,
) -> None:
    """先持久化 running 记录，使中断可被下一次运行发现。"""

    connection.execute(
        """
        INSERT INTO scan_runs(
            run_id, started_at, scan_type, status,
            volume_used_bytes, volume_free_bytes,
            journal_id, start_usn, collector_version
        ) VALUES (?, ?, ?, 'running', ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            started_at,
            scan_type,
            volume_used,
            volume_free,
            str(journal_id) if journal_id is not None else None,
            start_usn,
            collector_version,
        ),
    )
    connection.commit()


def mark_run_failed(
    connection: sqlite3.Connection, run_id: str, finished_at: str, message: str
) -> None:
    """记录失败，但不更改文件状态或有效报告。"""

    connection.execute(
        """
        UPDATE scan_runs
        SET status = 'failed', finished_at = ?, error_summary = ?
        WHERE run_id = ?
        """,
        (finished_at, message[:2000], run_id),
    )
    connection.commit()


def has_incomplete_run(connection: sqlite3.Connection) -> bool:
    """判断最近是否存在未正常提交的运行。"""

    row = connection.execute(
        "SELECT 1 FROM scan_runs WHERE status = 'running' LIMIT 1"
    ).fetchone()
    return row is not None


def close_incomplete_runs(
    connection: sqlite3.Connection, finished_at: str
) -> int:
    """把上次遗留的 running 记录标记为失败，避免永久污染健康状态。"""

    cursor = connection.execute(
        """
        UPDATE scan_runs
        SET status = 'failed', finished_at = ?,
            error_summary = '进程结束前未正常提交'
        WHERE status = 'running'
        """,
        (finished_at,),
    )
    connection.commit()
    return int(cursor.rowcount)


def last_successful_run_id(connection: sqlite3.Connection) -> str | None:
    """取得最近有效运行标识。"""

    row = connection.execute(
        """
        SELECT run_id FROM scan_runs
        WHERE status IN ('success', 'partial')
        ORDER BY finished_at DESC LIMIT 1
        """
    ).fetchone()
    return str(row["run_id"]) if row else None


def prepare_stage(connection: sqlite3.Connection) -> None:
    """清空完整扫描的隔离暂存表。"""

    connection.execute("DELETE FROM file_state_stage")
    connection.commit()


def insert_stage_records(
    connection: sqlite3.Connection, records: Iterable[FileRecord]
) -> None:
    """批量写入完整扫描暂存状态。"""

    connection.executemany(
        """
        INSERT OR REPLACE INTO file_state_stage(
            path, file_id, parent_file_id, is_directory,
            logical_size, allocated_size, attributes,
            is_reparse_point, last_write_time
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            (
                item.path,
                item.file_id,
                item.parent_file_id,
                int(item.is_directory),
                item.logical_size,
                item.allocated_size,
                item.attributes,
                int(item.is_reparse_point),
                item.last_write_time,
            )
            for item in records
        ),
    )
    connection.commit()


def stage_changes(connection: sqlite3.Connection) -> list[Change]:
    """比较暂存表与上一份有效文件状态。"""

    rows = connection.execute(
        """
        SELECT s.path, s.is_directory,
               COALESCE(
                   f.logical_size,
                   (SELECT old.logical_size FROM file_state AS old
                    WHERE old.file_id = s.file_id LIMIT 1),
                   0
               ) AS old_size,
               s.logical_size AS new_size
        FROM file_state_stage AS s
        LEFT JOIN file_state AS f ON f.path = s.path
        WHERE s.logical_size != COALESCE(
                  f.logical_size,
                  (SELECT old.logical_size FROM file_state AS old
                   WHERE old.file_id = s.file_id LIMIT 1),
                  0
              )
        UNION ALL
        SELECT f.path, f.is_directory, f.logical_size AS old_size, 0 AS new_size
        FROM file_state AS f
        LEFT JOIN file_state_stage AS s ON s.path = f.path
        WHERE s.path IS NULL
          AND NOT EXISTS(
              SELECT 1 FROM file_state_stage AS moved
              WHERE moved.file_id = f.file_id
          )
        """
    ).fetchall()
    return [
        Change(
            path=str(row["path"]),
            is_directory=bool(row["is_directory"]),
            delta_bytes=int(row["new_size"]) - int(row["old_size"]),
            old_size=int(row["old_size"]),
            new_size=int(row["new_size"]),
        )
        for row in rows
    ]


def directory_changes(
    connection: sqlite3.Connection,
    previous_run_id: str | None,
    usage: list[DirectoryUsage],
) -> list[Change]:
    """比较目录聚合结果与上一份有效运行。"""

    previous: dict[str, int] = {}
    if previous_run_id:
        previous = {
            str(row["path"]): int(row["logical_size"])
            for row in connection.execute(
                """
                SELECT path, logical_size FROM directory_usage
                WHERE run_id = ?
                """,
                (previous_run_id,),
            )
        }
    current = {item.path: item.logical_size for item in usage}
    paths = current.keys() | previous.keys()
    return [
        Change(
            path=path,
            is_directory=True,
            delta_bytes=current.get(path, 0) - previous.get(path, 0),
            old_size=previous.get(path, 0),
            new_size=current.get(path, 0),
        )
        for path in paths
        if current.get(path, 0) != previous.get(path, 0)
    ]


def _row_to_record(row: sqlite3.Row) -> FileRecord:
    return FileRecord(
        file_id=str(row["file_id"]),
        parent_file_id=(
            str(row["parent_file_id"])
            if row["parent_file_id"] is not None
            else None
        ),
        path=str(row["path"]),
        is_directory=bool(row["is_directory"]),
        logical_size=int(row["logical_size"]),
        allocated_size=(
            int(row["allocated_size"])
            if row["allocated_size"] is not None
            else None
        ),
        attributes=int(row["attributes"]),
        is_reparse_point=bool(row["is_reparse_point"]),
        last_write_time=float(row["last_write_time"]),
    )


def load_file_state(connection: sqlite3.Connection) -> list[FileRecord]:
    """读取当前文件状态，用于增量后的内存聚合。"""

    return [
        _row_to_record(row)
        for row in connection.execute("SELECT * FROM file_state")
    ]


def _upsert_file(
    connection: sqlite3.Connection, record: FileRecord, run_id: str
) -> None:
    connection.execute(
        """
        INSERT INTO file_state(
            path, file_id, parent_file_id, is_directory, logical_size,
            allocated_size, attributes, is_reparse_point,
            last_write_time, last_seen_run_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(path) DO UPDATE SET
            file_id = excluded.file_id,
            parent_file_id = excluded.parent_file_id,
            is_directory = excluded.is_directory,
            logical_size = excluded.logical_size,
            allocated_size = excluded.allocated_size,
            attributes = excluded.attributes,
            is_reparse_point = excluded.is_reparse_point,
            last_write_time = excluded.last_write_time,
            last_seen_run_id = excluded.last_seen_run_id
        """,
        (
            record.path,
            record.file_id,
            record.parent_file_id,
            int(record.is_directory),
            record.logical_size,
            record.allocated_size,
            record.attributes,
            int(record.is_reparse_point),
            record.last_write_time,
            run_id,
        ),
    )


def _replace_descendant_prefix(
    connection: sqlite3.Connection, old_path: str, new_path: str, run_id: str
) -> None:
    """目录移动后同步更新数据库中后代路径。"""

    prefix_length = len(old_path) + 1
    connection.execute(
        """
        UPDATE file_state
        SET path = ? || substr(path, ?), last_seen_run_id = ?
        WHERE path LIKE ? ESCAPE '\\'
        """,
        (
            new_path,
            prefix_length,
            run_id,
            old_path.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            + "\\\\%",
        ),
    )


def apply_usn_records(
    connection: sqlite3.Connection,
    records: list[UsnRecord],
    run_id: str,
) -> list[Change]:
    """在当前事务中应用 USN 记录；无法解析时抛出并回滚。"""

    original: dict[str, FileRecord | None] = {}
    rename_old_paths: dict[str, str] = {}
    for event in records:
        rows = connection.execute(
            "SELECT * FROM file_state WHERE file_id = ? ORDER BY path",
            (event.file_id,),
        ).fetchall()
        row = rows[0] if rows else None
        existing = _row_to_record(row) if row else None
        original_key = existing.path if existing else f"id:{event.file_id}"
        original.setdefault(original_key, existing)

        if event.reason & USN_REASON_RENAME_OLD_NAME and not (
            event.reason & USN_REASON_RENAME_NEW_NAME
        ):
            parent_row = connection.execute(
                "SELECT path FROM file_state WHERE file_id = ? LIMIT 1",
                (event.parent_file_id,),
            ).fetchone()
            if parent_row:
                rename_old_paths[event.file_id] = str(
                    Path(str(parent_row["path"])) / event.name
                )
            continue

        parent_row = connection.execute(
            "SELECT path FROM file_state WHERE file_id = ? LIMIT 1",
            (event.parent_file_id,),
        ).fetchone()
        candidate: Path | None = None
        if event.reason & USN_REASON_RENAME_NEW_NAME or existing is None:
            if parent_row:
                candidate = Path(str(parent_row["path"])) / event.name
        elif existing:
            candidate = next(
                (Path(item["path"]) for item in rows if Path(item["path"]).exists()),
                Path(existing.path),
            )

        if candidate is None:
            if event.reason & USN_REASON_FILE_DELETE:
                if existing:
                    _delete_record(connection, existing)
                continue
            raise IncrementalApplyError(
                f"无法解析 USN 路径：file_id={event.file_id}, name={event.name}"
            )

        if not candidate.exists():
            if event.reason & USN_REASON_FILE_DELETE:
                delete_path = None
                if parent_row:
                    delete_path = Path(str(parent_row["path"])) / event.name
                delete_row = (
                    connection.execute(
                        "SELECT * FROM file_state WHERE path = ?",
                        (str(delete_path),),
                    ).fetchone()
                    if delete_path
                    else row
                )
                if delete_row:
                    _delete_record(connection, _row_to_record(delete_row))
                continue
            # 记录可能在同一批次内创建后又删除，最终状态应为不存在。
            if existing is None:
                continue
            if Path(existing.path).exists():
                candidate = Path(existing.path)
            else:
                raise IncrementalApplyError(f"USN 当前路径不存在：{candidate}")

        try:
            current = record_for_path(candidate, event.parent_file_id)
        except OSError as exc:
            raise IncrementalApplyError(
                f"无法读取 USN 变更对象：{candidate}: {exc}"
            ) from exc

        if current.file_id != event.file_id:
            raise IncrementalApplyError(
                f"文件标识不一致：USN={event.file_id}, 当前={current.file_id}"
            )
        renamed_from = rename_old_paths.pop(event.file_id, None)
        if renamed_from:
            renamed_row = connection.execute(
                "SELECT * FROM file_state WHERE path = ?", (renamed_from,)
            ).fetchone()
            existing = _row_to_record(renamed_row) if renamed_row else existing
        if existing and existing.is_directory and existing.path != current.path:
            _replace_descendant_prefix(
                connection, existing.path, current.path, run_id
            )
        if existing and existing.path != current.path:
            connection.execute(
                "DELETE FROM file_state WHERE path = ?", (existing.path,)
            )
        _upsert_file(connection, current, run_id)
        if not current.is_directory:
            connection.execute(
                """
                UPDATE file_state
                SET logical_size = ?, allocated_size = ?,
                    attributes = ?, last_write_time = ?,
                    last_seen_run_id = ?
                WHERE file_id = ?
                """,
                (
                    current.logical_size,
                    current.allocated_size,
                    current.attributes,
                    current.last_write_time,
                    run_id,
                    current.file_id,
                ),
            )

    changes: list[Change] = []
    for original_key, old in original.items():
        row = connection.execute(
            "SELECT * FROM file_state WHERE file_id = ? LIMIT 1",
            (
                old.file_id
                if old
                else original_key.removeprefix("id:"),
            ),
        ).fetchone()
        current = _row_to_record(row) if row else None
        old_size = old.logical_size if old else 0
        new_size = current.logical_size if current else 0
        if old_size != new_size or (old and current and old.path != current.path):
            changes.append(
                Change(
                    path=current.path if current else old.path,  # type: ignore[union-attr]
                    is_directory=(
                        current.is_directory if current else old.is_directory  # type: ignore[union-attr]
                    ),
                    delta_bytes=new_size - old_size,
                    old_size=old_size,
                    new_size=new_size,
                )
            )
    return changes


def _delete_record(connection: sqlite3.Connection, existing: FileRecord) -> None:
    """删除对象；目录删除同时清除已知后代。"""

    if existing.is_directory:
        escaped = (
            existing.path.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        connection.execute(
            "DELETE FROM file_state WHERE path LIKE ? ESCAPE '\\'",
            (escaped + "\\\\%",),
        )
    connection.execute(
        "DELETE FROM file_state WHERE file_id = ?", (existing.file_id,)
    )


def prior_inaccessible_counts(
    connection: sqlite3.Connection, previous_run_id: str | None
) -> dict[str, int]:
    """延续上次完整覆盖缺口，直到下一次完整扫描刷新。"""

    if not previous_run_id:
        return {}
    return {
        str(row["path"]): int(row["inaccessible_count"])
        for row in connection.execute(
            """
            SELECT path, inaccessible_count FROM directory_usage
            WHERE run_id = ? AND inaccessible_count > 0
            """,
            (previous_run_id,),
        )
    }


def aggregate_current_state(
    connection: sqlite3.Connection, previous_run_id: str | None
) -> list[DirectoryUsage]:
    """重建当前目录聚合，并保留已知覆盖缺口。"""

    return aggregate_file_state(
        load_file_state(connection),
        prior_inaccessible_counts(connection, previous_run_id),
    )


def commit_full_scan(
    connection: sqlite3.Connection,
    run_id: str,
    finished_at: str,
    end_usn: int | None,
    coverage_status: str,
    directory_usage: list[DirectoryUsage],
    findings: list[Finding],
    access_errors: list[AccessError],
    partial: bool,
) -> None:
    """原子替换完整状态并提交报告数据。"""

    with connection:
        connection.execute("DELETE FROM file_state")
        connection.execute(
            """
            INSERT INTO file_state(
                path, file_id, parent_file_id, is_directory,
                logical_size, allocated_size, attributes,
                is_reparse_point, last_write_time, last_seen_run_id
            )
            SELECT path, file_id, parent_file_id, is_directory,
                   logical_size, allocated_size, attributes,
                   is_reparse_point, last_write_time, ?
            FROM file_state_stage
            """,
            (run_id,),
        )
        _insert_run_outputs(
            connection,
            run_id,
            directory_usage,
            findings,
            access_errors,
        )
        connection.execute(
            """
            UPDATE scan_runs
            SET status = ?, finished_at = ?, end_usn = ?,
                coverage_status = ?, error_summary = ?
            WHERE run_id = ?
            """,
            (
                "partial" if partial else "success",
                finished_at,
                end_usn,
                coverage_status,
                (
                    f"{len(access_errors)} 个路径无法读取"
                    if access_errors
                    else None
                ),
                run_id,
            ),
        )
        connection.execute("DELETE FROM file_state_stage")


def commit_incremental_scan(
    connection: sqlite3.Connection,
    run_id: str,
    finished_at: str,
    end_usn: int,
    directory_usage: list[DirectoryUsage],
    findings: list[Finding],
) -> None:
    """提交已经在同一事务中应用的增量状态。"""

    _insert_run_outputs(connection, run_id, directory_usage, findings, [])
    connection.execute(
        """
        UPDATE scan_runs
        SET status = 'success', finished_at = ?, end_usn = ?,
            coverage_status = 'continuous'
        WHERE run_id = ?
        """,
        (finished_at, end_usn, run_id),
    )


def _insert_run_outputs(
    connection: sqlite3.Connection,
    run_id: str,
    directory_usage: list[DirectoryUsage],
    findings: list[Finding],
    access_errors: list[AccessError],
) -> None:
    connection.executemany(
        """
        INSERT INTO directory_usage(
            run_id, path, logical_size, allocated_size,
            file_count, directory_count, inaccessible_count
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            (
                run_id,
                item.path,
                item.logical_size,
                item.allocated_size,
                item.file_count,
                item.directory_count,
                item.inaccessible_count,
            )
            for item in directory_usage
        ),
    )
    connection.executemany(
        """
        INSERT INTO findings(
            run_id, path, delta_bytes, category,
            recommendation, risk_level, evidence
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            (
                run_id,
                item.path,
                item.delta_bytes,
                item.category,
                item.recommendation,
                item.risk_level,
                item.evidence,
            )
            for item in findings
        ),
    )
    connection.executemany(
        """
        INSERT INTO access_errors(run_id, path, error_type, message)
        VALUES (?, ?, ?, ?)
        """,
        (
            (run_id, item.path, item.error_type, item.message)
            for item in access_errors
        ),
    )
