"""一次完整 CDriveMonitor 运行的编排逻辑。"""

from __future__ import annotations

import logging
import shutil
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .classifier import Classifier
from .config import MonitorConfig
from .database import (
    IncrementalApplyError,
    aggregate_current_state,
    apply_usn_records,
    backup_database,
    begin_run,
    commit_full_scan,
    commit_incremental_scan,
    connect_database,
    close_incomplete_runs,
    directory_changes,
    has_incomplete_run,
    initialize_schema,
    insert_stage_records,
    integrity_ok,
    last_successful_run_id,
    mark_run_failed,
    prepare_stage,
    stage_changes,
)
from .full_scan import scan_tree
from .models import AccessError, Change, JournalState, ScanResult
from .report import ReportContext, write_reports
from .usn_scan import (
    IncrementalBatch,
    IncrementalUnavailable,
    collect_incremental,
    validate_continuity,
)
from .utils import atomic_write_json, load_json, utc_now_iso
from .windows import get_volume_serial, query_usn_journal


class MonitorRunner:
    """遵守只读边界的扫描、提交和报告编排器。"""

    def __init__(self, config: MonitorConfig, logger: logging.Logger) -> None:
        self.config = config
        self.logger = logger
        self.classifier = Classifier(config.classification_rules_path)

    def run(self, force_full: bool = False) -> ReportContext:
        """选择扫描模式，失败时不覆盖上一份有效报告。"""

        connection = connect_database(self.config.database_path)
        try:
            initialize_schema(connection)
            if not integrity_ok(connection):
                raise RuntimeError("SQLite 完整性检查失败，已停止写入。")

            previous_run_id = last_successful_run_id(connection)
            previous_volume_used = self._previous_volume_used(
                connection, previous_run_id
            )
            incomplete = has_incomplete_run(connection)
            if incomplete:
                closed = close_incomplete_runs(connection, utc_now_iso())
                self.logger.warning("已关闭 %s 条未正常提交的历史运行记录。", closed)
            backup_database(
                connection,
                self.config.database_path,
                self.config.backups_dir,
                self.config.max_backup_count,
            )

            state = load_json(self.config.state_path)
            volume_serial = get_volume_serial(self.config.scan_root.drive)
            reason, incremental = self._choose_mode(
                state, volume_serial, force_full, incomplete
            )
            self.logger.info("扫描模式：%s（%s）", "增量" if incremental else "完整", reason)

            if incremental:
                try:
                    batch = collect_incremental(
                        self.config.scan_root.drive,
                        state or {},
                        volume_serial,
                        self.config.max_incremental_records,
                    )
                    return self._run_incremental(
                        connection,
                        batch,
                        volume_serial,
                        previous_run_id,
                        previous_volume_used,
                    )
                except (IncrementalUnavailable, IncrementalApplyError, OSError, RuntimeError) as exc:
                    self.logger.warning("增量扫描不安全，回退完整扫描：%s", exc)

            return self._run_full(
                connection,
                volume_serial,
                previous_run_id,
                previous_volume_used,
                fallback_reason=reason,
            )
        finally:
            connection.close()

    def _choose_mode(
        self,
        state: dict[str, Any] | None,
        volume_serial: int,
        force_full: bool,
        incomplete: bool,
    ) -> tuple[str, bool]:
        if force_full:
            return "用户强制完整扫描", False
        if incomplete:
            return "检测到上一次未正常提交", False
        if datetime.now().weekday() == self.config.full_scan_weekday:
            return "每周完整校准", False
        try:
            journal = query_usn_journal(self.config.scan_root.drive)
            validate_continuity(state, journal, volume_serial)
        except (IncrementalUnavailable, OSError) as exc:
            return str(exc), False
        return "USN Journal 连续且状态有效", True

    @staticmethod
    def _previous_volume_used(
        connection: sqlite3.Connection, run_id: str | None
    ) -> int | None:
        if not run_id:
            return None
        row = connection.execute(
            "SELECT volume_used_bytes FROM scan_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        return int(row["volume_used_bytes"]) if row else None

    def _volume_usage(self) -> tuple[int, int, int]:
        usage = shutil.disk_usage(self.config.scan_root)
        return usage.total, usage.used, usage.free

    def _run_full(
        self,
        connection: sqlite3.Connection,
        volume_serial: int,
        previous_run_id: str | None,
        previous_volume_used: int | None,
        fallback_reason: str,
    ) -> ReportContext:
        run_id = uuid.uuid4().hex
        started_at = utc_now_iso()
        total, used, free = self._volume_usage()
        journal_before: JournalState | None = None
        try:
            journal_before = query_usn_journal(self.config.scan_root.drive)
        except OSError as exc:
            self.logger.warning("无法读取 USN 状态，完整扫描仍会继续：%s", exc)

        begin_run(
            connection,
            run_id,
            started_at,
            "full",
            used,
            free,
            __version__,
            journal_before.journal_id if journal_before else None,
            journal_before.next_usn if journal_before else None,
        )
        try:
            prepare_stage(connection)
            staged_count = 0

            def writer(records: list[Any]) -> None:
                nonlocal staged_count
                insert_stage_records(connection, records)
                staged_count += len(records)
                if staged_count % 100000 < len(records):
                    self.logger.info("完整扫描已暂存 %s 个对象。", staged_count)

            scan_result = scan_tree(self.config.scan_root, writer)
            file_changes = stage_changes(connection)
            directory_delta = directory_changes(
                connection, previous_run_id, scan_result.directory_usage
            )
            findings = self.classifier.classify_growth(directory_delta)

            journal_after: JournalState | None = None
            if journal_before:
                journal_after = query_usn_journal(self.config.scan_root.drive)
            journal_consistent = bool(
                journal_before
                and journal_after
                and journal_before.journal_id == journal_after.journal_id
            )
            coverage = (
                "consistent"
                if journal_consistent
                and journal_before.next_usn == journal_after.next_usn
                else "approximate-window-replayed"
                if journal_consistent
                else "full-no-continuous-usn"
            )
            committed_usn = (
                journal_before.next_usn if journal_consistent else None
            )
            finished_at = utc_now_iso()
            partial = bool(scan_result.access_errors)
            commit_full_scan(
                connection,
                run_id,
                finished_at,
                committed_usn,
                coverage,
                scan_result.directory_usage,
                findings,
                scan_result.access_errors,
                partial,
            )
            if journal_consistent and committed_usn is not None:
                self._save_state(
                    run_id,
                    finished_at,
                    volume_serial,
                    journal_before,
                    committed_usn,
                )
            else:
                self.config.state_path.unlink(missing_ok=True)

            context = self._context(
                run_id=run_id,
                started_at=started_at,
                finished_at=finished_at,
                scan_type="full",
                status="partial" if partial else "success",
                coverage_status=coverage,
                total=total,
                used=used,
                free=free,
                previous_volume_used=previous_volume_used,
                journal=journal_after or journal_before,
                file_changes=file_changes,
                directory_delta=directory_delta,
                findings=findings,
                access_errors=scan_result.access_errors,
                scan_result=scan_result,
            )
            self._write_reports(context)
            self.logger.info(
                "完整扫描完成：文件 %s，目录 %s，访问错误 %s；原因：%s",
                scan_result.file_count,
                scan_result.directory_count,
                len(scan_result.access_errors),
                fallback_reason,
            )
            return context
        except Exception as exc:
            mark_run_failed(connection, run_id, utc_now_iso(), str(exc))
            raise

    def _run_incremental(
        self,
        connection: sqlite3.Connection,
        batch: IncrementalBatch,
        volume_serial: int,
        previous_run_id: str | None,
        previous_volume_used: int | None,
    ) -> ReportContext:
        run_id = uuid.uuid4().hex
        started_at = utc_now_iso()
        total, used, free = self._volume_usage()
        begin_run(
            connection,
            run_id,
            started_at,
            "incremental",
            used,
            free,
            __version__,
            batch.journal.journal_id,
            batch.start_usn,
        )
        try:
            connection.execute("BEGIN IMMEDIATE")
            file_changes = apply_usn_records(connection, batch.records, run_id)
            usage = aggregate_current_state(connection, previous_run_id)
            directory_delta = directory_changes(
                connection, previous_run_id, usage
            )
            findings = self.classifier.classify_growth(directory_delta)
            finished_at = utc_now_iso()
            commit_incremental_scan(
                connection,
                run_id,
                finished_at,
                batch.end_usn,
                usage,
                findings,
            )
            connection.commit()
            self._save_state(
                run_id,
                finished_at,
                volume_serial,
                batch.journal,
                batch.end_usn,
            )
            file_count = connection.execute(
                "SELECT COUNT(*) FROM file_state WHERE is_directory = 0"
            ).fetchone()[0]
            directory_count = connection.execute(
                "SELECT COUNT(*) FROM file_state WHERE is_directory = 1"
            ).fetchone()[0]
            reparse_count = connection.execute(
                "SELECT COUNT(*) FROM file_state WHERE is_reparse_point = 1"
            ).fetchone()[0]
            scan_result = ScanResult(
                directory_usage=usage,
                file_count=int(file_count),
                directory_count=int(directory_count),
                reparse_point_count=int(reparse_count),
            )
            context = self._context(
                run_id=run_id,
                started_at=started_at,
                finished_at=finished_at,
                scan_type="incremental",
                status="success",
                coverage_status="continuous",
                total=total,
                used=used,
                free=free,
                previous_volume_used=previous_volume_used,
                journal=batch.journal,
                file_changes=file_changes,
                directory_delta=directory_delta,
                findings=findings,
                access_errors=[],
                scan_result=scan_result,
            )
            self._write_reports(context)
            self.logger.info(
                "增量扫描完成：读取 %s 条 USN 记录，游标 %s -> %s",
                len(batch.records),
                batch.start_usn,
                batch.end_usn,
            )
            return context
        except Exception:
            connection.rollback()
            mark_run_failed(connection, run_id, utc_now_iso(), "增量应用失败")
            raise

    def _save_state(
        self,
        run_id: str,
        finished_at: str,
        volume_serial: int,
        journal: JournalState,
        next_usn: int,
    ) -> None:
        atomic_write_json(
            self.config.state_path,
            {
                "schema_version": 1,
                "collector_version": __version__,
                "volume_serial": volume_serial,
                "journal_id": journal.journal_id,
                "next_usn": next_usn,
                "last_run_id": run_id,
                "last_success_at": finished_at,
            },
        )

    def _context(
        self,
        *,
        run_id: str,
        started_at: str,
        finished_at: str,
        scan_type: str,
        status: str,
        coverage_status: str,
        total: int,
        used: int,
        free: int,
        previous_volume_used: int | None,
        journal: JournalState | None,
        file_changes: list[Change],
        directory_delta: list[Change],
        findings: list[Any],
        access_errors: list[AccessError],
        scan_result: ScanResult,
    ) -> ReportContext:
        return ReportContext(
            run_id=run_id,
            started_at=started_at,
            finished_at=finished_at,
            scan_type=scan_type,
            status=status,
            coverage_status=coverage_status,
            volume_total_bytes=total,
            volume_used_bytes=used,
            volume_free_bytes=free,
            volume_used_delta_bytes=(
                used - previous_volume_used
                if previous_volume_used is not None
                else None
            ),
            journal=journal,
            file_changes=file_changes,
            directory_changes=directory_delta,
            findings=findings,
            access_errors=access_errors,
            file_count=scan_result.file_count,
            directory_count=scan_result.directory_count,
            reparse_point_count=scan_result.reparse_point_count,
        )

    def _write_reports(self, context: ReportContext) -> None:
        write_reports(
            context,
            self.config.reports_dir,
            self.config.exports_dir,
            self.config.top_growth_count,
            self.config.top_decrease_count,
            self.config.max_access_errors_in_report,
        )
