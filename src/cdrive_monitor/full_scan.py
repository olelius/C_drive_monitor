"""只读完整文件系统扫描。"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterable
from pathlib import Path

from .models import AccessError, DirectoryUsage, FileRecord, ScanResult
from .windows import (
    FILE_ATTRIBUTE_DIRECTORY,
    allocated_size,
    get_file_attributes,
    is_reparse_point,
)

BatchWriter = Callable[[list[FileRecord]], None]


def record_from_stat(
    path: Path,
    stat_result: os.stat_result,
    parent_file_id: str | None,
) -> FileRecord:
    """根据一次不跟随链接的 stat 结果构建文件状态。"""

    attributes = get_file_attributes(stat_result)
    is_directory = bool(attributes & FILE_ATTRIBUTE_DIRECTORY) or stat.S_ISDIR(
        stat_result.st_mode
    )
    reparse = is_reparse_point(stat_result)
    logical_size = 0 if is_directory else int(stat_result.st_size)
    return FileRecord(
        file_id=str(stat_result.st_ino),
        parent_file_id=parent_file_id,
        path=str(path),
        is_directory=is_directory,
        logical_size=logical_size,
        allocated_size=allocated_size(path, is_directory),
        attributes=attributes,
        is_reparse_point=reparse,
        last_write_time=float(stat_result.st_mtime),
    )


def record_for_path(path: Path, parent_file_id: str | None) -> FileRecord:
    """读取当前路径并构建文件状态。"""

    return record_from_stat(
        path, path.stat(follow_symlinks=False), parent_file_id
    )


def _flush_batch(batch: list[FileRecord], writer: BatchWriter) -> None:
    if batch:
        writer(batch)
        batch.clear()


def scan_tree(
    root: Path,
    writer: BatchWriter,
    batch_size: int = 2000,
) -> ScanResult:
    """从根目录开始枚举，不跟随任何重解析点。"""

    root = root.resolve()
    root_stat = root.stat(follow_symlinks=False)
    root_record = record_from_stat(root, root_stat, None)
    if not root_record.is_directory:
        raise ValueError(f"扫描根路径不是目录：{root}")

    batch: list[FileRecord] = [root_record]
    usage_by_path: dict[str, DirectoryUsage] = {
        root_record.path: DirectoryUsage(path=root_record.path)
    }
    parent_by_path: dict[str, str | None] = {root_record.path: None}
    stack: list[tuple[Path, str]] = [(root, root_record.file_id)]
    errors: list[AccessError] = []
    file_count = 0
    directory_count = 1
    reparse_count = int(root_record.is_reparse_point)

    while stack:
        directory, directory_id = stack.pop()
        directory_key = str(directory)
        try:
            iterator = os.scandir(directory)
        except OSError as exc:
            errors.append(
                AccessError(
                    path=directory_key,
                    error_type=type(exc).__name__,
                    message=str(exc),
                )
            )
            usage_by_path[directory_key].inaccessible_count += 1
            continue

        with iterator:
            for entry in iterator:
                path = Path(entry.path)
                try:
                    # Windows 上 DirEntry.stat() 的 st_ino 可能恒为 0；
                    # Path.stat() 会返回可与 USN FileReferenceNumber 对应的文件 ID。
                    item_stat = path.stat(follow_symlinks=False)
                    record = record_from_stat(path, item_stat, directory_id)
                except OSError as exc:
                    errors.append(
                        AccessError(
                            path=str(path),
                            error_type=type(exc).__name__,
                            message=str(exc),
                        )
                    )
                    usage_by_path[directory_key].inaccessible_count += 1
                    continue

                batch.append(record)
                if len(batch) >= batch_size:
                    _flush_batch(batch, writer)

                if record.is_directory:
                    directory_count += 1
                    if record.is_reparse_point:
                        reparse_count += 1
                        usage_by_path[directory_key].directory_count += 1
                        continue
                    usage_by_path[record.path] = DirectoryUsage(path=record.path)
                    parent_by_path[record.path] = directory_key
                    stack.append((path, record.file_id))
                    continue

                file_count += 1
                current_usage = usage_by_path[directory_key]
                current_usage.logical_size += record.logical_size
                current_usage.allocated_size += record.allocated_size or 0
                current_usage.file_count += 1

    _flush_batch(batch, writer)

    # 自底向上汇总，避免每个文件逐层回溯造成大量重复计算。
    ordered_paths = sorted(
        usage_by_path,
        key=lambda value: len(Path(value).parts),
        reverse=True,
    )
    for path in ordered_paths:
        parent = parent_by_path[path]
        if parent is None:
            continue
        child = usage_by_path[path]
        target = usage_by_path[parent]
        target.logical_size += child.logical_size
        target.allocated_size += child.allocated_size
        target.file_count += child.file_count
        target.directory_count += child.directory_count + 1
        target.inaccessible_count += child.inaccessible_count

    return ScanResult(
        directory_usage=list(usage_by_path.values()),
        access_errors=errors,
        file_count=file_count,
        directory_count=directory_count,
        reparse_point_count=reparse_count,
    )


def aggregate_file_state(
    records: Iterable[FileRecord],
    prior_inaccessible: dict[str, int] | None = None,
) -> list[DirectoryUsage]:
    """从数据库中的当前文件状态重建目录聚合。"""

    all_records = list(records)
    directories = {
        record.file_id: record for record in all_records if record.is_directory
    }
    usage_by_id = {
        file_id: DirectoryUsage(
            path=record.path,
            inaccessible_count=(prior_inaccessible or {}).get(record.path, 0),
        )
        for file_id, record in directories.items()
    }

    for record in all_records:
        if record.is_directory:
            if record.is_reparse_point and record.parent_file_id in usage_by_id:
                usage_by_id[record.parent_file_id].directory_count += 1
            continue
        parent = usage_by_id.get(record.parent_file_id or "")
        if parent is None:
            continue
        parent.logical_size += record.logical_size
        parent.allocated_size += record.allocated_size or 0
        parent.file_count += 1

    def depth(record: FileRecord) -> int:
        return len(Path(record.path).parts)

    for record in sorted(directories.values(), key=depth, reverse=True):
        if record.parent_file_id is None:
            continue
        child = usage_by_id[record.file_id]
        parent = usage_by_id.get(record.parent_file_id)
        if parent is None:
            continue
        parent.logical_size += child.logical_size
        parent.allocated_size += child.allocated_size
        parent.file_count += child.file_count
        parent.directory_count += child.directory_count + 1
        parent.inaccessible_count += child.inaccessible_count
    return list(usage_by_id.values())
