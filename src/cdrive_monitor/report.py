"""Markdown、CSV 和 JSON 报告生成。"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .models import AccessError, Change, Finding, JournalState, ScanResult
from .utils import atomic_write_text, format_bytes


@dataclass(slots=True)
class ReportContext:
    """生成所有输出所需的确定性数据。"""

    run_id: str
    started_at: str
    finished_at: str
    scan_type: str
    status: str
    coverage_status: str
    volume_total_bytes: int
    volume_used_bytes: int
    volume_free_bytes: int
    volume_used_delta_bytes: int | None
    journal: JournalState | None
    file_changes: list[Change]
    directory_changes: list[Change]
    findings: list[Finding]
    access_errors: list[AccessError]
    file_count: int
    directory_count: int
    reparse_point_count: int


def _change_table(changes: list[Change], limit: int) -> list[str]:
    lines = ["| 路径 | 变化 | 当前逻辑大小 |", "|---|---:|---:|"]
    selected = changes[:limit]
    if not selected:
        return ["暂无变化。"]
    for item in selected:
        lines.append(
            f"| `{item.path}` | {format_bytes(item.delta_bytes)} | "
            f"{format_bytes(item.new_size)} |"
        )
    return lines


def _finding_table(findings: list[Finding]) -> list[str]:
    lines = [
        "| 路径 | 分类 | 增长 | 风险 | 建议 | 证据性质 |",
        "|---|---|---:|---|---|---|",
    ]
    if not findings:
        return ["暂无规则分类结果。"]
    for item in findings:
        lines.append(
            f"| `{item.path}` | `{item.category}` | "
            f"{format_bytes(item.delta_bytes)} | `{item.risk_level}` | "
            f"{item.recommendation} | {item.evidence} |"
        )
    return lines


def render_markdown(
    context: ReportContext,
    top_growth_count: int,
    top_decrease_count: int,
    max_access_errors: int,
) -> str:
    """渲染明确区分事实、规则推断和待确认信息的中文报告。"""

    growth_directories = sorted(
        (item for item in context.directory_changes if item.delta_bytes > 0),
        key=lambda item: item.delta_bytes,
        reverse=True,
    )
    decreased_directories = sorted(
        (item for item in context.directory_changes if item.delta_bytes < 0),
        key=lambda item: item.delta_bytes,
    )
    growth_files = sorted(
        (
            item
            for item in context.file_changes
            if item.delta_bytes > 0 and not item.is_directory
        ),
        key=lambda item: item.delta_bytes,
        reverse=True,
    )

    lines = [
        "# CDriveMonitor 最新报告",
        "",
        "## 已确认事实",
        "",
        f"- 运行标识：`{context.run_id}`",
        f"- 扫描类型：`{context.scan_type}`",
        f"- 运行状态：`{context.status}`",
        f"- 覆盖一致性：`{context.coverage_status}`",
        f"- 开始时间：{context.started_at}",
        f"- 完成时间：{context.finished_at}",
        f"- C 盘总容量：{format_bytes(context.volume_total_bytes)}",
        f"- C 盘已用空间：{format_bytes(context.volume_used_bytes)}",
        f"- C 盘可用空间：{format_bytes(context.volume_free_bytes)}",
        (
            f"- 相对上次有效运行的卷级净变化："
            f"{format_bytes(context.volume_used_delta_bytes)}"
            if context.volume_used_delta_bytes is not None
            else "- 首次有效运行：暂无卷级历史对比。"
        ),
        f"- 已知文件数：{context.file_count}",
        f"- 已知目录数：{context.directory_count}",
        f"- 未递归的重解析点数：{context.reparse_point_count}",
        f"- 无法读取的路径数：{len(context.access_errors)}",
        "",
        "## 增长最大的目录",
        "",
        *_change_table(growth_directories, top_growth_count),
        "",
        "## 增长最大的文件",
        "",
        *_change_table(growth_files, top_growth_count),
        "",
        "## 缩减最大的目录",
        "",
        *_change_table(decreased_directories, top_decrease_count),
        "",
        "## 基于规则的合理推测",
        "",
        "> 以下分类只依据路径和大小元数据，不代表已确认具体软件或增长原因。",
        "",
        *_finding_table(context.findings),
        "",
        "## 覆盖缺口与暂时无法验证的信息",
        "",
    ]
    if context.access_errors:
        for error in context.access_errors[:max_access_errors]:
            lines.append(
                f"- `{error.path}`：`{error.error_type}`，{error.message}"
            )
        omitted = len(context.access_errors) - max_access_errors
        if omitted > 0:
            lines.append(f"- 另有 {omitted} 条访问错误未在本报告展开。")
    else:
        lines.append("- 本次没有记录到新的访问错误。")

    if context.journal:
        lines.extend(
            [
                "",
                "## USN 与数据库健康状态",
                "",
                f"- Journal ID：`{context.journal.journal_id}`",
                f"- First USN：`{context.journal.first_usn}`",
                f"- Next USN：`{context.journal.next_usn}`",
                "- 数据提交与 USN 游标推进位于同一成功边界内。",
            ]
        )
    else:
        lines.extend(
            [
                "",
                "## USN 与数据库健康状态",
                "",
                "- 本次无法取得可靠 USN 状态；后续运行必须继续完整扫描。",
            ]
        )

    needs_attention = bool(context.access_errors) or any(
        finding.risk_level in {"high", "blocked"}
        for finding in context.findings
    )
    lines.extend(
        [
            "",
            "## 是否需要人工处理",
            "",
            (
                "- 需要：存在覆盖缺口或高风险/禁止操作项。"
                if needs_attention
                else "- 暂不需要。所有清理和迁移仍须另行明确批准。"
            ),
            "",
        ]
    )
    return "\n".join(lines)


def write_reports(
    context: ReportContext,
    reports_dir: Path,
    exports_dir: Path,
    top_growth_count: int,
    top_decrease_count: int,
    max_access_errors: int,
) -> None:
    """原子生成最新报告、历史报告和结构化导出。"""

    markdown = render_markdown(
        context,
        top_growth_count,
        top_decrease_count,
        max_access_errors,
    )
    atomic_write_text(reports_dir / "latest.md", markdown)
    timestamp = datetime.fromisoformat(context.finished_at).strftime(
        "%Y-%m-%d-%H%M%S"
    )
    atomic_write_text(reports_dir / "history" / f"{timestamp}.md", markdown)

    csv_buffer = io.StringIO(newline="")
    writer = csv.writer(csv_buffer)
    writer.writerow(
        ["object_type", "path", "delta_bytes", "old_size", "new_size"]
    )
    all_changes = sorted(
        context.directory_changes + context.file_changes,
        key=lambda item: abs(item.delta_bytes),
        reverse=True,
    )
    for item in all_changes:
        writer.writerow(
            [
                "directory" if item.is_directory else "file",
                item.path,
                item.delta_bytes,
                item.old_size,
                item.new_size,
            ]
        )
    atomic_write_text(exports_dir / "latest-growth.csv", csv_buffer.getvalue())

    summary = {
        "run_id": context.run_id,
        "started_at": context.started_at,
        "finished_at": context.finished_at,
        "scan_type": context.scan_type,
        "status": context.status,
        "coverage_status": context.coverage_status,
        "volume": {
            "total_bytes": context.volume_total_bytes,
            "used_bytes": context.volume_used_bytes,
            "free_bytes": context.volume_free_bytes,
            "used_delta_bytes": context.volume_used_delta_bytes,
        },
        "journal": asdict(context.journal) if context.journal else None,
        "counts": {
            "files": context.file_count,
            "directories": context.directory_count,
            "reparse_points": context.reparse_point_count,
            "access_errors": len(context.access_errors),
        },
        "findings": [asdict(item) for item in context.findings],
    }
    atomic_write_text(
        exports_dir / "latest-summary.json",
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
    )
