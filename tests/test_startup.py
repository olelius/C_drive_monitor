from __future__ import annotations

import ctypes
import os
import unittest
from ctypes import wintypes
from pathlib import Path
from unittest.mock import patch

from cdrive_monitor import __main__ as cli
from cdrive_monitor import windows


class StartupTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "需要 Windows 进程 API")
    def test_priority_uses_pointer_sized_handle(self) -> None:
        with patch.object(windows, "_kernel32") as kernel:
            api = kernel.return_value
            handle = ctypes.c_void_p(-1).value
            api.GetCurrentProcess.return_value = handle
            windows.lower_process_priority()

        self.assertIs(api.GetCurrentProcess.restype, wintypes.HANDLE)
        self.assertEqual(api.SetPriorityClass.argtypes, [wintypes.HANDLE, wintypes.DWORD])
        api.SetPriorityClass.assert_called_once_with(handle, 0x4000)

    @unittest.skipUnless(os.name == "nt", "需要 Windows 进程 API")
    def test_priority_failure_warns_and_continues(self) -> None:
        with (
            patch.object(windows, "_kernel32") as kernel,
            patch.object(ctypes, "get_last_error", return_value=6),
            self.assertLogs("cdrive_monitor", level="WARNING") as logs,
        ):
            setter = kernel.return_value.SetPriorityClass
            setter.side_effect = [0, OSError("invalid handle")]
            windows.lower_process_priority()
            windows.lower_process_priority()

        self.assertEqual(2, len(logs.records))
        self.assertIn("WinError 6", logs.output[0])
        self.assertIn("invalid handle", logs.output[1])

    def test_startup_error_is_logged_and_still_fails(self) -> None:
        with (
            patch.dict(os.environ),
            patch.object(cli, "build_parser"),
            patch.object(cli, "load_config") as load_config,
            patch.object(cli, "configure_logging") as logging_setup,
            patch.object(cli, "lower_process_priority"),
            patch.object(cli, "RunLock"),
            patch.object(cli, "MonitorRunner") as runner,
        ):
            work_dir = Path.cwd() / "work"
            load_config.return_value.work_dir = work_dir
            runner.return_value.run.side_effect = OSError("database unavailable")
            self.assertEqual(1, cli.main())
            for name in ("TMP", "TEMP", "TMPDIR"):
                self.assertEqual(str(work_dir), os.environ[name])

        logging_setup.return_value.exception.assert_called_once()


if __name__ == "__main__":
    unittest.main()
