"""USN 连续性判断和增量记录读取。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import JournalState, UsnRecord
from .windows import query_usn_journal, read_usn_journal


class IncrementalUnavailable(RuntimeError):
    """当前状态无法证明增量扫描连续。"""


@dataclass(slots=True)
class IncrementalBatch:
    """一次受边界约束的 USN 增量批次。"""

    start_usn: int
    end_usn: int
    journal: JournalState
    records: list[UsnRecord]


def validate_continuity(
    saved_state: dict[str, Any] | None,
    current: JournalState,
    volume_serial: int,
) -> int:
    """验证卷身份、日志身份和游标范围，返回起始 USN。"""

    if not saved_state:
        raise IncrementalUnavailable("没有有效基线状态。")
    if int(saved_state.get("schema_version", 0)) != 1:
        raise IncrementalUnavailable("状态文件版本不兼容。")
    if int(saved_state.get("volume_serial", -1)) != volume_serial:
        raise IncrementalUnavailable("C 盘卷身份发生变化。")
    if int(saved_state.get("journal_id", -1)) != current.journal_id:
        raise IncrementalUnavailable("USN Journal ID 发生变化。")

    start_usn = int(saved_state.get("next_usn", -1))
    lower_bound = max(current.first_usn, current.lowest_valid_usn)
    if start_usn < lower_bound:
        raise IncrementalUnavailable("保存的 USN 游标已被日志截断。")
    if start_usn > current.next_usn:
        raise IncrementalUnavailable("保存的 USN 游标超出当前日志边界。")
    return start_usn


def collect_incremental(
    drive: str,
    saved_state: dict[str, Any],
    volume_serial: int,
    max_records: int,
) -> IncrementalBatch:
    """读取从已提交游标到当前边界的增量记录。"""

    current = query_usn_journal(drive)
    start_usn = validate_continuity(saved_state, current, volume_serial)
    end_usn, records = read_usn_journal(
        drive=drive,
        start_usn=start_usn,
        journal_id=current.journal_id,
        stop_usn=current.next_usn,
        max_records=max_records,
    )
    return IncrementalBatch(
        start_usn=start_usn,
        end_usn=end_usn,
        journal=current,
        records=records,
    )
