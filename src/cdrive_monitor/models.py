"""跨模块共享的数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class JournalState:
    """NTFS USN Journal 的连续性状态。"""

    journal_id: int
    first_usn: int
    next_usn: int
    lowest_valid_usn: int
    max_usn: int
    maximum_size: int
    allocation_delta: int


@dataclass(slots=True)
class UsnRecord:
    """从 USN Journal 解码出的 V2 记录。"""

    file_id: str
    parent_file_id: str
    usn: int
    timestamp: int
    reason: int
    attributes: int
    name: str


@dataclass(slots=True)
class FileRecord:
    """文件或目录的当前元数据。"""

    file_id: str
    parent_file_id: str | None
    path: str
    is_directory: bool
    logical_size: int
    allocated_size: int | None
    attributes: int
    is_reparse_point: bool
    last_write_time: float


@dataclass(slots=True)
class DirectoryUsage:
    """目录及其全部后代的聚合用量。"""

    path: str
    logical_size: int = 0
    allocated_size: int = 0
    file_count: int = 0
    directory_count: int = 0
    inaccessible_count: int = 0


@dataclass(slots=True)
class AccessError:
    """扫描期间无法访问的路径。"""

    path: str
    error_type: str
    message: str


@dataclass(slots=True)
class Change:
    """相对上一份有效状态的文件或目录变化。"""

    path: str
    is_directory: bool
    delta_bytes: int
    old_size: int
    new_size: int


@dataclass(slots=True)
class Finding:
    """基于路径规则生成的建议或阻止项。"""

    path: str
    delta_bytes: int
    category: str
    recommendation: str
    risk_level: str
    evidence: str


@dataclass(slots=True)
class ScanResult:
    """一次文件系统扫描的统计结果。"""

    directory_usage: list[DirectoryUsage]
    access_errors: list[AccessError] = field(default_factory=list)
    file_count: int = 0
    directory_count: int = 0
    reparse_point_count: int = 0
