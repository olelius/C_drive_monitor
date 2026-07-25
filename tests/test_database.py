from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cdrive_monitor.database import (
    aggregate_current_state,
    apply_usn_records,
    begin_run,
    commit_full_scan,
    commit_incremental_scan,
    connect_database,
    directory_changes,
    initialize_schema,
    insert_stage_records,
    prepare_stage,
    stage_changes,
)
from cdrive_monitor.full_scan import scan_tree
from cdrive_monitor.models import UsnRecord


class DatabaseTests(unittest.TestCase):
    def test_full_baseline_then_incremental_size_change(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as temporary:
            temporary_root = Path(temporary)
            root = temporary_root / "scan-root"
            root.mkdir()
            target = root / "payload.bin"
            target.write_bytes(b"a" * 10)
            database_path = temporary_root / "monitor.db"
            connection = connect_database(database_path)
            try:
                initialize_schema(connection)

                begin_run(
                    connection,
                    "full-run",
                    "2026-01-01T00:00:00+08:00",
                    "full",
                    100,
                    100,
                    "0.1.0",
                    1,
                    10,
                )
                prepare_stage(connection)
                result = scan_tree(
                    root,
                    lambda records: insert_stage_records(connection, records),
                    batch_size=1,
                )
                initial_file_changes = stage_changes(connection)
                initial_directory_changes = directory_changes(
                    connection, None, result.directory_usage
                )
                commit_full_scan(
                    connection,
                    "full-run",
                    "2026-01-01T00:01:00+08:00",
                    10,
                    "consistent",
                    result.directory_usage,
                    [],
                    [],
                    False,
                )
                self.assertTrue(initial_file_changes)
                self.assertTrue(initial_directory_changes)

                target.write_bytes(b"b" * 25)
                target_stat = target.stat(follow_symlinks=False)
                root_stat = root.stat(follow_symlinks=False)
                event = UsnRecord(
                    file_id=str(target_stat.st_ino),
                    parent_file_id=str(root_stat.st_ino),
                    usn=11,
                    timestamp=0,
                    reason=0x00000002,
                    attributes=0,
                    name=target.name,
                )
                begin_run(
                    connection,
                    "incremental-run",
                    "2026-01-02T00:00:00+08:00",
                    "incremental",
                    115,
                    85,
                    "0.1.0",
                    1,
                    10,
                )
                connection.execute("BEGIN IMMEDIATE")
                file_changes = apply_usn_records(
                    connection, [event], "incremental-run"
                )
                usage = aggregate_current_state(connection, "full-run")
                directory_delta = directory_changes(
                    connection, "full-run", usage
                )
                commit_incremental_scan(
                    connection,
                    "incremental-run",
                    "2026-01-02T00:01:00+08:00",
                    12,
                    usage,
                    [],
                )
                connection.commit()

                target_change = next(
                    item for item in file_changes if Path(item.path) == target
                )
                self.assertEqual(15, target_change.delta_bytes)
                self.assertTrue(
                    any(item.delta_bytes == 15 for item in directory_delta)
                )
            finally:
                connection.close()

    def test_directory_rename_updates_known_descendants(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as temporary:
            temporary_root = Path(temporary)
            root = temporary_root / "scan-root"
            child = root / "before"
            child.mkdir(parents=True)
            nested_file = child / "nested.bin"
            nested_file.write_bytes(b"x")
            connection = connect_database(temporary_root / "monitor.db")
            try:
                initialize_schema(connection)
                begin_run(
                    connection,
                    "full-run",
                    "2026-01-01T00:00:00+08:00",
                    "full",
                    1,
                    1,
                    "0.1.0",
                    1,
                    1,
                )
                prepare_stage(connection)
                result = scan_tree(
                    root,
                    lambda records: insert_stage_records(connection, records),
                    batch_size=1,
                )
                commit_full_scan(
                    connection,
                    "full-run",
                    "2026-01-01T00:01:00+08:00",
                    1,
                    "consistent",
                    result.directory_usage,
                    [],
                    [],
                    False,
                )

                renamed = root / "after"
                child.rename(renamed)
                renamed_stat = renamed.stat(follow_symlinks=False)
                root_stat = root.stat(follow_symlinks=False)
                event = UsnRecord(
                    file_id=str(renamed_stat.st_ino),
                    parent_file_id=str(root_stat.st_ino),
                    usn=2,
                    timestamp=0,
                    reason=0x00002000,
                    attributes=0,
                    name=renamed.name,
                )
                connection.execute("BEGIN IMMEDIATE")
                changes = apply_usn_records(
                    connection, [event], "incremental-run"
                )
                connection.commit()

                row = connection.execute(
                    "SELECT path FROM file_state WHERE path LIKE ?",
                    ("%nested.bin",),
                ).fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(str(renamed / "nested.bin"), row["path"])
                self.assertEqual(0, changes[0].delta_bytes)
            finally:
                connection.close()


if __name__ == "__main__":
    unittest.main()
