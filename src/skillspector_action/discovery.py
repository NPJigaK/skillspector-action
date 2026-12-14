from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path
from typing import Iterable


def discover_skill_targets(root: Path | str, excludes: Iterable[str] = ()) -> list[Path]:
    scan_root = Path(root)
    patterns = tuple(pattern for pattern in excludes if pattern)

    if scan_root.is_file():
        return [] if _is_excluded(scan_root, scan_root.parent, patterns) else [scan_root]

    targets = []
    for skill_file in scan_root.rglob("SKILL.md"):
        target = skill_file.parent
        if not _is_excluded(target, scan_root, patterns) and not _is_excluded(skill_file, scan_root, patterns):
            targets.append(target)

    return sorted(set(targets), key=lambda path: path.as_posix())


def targets_for_changed_files(
    root: Path | str,
    changed_files: Iterable[str],
    excludes: Iterable[str] = (),
    *,
    workspace: Path | None = None,
) -> list[Path]:
    """Match Git paths relative to the workspace, or to the scan directory if omitted."""
    configured = Path(root)
    manifest = configured if configured.is_absolute() else configured.absolute()
    scan_root = configured.resolve()
    file_input = scan_root.is_file()
    owner_root = scan_root.parent if file_input else scan_root
    change_root = workspace.resolve() if workspace is not None else owner_root
    patterns = tuple(pattern for pattern in excludes if pattern)
    targets: set[Path] = set()

    if file_input:
        if _is_excluded(manifest, manifest.parent, patterns):
            return []
        # Git tracks the link itself as well as files beside its destination.
        # Resolve the parent separately to keep both directories visible.
        parents = {manifest.parent.resolve(), owner_root}

    for changed_file in changed_files:
        relative = Path(changed_file)
        if relative.anchor or ".." in relative.parts:
            continue
        # Keep the tracked entry's name even if it is a symlink or was deleted.
        candidate = change_root / relative
        if file_input:
            # Nested parents can give one change two names. An exclusion under
            # either name must apply to the entire change.
            matches = [parent for parent in parents if candidate.is_relative_to(parent)]
            if not matches or any(_is_excluded(candidate, parent, patterns) for parent in matches):
                continue
            # The scanner validates the name it is given, so it gets the
            # configured manifest and not the file a link resolves to (#105).
            return [manifest]
        # A Git change belongs to the directory containing its tracked entry.
        directory = candidate.parent if candidate != scan_root else scan_root
        target = _owning_skill_target(owner_root, directory)
        if target is None:
            continue
        if _is_excluded(target, scan_root, patterns) or _is_excluded(candidate, scan_root, patterns):
            continue
        targets.add(target)

    return sorted(targets, key=lambda path: path.as_posix())


def _owning_skill_target(root: Path, directory: Path) -> Path | None:
    current = directory
    while current.is_relative_to(root):
        # A removed directory can be replaced by a link to a different skill.
        if (current / "SKILL.md").is_file() and current.resolve() == current:
            return current
        if current == root:
            break
        current = current.parent
    return None


def _is_excluded(path: Path, root: Path, patterns: tuple[str, ...]) -> bool:
    if not patterns:
        return False
    rel_path = _relative_posix(path, root)
    return any(fnmatch(rel_path, pattern) or fnmatch(path.name, pattern) for pattern in patterns)


def _relative_posix(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()
