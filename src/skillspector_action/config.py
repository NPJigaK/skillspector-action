from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .badges import BADGE_FORMATS


class ConfigError(ValueError):
    """An action input is invalid."""


class ScanPathError(ConfigError):
    """The configured scan path cannot be used."""


@dataclass(frozen=True)
class Config:
    path: Path
    output_dir: Path
    changed_only: bool = False
    fail_on: str = "none"
    min_score: int | None = None
    excludes: list[str] = field(default_factory=list)
    baseline: Path | None = None
    llm: bool = False
    workspace: Path | None = None
    event_name: str = ""
    event_path: Path | None = None
    changed_paths_file: Path | None = None
    max_findings: int | None = None
    count_severity: str = "all"
    on_empty: str | None = None
    changed_only_fallback: bool = False
    fail_on_assessment: str = "none"
    badge: bool = False
    badge_format: str = "summary"
    badge_label: str = "SkillSpector"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, workspace: Path | None = None) -> Config:
        source = env or os.environ
        workspace_path = Path(workspace or source.get("GITHUB_WORKSPACE", ".")).resolve()
        fail_on = _threshold(source, "INPUT_FAIL_ON")
        fail_on_assessment = _threshold(source, "INPUT_FAIL_ON_ASSESSMENT")
        badge_format = source.get("INPUT_BADGE_FORMAT", "").strip().lower() or "summary"
        if badge_format not in BADGE_FORMATS:
            raise ConfigError(f"INPUT_BADGE_FORMAT must be one of: {', '.join(sorted(BADGE_FORMATS))}")

        max_findings = _parse_max_findings(source.get("INPUT_MAX_FINDINGS", ""))
        count_severity = source.get("INPUT_COUNT_SEVERITY", "").strip().lower() or "all"
        if count_severity not in {"all", "info", "low", "medium", "high", "critical"}:
            raise ConfigError("INPUT_COUNT_SEVERITY must be one of: all, info, low, medium, high, critical")

        on_empty = source.get("INPUT_ON_EMPTY", "").strip().lower() or None
        if on_empty not in {None, "auto", "fail", "skip"}:
            raise ConfigError("INPUT_ON_EMPTY must be one of: auto, fail, skip")

        min_score = _optional_int(source.get("INPUT_MIN_SCORE", ""))
        baseline_value = source.get("INPUT_BASELINE", "").strip()
        event_path_value = source.get("GITHUB_EVENT_PATH", "").strip()
        changed_paths_value = source.get("SKILLSPECTOR_CHANGED_PATHS_FILE", "")

        return cls(
            path=_resolve_under_workspace(source.get("INPUT_PATH", "."), workspace_path),
            output_dir=_resolve_under_workspace(source.get("INPUT_OUTPUT_DIR", "skillspector-results"), workspace_path),
            changed_only=_parse_bool(source.get("INPUT_CHANGED_ONLY", "false")),
            fail_on=fail_on,
            min_score=min_score,
            excludes=_parse_list(source.get("INPUT_EXCLUDE", "")),
            baseline=_resolve_under_workspace(baseline_value, workspace_path) if baseline_value else None,
            llm=_parse_bool(source.get("INPUT_LLM", "false")),
            workspace=workspace_path,
            event_name=source.get("GITHUB_EVENT_NAME", ""),
            event_path=Path(event_path_value) if event_path_value else None,
            changed_paths_file=Path(changed_paths_value) if changed_paths_value else None,
            max_findings=max_findings,
            count_severity=count_severity,
            on_empty=on_empty,
            changed_only_fallback=_parse_bool(source.get("SKILLSPECTOR_CHANGED_ONLY_FALLBACK", "false")),
            fail_on_assessment=fail_on_assessment,
            badge=_parse_bool(source.get("INPUT_BADGE", "false")),
            badge_format=badge_format,
            badge_label=source.get("INPUT_BADGE_LABEL", "SkillSpector"),
        )

    def validate_scan_path(self) -> None:
        path = self.path
        label = f"scan path {str(path)!r}"
        try:
            mode = path.stat().st_mode
            if stat.S_ISDIR(mode):
                # Searching and listing a directory require different permissions on POSIX.
                os.stat(os.path.join(path, "."))
                with os.scandir(path) as entries:
                    next(entries, None)
            elif stat.S_ISREG(mode) and path.name == "SKILL.md":
                with path.open("rb") as manifest:
                    manifest.read(1)
            else:
                raise ScanPathError(f"The {label} must be a directory or a SKILL.md file.")
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise ScanPathError(f"The {label} does not exist.") from exc
        except PermissionError as exc:
            raise ScanPathError(f"Cannot read {label}. Check its permissions.") from exc
        except OSError as exc:
            raise ScanPathError(f"Cannot read {label}. {exc.strerror or exc}") from exc


def _resolve_under_workspace(value: str, workspace: Path) -> Path:
    path = Path(value or ".")
    return path if path.is_absolute() else workspace / path


def _threshold(source: Mapping[str, str], key: str) -> str:
    value = source.get(key, "").strip().lower() or "none"
    if value not in {"none", "low", "medium", "high", "critical"}:
        raise ConfigError(f"{key} must be one of: none, low, medium, high, critical")
    return value


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_list(value: str) -> list[str]:
    parts = []
    for chunk in value.replace(",", "\n").splitlines():
        item = chunk.strip()
        if item:
            parts.append(item)
    return parts


def _optional_int(value: str) -> int | None:
    value = value.strip()
    return int(value) if value else None


def _parse_max_findings(value: str) -> int | None:
    value = value.strip()
    if not value:
        return None
    if not (value.isascii() and value.isdecimal()):
        raise ConfigError("INPUT_MAX_FINDINGS must be a non-negative integer using ASCII digits (0-9)")
    try:
        return int(value)
    except ValueError as exc:
        raise ConfigError("INPUT_MAX_FINDINGS has too many digits") from exc
