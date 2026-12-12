from __future__ import annotations

import os
import subprocess
from pathlib import Path


def changed_files_from_git(repo: Path | str, base_ref: str, head_ref: str = "HEAD") -> list[str]:
    # Disabling rename detection exposes both the deleted path and the added path.
    result = subprocess.run(
        ["git", "diff", "--name-only", "-z", "--no-renames", f"{base_ref}...{head_ref}", "--"],
        cwd=Path(repo),
        check=True,
        capture_output=True,
    )
    return [os.fsdecode(path) for path in result.stdout.split(b"\0") if path]


def fetch_ref(repo: Path | str, remote: str, ref: str) -> bool:
    result = subprocess.run(
        ["git", "fetch", "--no-tags", "--depth=1", remote, ref],
        cwd=Path(repo),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return result.returncode == 0
