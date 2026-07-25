from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cdrive_monitor.full_scan import scan_tree
from cdrive_monitor.models import FileRecord


class FullScanTests(unittest.TestCase):
    def test_scan_builds_recursive_usage(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as temporary:
            root = Path(temporary)
            (root / "alpha.bin").write_bytes(b"a" * 10)
            child = root / "child"
            child.mkdir()
            (child / "beta.bin").write_bytes(b"b" * 25)
            records: list[FileRecord] = []

            result = scan_tree(root, records.extend, batch_size=1)

            root_usage = next(
                item
                for item in result.directory_usage
                if Path(item.path) == root.resolve()
            )
            self.assertEqual(35, root_usage.logical_size)
            self.assertEqual(2, root_usage.file_count)
            self.assertEqual(1, root_usage.directory_count)
            self.assertEqual(2, result.file_count)
            self.assertEqual(2, result.directory_count)
            self.assertEqual(4, len(records))


if __name__ == "__main__":
    unittest.main()
