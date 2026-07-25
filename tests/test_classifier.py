from __future__ import annotations

import unittest
from pathlib import Path

from cdrive_monitor.classifier import Classifier
from cdrive_monitor.models import Change


ROOT = Path(__file__).resolve().parents[1]


class ClassifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.classifier = Classifier(
            ROOT / "config" / "classification-rules.json"
        )

    def test_system_path_is_blocked(self) -> None:
        finding = self.classifier.classify(
            Change(
                path=r"C:\Windows\WinSxS",
                is_directory=True,
                delta_bytes=1024,
                old_size=0,
                new_size=1024,
            )
        )
        self.assertEqual("system_managed", finding.category)
        self.assertEqual("blocked", finding.risk_level)

    def test_cache_path_is_configuration_candidate(self) -> None:
        finding = self.classifier.classify(
            Change(
                path=r"C:\Users\dev\.cache\model",
                is_directory=True,
                delta_bytes=4096,
                old_size=0,
                new_size=4096,
            )
        )
        self.assertEqual("configure_relocation", finding.category)
        self.assertIn("尚未验证", finding.evidence)

    def test_unknown_path_does_not_become_junction_candidate(self) -> None:
        finding = self.classifier.classify(
            Change(
                path=r"C:\VendorData",
                is_directory=True,
                delta_bytes=4096,
                old_size=0,
                new_size=4096,
            )
        )
        self.assertEqual("unknown_manual_review", finding.category)

    def test_large_appdata_application_directory_is_candidate(self) -> None:
        finding = self.classifier.classify(
            Change(
                path=r"C:\Users\dev\AppData\Local\Vendor",
                is_directory=True,
                delta_bytes=1024,
                old_size=2 * 1024**3,
                new_size=2 * 1024**3 + 1024,
            )
        )
        self.assertEqual("junction_candidate", finding.category)
        self.assertEqual("high", finding.risk_level)
        self.assertIn("尚未验证", finding.evidence)

    def test_nested_appdata_directory_is_not_duplicate_candidate(self) -> None:
        finding = self.classifier.classify(
            Change(
                path=r"C:\Users\dev\AppData\Local\Vendor\Product",
                is_directory=True,
                delta_bytes=1024,
                old_size=2 * 1024**3,
                new_size=2 * 1024**3 + 1024,
            )
        )
        self.assertNotEqual("junction_candidate", finding.category)

    def test_local_and_roaming_roots_are_not_candidates(self) -> None:
        for path in (
            r"C:\Users\dev\AppData",
            r"C:\Users\dev\AppData\Local",
            r"C:\Users\dev\AppData\Roaming",
        ):
            with self.subTest(path=path):
                finding = self.classifier.classify(
                    Change(
                        path=path,
                        is_directory=True,
                        delta_bytes=1024,
                        old_size=2 * 1024**3,
                        new_size=2 * 1024**3 + 1024,
                    )
                )
                self.assertNotEqual("junction_candidate", finding.category)

    def test_small_appdata_directory_is_not_candidate(self) -> None:
        finding = self.classifier.classify(
            Change(
                path=r"C:\Users\dev\AppData\Roaming\Vendor",
                is_directory=True,
                delta_bytes=1024,
                old_size=1024**2,
                new_size=2 * 1024**2,
            )
        )
        self.assertNotEqual("junction_candidate", finding.category)

    def test_managed_appdata_directory_is_blocked_from_junction(self) -> None:
        for path in (
            r"C:\Users\dev\AppData\Local\Packages",
            r"C:\Users\dev\AppData\Local\Microsoft",
            r"C:\Users\dev\AppData\Roaming\Microsoft",
            r"C:\Users\dev\AppData\Local\Programs",
        ):
            with self.subTest(path=path):
                finding = self.classifier.classify(
                    Change(
                        path=path,
                        is_directory=True,
                        delta_bytes=1024,
                        old_size=2 * 1024**3,
                        new_size=2 * 1024**3 + 1024,
                    )
                )
                self.assertNotEqual("junction_candidate", finding.category)


if __name__ == "__main__":
    unittest.main()
