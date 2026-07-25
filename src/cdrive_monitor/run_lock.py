"""防止重复运行的跨进程锁。"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from .utils import atomic_write_json, utc_now_iso
from .windows import pid_is_running


class AlreadyRunningError(RuntimeError):
    """已有活动采集实例。"""


@dataclass(slots=True)
class RunLock:
    """基于独占创建和进程存活校验的运行锁。"""

    path: Path
    run_id: str = ""
    acquired: bool = False

    def __enter__(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = uuid.uuid4().hex
        payload = {
            "pid": os.getpid(),
            "started_at": utc_now_iso(),
            "run_id": self.run_id,
        }
        try:
            descriptor = os.open(
                self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
        except FileExistsError:
            self._handle_existing_lock()
            descriptor = os.open(
                self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )

        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        self.acquired = True
        return self

    def _handle_existing_lock(self) -> None:
        """只在能够证明原进程已退出时移除陈旧锁。"""

        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            pid = int(payload["pid"])
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            raise AlreadyRunningError(
                f"锁文件无法安全验证，请人工检查：{self.path}"
            ) from exc

        if pid_is_running(pid):
            raise AlreadyRunningError(f"已有扫描正在运行，进程号：{pid}")
        self.path.unlink()

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if not self.acquired:
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if payload.get("run_id") == self.run_id:
                self.path.unlink(missing_ok=True)
        except (OSError, json.JSONDecodeError):
            # 不能证明锁属于当前进程时不删除。
            return
