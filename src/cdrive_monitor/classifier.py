"""基于显式规则的保守分类器。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import Change, Finding


class Classifier:
    """把增长路径分类为建议、阻止或人工复核项。"""

    def __init__(self, rules_path: Path) -> None:
        self.rules: dict[str, Any] = json.loads(
            rules_path.read_text(encoding="utf-8")
        )

    @staticmethod
    def _normalized(path: str) -> str:
        return path.replace("/", "\\").casefold()

    def _is_appdata_junction_candidate(
        self, normalized: str, change: Change
    ) -> bool:
        """判断具体 Local/Roaming 子目录是否达到候选门槛。"""

        if not change.is_directory:
            return False
        minimum_size = int(self.rules.get("junction_min_size_bytes", 0))
        if change.new_size < minimum_size:
            return False
        candidate_depth = int(
            self.rules.get("junction_candidate_depth_below_appdata_root", 1)
        )
        for raw_root in self.rules.get("junction_appdata_roots", []):
            root = self._normalized(str(raw_root))
            marker = root + "\\"
            marker_index = normalized.find(marker)
            if marker_index < 0:
                continue
            relative = normalized[marker_index + len(marker) :]
            parts = [part for part in relative.split("\\") if part]
            if len(parts) == candidate_depth:
                return True
        return False

    def classify(self, change: Change) -> Finding:
        """对单个正增长生成保守结论。"""

        path = change.path
        normalized = self._normalized(path)
        name = Path(path).name.casefold()

        blocked_names = {
            str(item).casefold() for item in self.rules["blocked_names"]
        }
        system_prefixes = [
            self._normalized(str(item))
            for item in self.rules["system_managed_prefixes"]
        ]
        if name in blocked_names or any(
            normalized == prefix or normalized.startswith(prefix + "\\")
            for prefix in system_prefixes
        ):
            return Finding(
                path=path,
                delta_bytes=change.delta_bytes,
                category="system_managed",
                recommendation="由 Windows 或对应软件管理，不要手工移动或删除。",
                risk_level="blocked",
                evidence="路径命中明确的系统管理或禁止操作规则。",
            )

        configure_tokens = [
            str(item).casefold()
            for item in self.rules["configure_relocation_tokens"]
        ]
        if any(token in normalized for token in configure_tokens):
            return Finding(
                path=path,
                delta_bytes=change.delta_bytes,
                category="configure_relocation",
                recommendation="优先查找对应软件的官方缓存或数据目录配置。",
                risk_level="medium",
                evidence="路径名称符合常见可配置缓存目录；尚未验证具体软件配置。",
            )

        cleanup_tokens = [
            str(item).casefold() for item in self.rules["cleanup_path_tokens"]
        ]
        if any(token in normalized for token in cleanup_tokens):
            return Finding(
                path=path,
                delta_bytes=change.delta_bytes,
                category="cleanup_candidate",
                recommendation="仅在确认所属程序已退出且内容可再生后人工清理。",
                risk_level="medium",
                evidence="路径名称符合临时、缓存、日志或崩溃转储特征。",
            )

        junction_paths = [
            self._normalized(str(item))
            for item in (
                self.rules.get("junction_candidate_paths", [])
                or self.rules.get("junction_candidate_prefixes", [])
            )
        ]
        blocked_tokens = [
            str(item).casefold()
            for item in self.rules["junction_blocked_tokens"]
        ]
        if (
            change.is_directory
            and (
                normalized in junction_paths
                or self._is_appdata_junction_candidate(normalized, change)
            )
            and not any(token in normalized for token in blocked_tokens)
        ):
            return Finding(
                path=path,
                delta_bytes=change.delta_bytes,
                category="junction_candidate",
                recommendation=(
                    "仅评估这个具体应用子目录；先验证没有官方迁移方法、"
                    "应用和后台服务可完全退出，再制定权限保留、验证和回滚方案。"
                ),
                risk_level="high",
                evidence=(
                    "目录是 Local/Roaming 下的应用边界或人工指定的精确路径，"
                    "且达到大小门槛；尚未验证所属软件、占用状态和升级行为。"
                ),
            )

        personal_prefixes = [
            self._normalized(str(item))
            for item in self.rules["personal_data_prefixes"]
        ]
        if any(normalized.startswith(prefix + "\\") for prefix in personal_prefixes):
            return Finding(
                path=path,
                delta_bytes=change.delta_bytes,
                category="personal_data_move",
                recommendation="确认属于个人文件后，通过应用保存位置或 Windows 已知文件夹设置迁移。",
                risk_level="medium",
                evidence="路径位于用户数据范围；尚未确认数据所有者和应用依赖。",
            )

        return Finding(
            path=path,
            delta_bytes=change.delta_bytes,
            category="unknown_manual_review",
            recommendation="信息不足，先确认所属软件、可再生性和官方迁移方式。",
            risk_level="medium",
            evidence="只掌握路径和大小变化，无法确认增长原因。",
        )

    def classify_growth(
        self, changes: list[Change], limit: int = 100
    ) -> list[Finding]:
        """只对最大的正增长项生成分类，避免报告噪声。"""

        positive = sorted(
            (item for item in changes if item.delta_bytes > 0),
            key=lambda item: item.delta_bytes,
            reverse=True,
        )
        return [self.classify(item) for item in positive[:limit]]
