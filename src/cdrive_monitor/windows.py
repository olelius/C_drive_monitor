"""CDriveMonitor 所需的只读 Windows API 封装。"""

from __future__ import annotations

import ctypes
import logging
import os
import re
import struct
import subprocess
from ctypes import wintypes
from pathlib import Path

from .models import JournalState, UsnRecord

GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
OPEN_EXISTING = 3
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
FILE_ATTRIBUTE_DIRECTORY = 0x00000010
FSCTL_QUERY_USN_JOURNAL = 0x000900F4
FSCTL_READ_USN_JOURNAL = 0x000900BB
USN_REASON_ALL = 0xFFFFFFFF
ERROR_HANDLE_EOF = 38
ERROR_JOURNAL_ENTRY_DELETED = 1178
ERROR_JOURNAL_NOT_ACTIVE = 1179
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class WindowsApiError(OSError):
    """Windows API 调用失败。"""


class UnsupportedUsnRecordError(RuntimeError):
    """日志返回了采集器不支持的记录版本。"""


class USN_JOURNAL_DATA_V0(ctypes.Structure):
    """winioctl.h 中的 USN_JOURNAL_DATA_V0。"""

    _fields_ = [
        ("UsnJournalID", ctypes.c_ulonglong),
        ("FirstUsn", ctypes.c_longlong),
        ("NextUsn", ctypes.c_longlong),
        ("LowestValidUsn", ctypes.c_longlong),
        ("MaxUsn", ctypes.c_longlong),
        ("MaximumSize", ctypes.c_ulonglong),
        ("AllocationDelta", ctypes.c_ulonglong),
    ]


class READ_USN_JOURNAL_DATA_V1(ctypes.Structure):
    """限定只接收 V2 记录，避免误解码未来格式。"""

    _fields_ = [
        ("StartUsn", ctypes.c_longlong),
        ("ReasonMask", wintypes.DWORD),
        ("ReturnOnlyOnClose", wintypes.DWORD),
        ("Timeout", ctypes.c_ulonglong),
        ("BytesToWaitFor", ctypes.c_ulonglong),
        ("UsnJournalID", ctypes.c_ulonglong),
        ("MinMajorVersion", wintypes.WORD),
        ("MaxMajorVersion", wintypes.WORD),
    ]


def _require_windows() -> None:
    if os.name != "nt":
        raise OSError("CDriveMonitor 的卷级 API 只支持 Windows。")


def _kernel32() -> ctypes.WinDLL:
    """返回启用 last-error 的 kernel32。"""

    return ctypes.WinDLL("kernel32", use_last_error=True)


def _open_volume(
    drive: str, desired_access: int = GENERIC_READ
) -> tuple[ctypes.WinDLL, int]:
    """以只读权限打开形如 C: 的卷句柄。"""

    _require_windows()
    normalized = drive.rstrip("\\/")
    if len(normalized) != 2 or normalized[1] != ":":
        raise ValueError(f"无效卷标识：{drive}")
    kernel32 = _kernel32()
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    handle = create_file(
        rf"\\.\{normalized}",
        desired_access,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None,
        OPEN_EXISTING,
        0,
        None,
    )
    if handle == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    return kernel32, handle


def _device_io_control(
    kernel32: ctypes.WinDLL,
    handle: int,
    control_code: int,
    input_value: ctypes.Structure | None,
    output_buffer: ctypes.Array[ctypes.c_char],
) -> int:
    """调用 DeviceIoControl 并返回有效输出字节数。"""

    device_io_control = kernel32.DeviceIoControl
    device_io_control.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    device_io_control.restype = wintypes.BOOL
    returned = wintypes.DWORD()
    input_pointer = ctypes.byref(input_value) if input_value is not None else None
    input_size = ctypes.sizeof(input_value) if input_value is not None else 0
    ok = device_io_control(
        handle,
        control_code,
        input_pointer,
        input_size,
        output_buffer,
        len(output_buffer),
        ctypes.byref(returned),
        None,
    )
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(returned.value)


