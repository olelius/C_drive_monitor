from __future__ import annotations

import unittest
from pathlib import Path

from cdrive_monitor.config import load_config


ROOT = Path(__file__).resolve().parents[1]


class ConfigTests(unittest.TestCase):
    def test_production_paths_remain_in_project(self) -> None:
        config = load_config(ROOT / "config" / "monitor.json")
        self.assertEqual("C:", config.scan_root.drive.upper())
        for path in (
            config.database_path,
            config.state_path,
            config.reports_dir,
            config.exports_dir,
            config.logs_dir,
            config.work_dir,
            config.backups_dir,
        ):
            path.relative_to(config.project_root)


if __name__ == "__main__":
    unittest.main()
