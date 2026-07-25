from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cdrive_monitor.models import AccessError, Change, Finding
from cdrive_monitor.report import ReportContext, write_reports


class ReportTests(unittest.TestCase):
    def test_writes_all_report_formats(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as temporary:
            root = Path(temporary)
            reports = root / "reports"
            exports = root / "exports"
            context = ReportContext(
                run_id="run",
                started_at="2026-01-01T21:00:00+08:00",
                finished_at="2026-01-01T21:01:00+08:00",
                scan_type="full",
                status="partial",
                coverage_status="approximate-window-replayed",
                volume_total_bytes=1000,
                volume_used_bytes=600,
                volume_free_bytes=400,
                volume_used_delta_bytes=10,
                journal=None,
                file_changes=[
                    Change("C:\\a.bin", False, 10, 0, 10)
                ],
                directory_changes=[
                    Change("C:\\", True, 10, 0, 10)
                ],
                findings=[
                    Finding(
                        "C:\\a.bin",
                        10,
                        "unknown_manual_review",
                        "人工确认",
                        "medium",
                        "只掌握元数据",
                    )
                ],
                access_errors=[
                    AccessError(
                        "C:\\protected", "PermissionError", "access denied"
                    )
                ],
                file_count=1,
                directory_count=1,
                reparse_point_count=0,
            )

            write_reports(context, reports, exports, 20, 10, 50)

            latest = (reports / "latest.md").read_text(encoding="utf-8")
            self.assertIn("已确认事实", latest)
            self.assertIn("合理推测", latest)
            self.assertIn("暂时无法验证", latest)
            summary = json.loads(
                (exports / "latest-summary.json").read_text(encoding="utf-8")
            )
            self.assertEqual("run", summary["run_id"])
            self.assertTrue((exports / "latest-growth.csv").exists())


if __name__ == "__main__":
    unittest.main()