def query_usn_journal(drive: str) -> JournalState:
    """只读查询 NTFS USN Journal 状态。"""

    # 查询日志元数据不需要读取卷数据，零访问权限可在普通用户会话中工作。
    try:
        return _query_usn_journal_api(drive)
    except OSError:
        # 普通用户通常不能对卷句柄执行 FSCTL，但 fsutil 可查询只读元数据。
        return _query_usn_journal_fsutil(drive)


def _query_usn_journal_api(drive: str) -> JournalState:
    """通过卷句柄查询 USN Journal。"""

    kernel32, handle = _open_volume(drive)
    try:
        output = ctypes.create_string_buffer(ctypes.sizeof(USN_JOURNAL_DATA_V0))
        _device_io_control(
            kernel32, handle, FSCTL_QUERY_USN_JOURNAL, None, output
        )
        value = USN_JOURNAL_DATA_V0.from_buffer_copy(output)
        return JournalState(
            journal_id=int(value.UsnJournalID),
            first_usn=int(value.FirstUsn),
            next_usn=int(value.NextUsn),
            lowest_valid_usn=int(value.LowestValidUsn),
            max_usn=int(value.MaxUsn),
            maximum_size=int(value.MaximumSize),
            allocation_delta=int(value.AllocationDelta),
        )
    finally:
        kernel32.CloseHandle(handle)


