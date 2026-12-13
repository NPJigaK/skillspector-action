from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath
from typing import Any


def message_hash(message: str) -> str:
    normalized = " ".join(str(message).split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class RepositoryBaseline:
    """Match Action findings by their repository-relative paths."""

    def __init__(self, baseline_path: Path | str | None) -> None:
        self._entries: dict[str, list[dict[str, str]]] = {}
        self._legacy_paths: dict[str, set[str]] = {}
        self._separator_aliases: dict[str, set[str]] = {}
        for entry in _load_entries(baseline_path):
            path = _repository_entry_path(entry.get("path"))
            if path is None:
                continue
            self._entries.setdefault(path, []).append(entry)
            if "\\" in path:
                using_slashes = _repository_entry_path(path.replace("\\", "/"))
                if using_slashes is not None:
                    self._separator_aliases.setdefault(using_slashes, set()).add(path)

    def __bool__(self) -> bool:
        return bool(self._entries)

    def matches(self, finding: dict[str, Any], path: str | None, *, scanner_path: str) -> bool:
        if path is None or not self._entries:
            return False
        legacy_path = _repository_entry_path(scanner_path)
        alternatives = set(self._separator_aliases.get(path, ()))
        if legacy_path is not None and legacy_path != path:
            alternatives.add(legacy_path)
            alternatives.update(self._separator_aliases.get(legacy_path, ()))
        alternatives.discard(path)
        for alternative in alternatives:
            legacy_entries = self._entries.get(alternative)
            if legacy_entries and _matches_rule_and_message(finding, legacy_entries):
                self._legacy_paths.setdefault(alternative, set()).add(path)
        entries = self._entries.get(path)
        return bool(entries) and _matches_rule_and_message(finding, entries)

    def migration_warnings(self) -> Iterator[str]:
        for legacy_path, paths in sorted(self._legacy_paths.items()):
            examples = ", ".join(repr(path) for path in sorted(paths)[:5])
            if len(paths) > 5:
                examples += f" and {len(paths) - 5} more"
            yield (
                f"Baseline path {legacy_path!r} was ignored for {examples}. "
                "Use the repository-relative path of each finding that was approved."
            )


def _repository_entry_path(path: object) -> str | None:
    if not isinstance(path, str):
        return None
    relative = PurePosixPath(path)
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        return None
    return relative.as_posix()


def filter_baselined_findings(
    findings: list[dict[str, Any]],
    baseline_path: Path | str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    entries = _load_entries(baseline_path)
    if not entries:
        return findings, []

    active: list[dict[str, Any]] = []
    suppressed: list[dict[str, Any]] = []
    for finding in findings:
        if _matches_any(finding, entries):
            suppressed.append(finding)
        else:
            active.append(finding)
    return active, suppressed


def is_baselined_finding(finding: dict[str, Any], baseline_path: Path | str | None) -> bool:
    entries = _load_entries(baseline_path)
    return bool(entries) and _matches_any(finding, entries)


def _load_entries(baseline_path: Path | str | None) -> list[dict[str, str]]:
    if not baseline_path:
        return []
    path = Path(baseline_path)
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("findings", [])
    return [entry for entry in entries if isinstance(entry, dict)]


def _matches_any(finding: dict[str, Any], entries: list[dict[str, str]]) -> bool:
    path = _normalize_path(_finding_path(finding))
    same_path = (entry for entry in entries if path == _normalize_path(str(entry.get("path", ""))))
    return _matches_rule_and_message(finding, same_path)


def _matches_rule_and_message(finding: dict[str, Any], entries: Iterable[dict[str, str]]) -> bool:
    rule_id = _finding_rule_id(finding)
    digest = message_hash(_finding_message(finding))
    for entry in entries:
        entry_hash = str(entry.get("message_hash", ""))
        if rule_id == str(entry.get("rule_id", "")) and entry_hash and digest.startswith(entry_hash):
            return True
    return False


def _finding_rule_id(finding: dict[str, Any]) -> str:
    return str(finding.get("rule_id") or finding.get("ruleId") or finding.get("rule") or "")


def _finding_message(finding: dict[str, Any]) -> str:
    return str(finding.get("message") or finding.get("description") or finding.get("text") or "")


def _finding_path(finding: dict[str, Any]) -> str:
    if finding.get("path"):
        return str(finding["path"])
    location = finding.get("location")
    if isinstance(location, dict) and location.get("path"):
        return str(location["path"])
    locations = finding.get("locations")
    if isinstance(locations, list) and locations:
        physical = locations[0].get("physicalLocation", {}) if isinstance(locations[0], dict) else {}
        artifact = physical.get("artifactLocation", {}) if isinstance(physical, dict) else {}
        uri = artifact.get("uri") if isinstance(artifact, dict) else None
        if uri:
            return str(uri)
    return ""


def _normalize_path(path: str) -> str:
    """Normalize a path so a baseline entry and a finding can be compared.

    Only a literal ``./`` prefix is removed, and it is removed repeatedly so
    that ``././skills/SKILL.md`` equals ``skills/SKILL.md``. Leading dots that
    are part of a name are kept: ``.agents/SKILL.md`` and ``agents/SKILL.md``
    are different paths, and a baseline entry for one must not suppress the
    other (issue #35).

    Backslashes become slashes, because a Windows finding may carry them.
    An absolute path keeps its leading slash and a parent reference keeps its
    ``..``, so ``/repo/a`` never matches ``repo/a`` and ``../a`` never matches
    ``a``.
    """
    normalized = path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized
