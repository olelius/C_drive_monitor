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


if __name__ == "__main__":
    unittest.main()