def _query_usn_journal_fsutil(drive: str) -> JournalState:
    """使用系统 fsutil 查询只读 Journal 元数据。"""

    completed = subprocess.run(
        ["fsutil", "usn", "queryjournal", drive.rstrip("\\/")],
        check=False,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        raise WindowsApiError(
            completed.returncode,
            (completed.stderr or completed.stdout).decode(
                errors="replace"
            ).strip(),
        )
    # 字段标签会随系统语言变化，但前七个十六进制值的顺序由 fsutil 固定。
    hexadecimal_values = re.findall(rb"0x[0-9a-fA-F]+", completed.stdout)
    if len(hexadecimal_values) < 7:
        raise WindowsApiError(1, "无法解析 fsutil USN 输出。")
    values = [int(item, 16) for item in hexadecimal_values[:7]]
    return JournalState(
        journal_id=values[0],
        first_usn=values[1],
        next_usn=values[2],
        lowest_valid_usn=values[3],
        max_usn=values[4],
        maximum_size=values[5],
        allocation_delta=values[6],
    )


def parse_usn_buffer(buffer: bytes) -> tuple[int, list[UsnRecord]]:
    """解析 FSCTL_READ_USN_JOURNAL 返回的 V2 缓冲区。"""

    if len(buffer) < 8:
        raise ValueError("USN 输出缓冲区不足 8 字节。")
    next_usn = struct.unpack_from("<q", buffer, 0)[0]
    records: list[UsnRecord] = []
    offset = 8
    while offset + 8 <= len(buffer):
        record_length, major_version, _minor_version = struct.unpack_from(
            "<IHH", buffer, offset
        )
        if record_length == 0:
            break
        end = offset + record_length
        if record_length < 60 or end > len(buffer):
            raise ValueError("USN 记录长度无效。")
        if major_version != 2:
            raise UnsupportedUsnRecordError(
                f"只支持 USN_RECORD_V2，实际版本：{major_version}"
            )
        (
            _length,
            _major,
            _minor,
            file_reference,
            parent_reference,
            usn,
            timestamp,
            reason,
            _source_info,
            _security_id,
            attributes,
            filename_length,
            filename_offset,
        ) = struct.unpack_from("<IHHQQqqIIIIHH", buffer, offset)
        name_start = offset + filename_offset
        name_end = name_start + filename_length
        if name_start < offset or name_end > end:
            raise ValueError("USN 文件名范围无效。")
        name = buffer[name_start:name_end].decode("utf-16-le", errors="strict")
        records.append(
            UsnRecord(
                file_id=str(file_reference),
                parent_file_id=str(parent_reference),
                usn=usn,
                timestamp=timestamp,
                reason=reason,
                attributes=attributes,
                name=name,
            )
        )
        offset = end
    return next_usn, records


def read_usn_journal(
    drive: str,
    start_usn: int,
    journal_id: int,
    stop_usn: int,
    max_records: int,
) -> tuple[int, list[UsnRecord]]:
    """从指定游标读取 V2 记录，最多读取到给定边界。"""

    kernel32, handle = _open_volume(drive)
    cursor = start_usn
    records: list[UsnRecord] = []
    try:
        while cursor < stop_usn:
            request = READ_USN_JOURNAL_DATA_V1(
                StartUsn=cursor,
                ReasonMask=USN_REASON_ALL,
                ReturnOnlyOnClose=0,
                Timeout=0,
                BytesToWaitFor=0,
                UsnJournalID=journal_id,
                MinMajorVersion=2,
                MaxMajorVersion=2,
            )
            output = ctypes.create_string_buffer(1024 * 1024)
            try:
                returned = _device_io_control(
                    kernel32, handle, FSCTL_READ_USN_JOURNAL, request, output
                )
            except OSError as exc:
                if getattr(exc, "winerror", None) == ERROR_HANDLE_EOF:
                    break
                raise
            next_cursor, batch = parse_usn_buffer(output.raw[:returned])
            if next_cursor <= cursor:
                break
            records.extend(batch)
            if len(records) > max_records:
                raise RuntimeError(
                    f"增量记录超过安全上限 {max_records}，需要完整扫描。"
                )
            cursor = next_cursor
        return cursor, records
    finally:
        kernel32.CloseHandle(handle)


def get_volume_serial(drive: str) -> int:
    """读取卷序列号，用于识别卷身份变化。"""

    _require_windows()
    root = drive.rstrip("\\/") + "\\"
    serial = wintypes.DWORD()
    kernel32 = _kernel32()
    ok = kernel32.GetVolumeInformationW(
        root,
        None,
        0,
        ctypes.byref(serial),
        None,
        None,
        None,
        0,
    )
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(serial.value)


def allocated_size(path: Path, is_directory: bool) -> int | None:
    """读取文件压缩后/实际分配大小；目录返回零。"""

    if is_directory:
        return 0
    if os.name != "nt":
        try:
            return int(path.stat(follow_symlinks=False).st_blocks * 512)
        except (AttributeError, OSError):
            return None
    kernel32 = _kernel32()
    get_compressed_file_size = kernel32.GetCompressedFileSizeW
    get_compressed_file_size.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    get_compressed_file_size.restype = wintypes.DWORD
    high = wintypes.DWORD()
    ctypes.set_last_error(0)
    low = get_compressed_file_size(str(path), ctypes.byref(high))
    error = ctypes.get_last_error()
    if low == 0xFFFFFFFF and error:
        return None
    return (int(high.value) << 32) | int(low)


def get_file_attributes(stat_result: os.stat_result) -> int:
    """跨平台提取 Windows 文件属性，测试环境无属性时返回零。"""

    return int(getattr(stat_result, "st_file_attributes", 0))


def is_reparse_point(stat_result: os.stat_result) -> bool:
    """判断对象是否为 Windows 重解析点。"""

    return bool(get_file_attributes(stat_result) & FILE_ATTRIBUTE_REPARSE_POINT)


def pid_is_running(pid: int) -> bool:
    """用只查询权限判断 Windows 进程是否仍存在。"""

    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    process_query_limited_information = 0x1000
    kernel32 = _kernel32()
    open_process = kernel32.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    handle = open_process(
        process_query_limited_information, False, wintypes.DWORD(pid)
    )
    if not handle:
        return False
    kernel32.CloseHandle(handle)
    return True


def lower_process_priority() -> None:
    """尽力调低扫描进程优先级；失败仅告警，不阻止后续采集。"""

    if os.name != "nt":
        return
    below_normal_priority_class = 0x00004000
    try:
        kernel32 = _kernel32()
        # 当前进程伪句柄为指针宽度的 -1，不能用 ctypes 默认的 32 位 int 传递。
        get_current_process = kernel32.GetCurrentProcess
        get_current_process.argtypes = []
        get_current_process.restype = wintypes.HANDLE
        set_priority = kernel32.SetPriorityClass
        set_priority.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        set_priority.restype = wintypes.BOOL
        if not set_priority(get_current_process(), below_normal_priority_class):
            raise ctypes.WinError(ctypes.get_last_error())
    except OSError as exc:
        logging.getLogger(__name__).warning("无法降低进程优先级，继续采集：%s", exc)
