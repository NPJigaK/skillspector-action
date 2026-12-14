import json
import os
import subprocess
from pathlib import Path

import pytest

from skillspector_action.config import Config
from skillspector_action.gitdiff import changed_files_from_git
from skillspector_action.runner import ScanResult, run_action


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=repo, stderr=subprocess.PIPE)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    _git(workspace, "init")
    _git(workspace, "config", "user.email", "test@example.com")
    _git(workspace, "config", "user.name", "Test User")
    _git(workspace, "config", "core.quotePath", "true")
    _git(workspace, "config", "diff.renames", "true")
    _git(workspace, "config", "remote.origin.url", (tmp_path / "missing-origin").as_uri())
    return workspace


def _skill(repo: Path, path: str) -> Path:
    skill_dir = repo / path
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    return skill_dir


def _commit(repo: Path) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-gpg-sign", "-m", "Test snapshot")
    return _git(repo, "rev-parse", "HEAD").decode("ascii").strip()


def _scanned_targets(config: Config) -> list[Path]:
    scanned = []

    def scanner(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
        scanned.append(target)
        return ScanResult(
            json_report={"issues": [], "risk_assessment": {"score": 0}},
            sarif_report={
                "version": "2.1.0",
                "runs": [{"tool": {"driver": {"name": "skillspector"}}, "results": []}],
            },
        )

    assert run_action(config, scanner=scanner) == 0
    report = json.loads((config.output_dir / "results.json").read_text(encoding="utf-8"))
    assert report["scanned_count"] == len(scanned)
    return scanned


def _run_changed_scan(repo: Path, root: Path, base: str, excludes: list[str] | None = None) -> list[Path]:
    event_path = repo.parent / "event.json"
    event_path.write_text(json.dumps({"pull_request": {"base": {"sha": base}}}), encoding="utf-8")
    return _scanned_targets(
        Config(
            path=root,
            output_dir=repo.parent / "results",
            workspace=repo,
            changed_only=True,
            excludes=excludes or [],
            event_name="pull_request",
            event_path=event_path,
        )
    )


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ("skills/翻訳/notes.md\0".encode(), ["翻訳"]),
        (b"", []),
        (b"skills/alpha/notes.md", ["alpha", "翻訳"]),
        (None, ["alpha", "翻訳"]),
    ],
)
def test_prepared_paths_preserve_empty_and_unusable_diffs_without_git(
    tmp_path: Path, capsys, data: bytes | None, expected: list[str]
) -> None:
    workspace = tmp_path / "checkout"
    _skill(workspace, "skills/翻訳")
    _skill(workspace, "skills/alpha")
    changed_paths = tmp_path / "changed-paths"
    if data is not None:
        changed_paths.write_bytes(data)
    config = Config.from_env(
        {
            "INPUT_CHANGED_ONLY": "true",
            "INPUT_OUTPUT_DIR": str(tmp_path / "results"),
            "SKILLSPECTOR_CHANGED_PATHS_FILE": str(changed_paths),
        },
        workspace=workspace,
    )

    assert [target.name for target in _scanned_targets(config)] == expected
    fallback = "Changed-only fallback." in capsys.readouterr().err
    assert fallback == (expected == ["alpha", "翻訳"])


def test_changed_files_from_git_returns_changed_paths(repo: Path) -> None:
    skill_dir = _skill(repo, "skills/alpha")
    base = _commit(repo)
    (skill_dir / "notes.md").write_text("changed\n", encoding="utf-8")
    _commit(repo)

    assert changed_files_from_git(repo, base) == ["skills/alpha/notes.md"]


@pytest.mark.parametrize(
    ("folder", "filename"),
    [
        ("skills/翻訳", "notes.md"),
        (" collection/review skill", "notes with spaces.md"),
        pytest.param("skills/tab", "notes\tfile.md", marks=pytest.mark.skipif(os.name == "nt", reason="POSIX filename")),
        pytest.param("skills/line", "notes\nfile.md", marks=pytest.mark.skipif(os.name == "nt", reason="POSIX filename")),
        pytest.param("skills/space", "notes.md ", marks=pytest.mark.skipif(os.name == "nt", reason="POSIX filename")),
    ],
)
def test_preserves_path_names_when_selecting_changed_skills(repo: Path, folder: str, filename: str) -> None:
    owner = _skill(repo, folder)
    _skill(repo, (owner.parent / "untouched").relative_to(repo).as_posix())
    path = owner / filename
    path.write_text("before\n", encoding="utf-8")
    base = _commit(repo)
    path.write_text("after\n", encoding="utf-8")
    _commit(repo)

    assert changed_files_from_git(repo, base) == [path.relative_to(repo).as_posix()]
    assert _run_changed_scan(repo, repo, base) == [owner]
    assert _run_changed_scan(repo, owner.parent, base) == [owner]


def test_empty_diff_scans_no_skills(repo: Path) -> None:
    _skill(repo, "skills/alpha")
    base = _commit(repo)

    assert changed_files_from_git(repo, base) == []
    assert _run_changed_scan(repo, repo, base) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX filename with a non-UTF-8 byte")
def test_preserves_undecodable_filename_bytes(repo: Path) -> None:
    owner = _skill(repo, "skills/alpha")
    base = _commit(repo)
    filename = b"notes-\xff.md"
    (owner / os.fsdecode(filename)).write_text("notes\n", encoding="utf-8")
    _commit(repo)

    assert [os.fsencode(path) for path in changed_files_from_git(repo, base)] == [b"skills/alpha/" + filename]
    assert _run_changed_scan(repo, repo, base) == [owner]


def test_deleted_supporting_file_selects_surviving_skill(repo: Path) -> None:
    owner = _skill(repo, "skills/alpha")
    notes = owner / "docs/notes.md"
    notes.parent.mkdir()
    notes.write_text("notes\n", encoding="utf-8")
    base = _commit(repo)
    _git(repo, "rm", "--", "skills/alpha/docs/notes.md")
    _commit(repo)

    assert changed_files_from_git(repo, base) == ["skills/alpha/docs/notes.md"]
    assert _run_changed_scan(repo, repo, base) == [owner]


@pytest.mark.parametrize("destination", ["alpha", "beta"])
def test_rename_selects_both_owners_when_they_differ(repo: Path, destination: str) -> None:
    alpha = _skill(repo, "skills/alpha")
    beta = _skill(repo, "skills/beta")
    (alpha / "notes.md").write_text("notes\n", encoding="utf-8")
    base = _commit(repo)
    new_path = f"skills/{destination}/renamed.md"
    _git(repo, "mv", "--", "skills/alpha/notes.md", new_path)
    _commit(repo)

    assert set(changed_files_from_git(repo, base)) == {"skills/alpha/notes.md", new_path}
    assert _run_changed_scan(repo, repo, base) == ([alpha] if destination == "alpha" else [alpha, beta])


def test_removed_skill_is_not_scanned(repo: Path) -> None:
    _skill(repo, "skills/alpha")
    _skill(repo, "skills/beta")
    base = _commit(repo)
    _git(repo, "rm", "--", "skills/alpha/SKILL.md")
    _commit(repo)

    assert changed_files_from_git(repo, base) == ["skills/alpha/SKILL.md"]
    assert _run_changed_scan(repo, repo, base) == []


@pytest.mark.skipif(os.name == "nt", reason="symlink creation requires privileges on some Windows systems")
def test_type_change_selects_the_link_owner(repo: Path) -> None:
    alpha = _skill(repo, "skills/alpha")
    beta = _skill(repo, "skills/beta")
    notes = alpha / "notes.md"
    notes.write_text("notes\n", encoding="utf-8")
    (beta / "notes.md").write_text("other notes\n", encoding="utf-8")
    base = _commit(repo)
    notes.unlink()
    notes.symlink_to("../beta/notes.md")
    _commit(repo)

    assert changed_files_from_git(repo, base) == ["skills/alpha/notes.md"]
    assert _run_changed_scan(repo, repo, base) == [alpha]
    assert _run_changed_scan(repo, repo, base, excludes=["skills/alpha/notes.md"]) == []


@pytest.mark.skipif(os.name == "nt", reason="symlink creation requires privileges on some Windows systems")
def test_removed_skill_replaced_by_directory_link_is_not_scanned(repo: Path) -> None:
    alpha = _skill(repo, "skills/alpha")
    _skill(repo, "skills/beta")
    base = _commit(repo)
    _git(repo, "rm", "--", "skills/alpha/SKILL.md")
    if alpha.is_dir():
        alpha.rmdir()
    alpha.symlink_to("beta", target_is_directory=True)
    _commit(repo)

    assert set(changed_files_from_git(repo, base)) == {"skills/alpha", "skills/alpha/SKILL.md"}
    assert _run_changed_scan(repo, repo, base) == []


def test_changed_manifest_is_selected_as_the_manifest_with_an_explicit_file_input(
    repo: Path,
) -> None:
    alpha = _skill(repo, "skills/alpha")
    manifest = alpha / "SKILL.md"
    base = _commit(repo)
    manifest.write_text("# Updated skill\n", encoding="utf-8")
    _commit(repo)

    # A manifest given directly is the target in this mode too, as in a full scan.
    assert _run_changed_scan(repo, manifest, base) == [manifest]


@pytest.mark.skipif(os.name == "nt", reason="symlink creation requires privileges on some Windows systems")
@pytest.mark.parametrize("change", ["link", "sibling"])
def test_direct_manifest_tracks_changes_on_the_link_side(repo: Path, change: str) -> None:
    _skill(repo, "skills/alpha")
    _skill(repo, "skills/beta")
    selected = repo / "selected"
    selected.mkdir()
    manifest = selected / "SKILL.md"
    manifest.symlink_to("../skills/alpha/SKILL.md")
    base = _commit(repo)

    if change == "link":
        manifest.unlink()
        manifest.symlink_to("../skills/beta/SKILL.md")
        changed_path = "selected/SKILL.md"
    else:
        (selected / "notes.md").write_text("Updated notes\n", encoding="utf-8")
        changed_path = "selected/notes.md"
    _commit(repo)

    assert changed_files_from_git(repo, base) == [changed_path]
    assert _run_changed_scan(repo, manifest, base) == [manifest]
    assert _run_changed_scan(repo, manifest, base, excludes=["SKILL.md"]) == []


@pytest.mark.skipif(os.name == "nt", reason="symlink creation requires privileges on some Windows systems")
def test_nested_manifest_link_respects_excludes_relative_to_either_parent(repo: Path) -> None:
    (repo / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    selected = repo / "selected"
    selected.mkdir()
    manifest = selected / "SKILL.md"
    manifest.symlink_to("../SKILL.md")
    base = _commit(repo)

    (selected / "docs").mkdir()
    (selected / "docs/notes.md").write_text("Updated notes\n", encoding="utf-8")
    _commit(repo)

    assert _run_changed_scan(repo, manifest, base) == [manifest]
    assert _run_changed_scan(repo, manifest, base, excludes=["selected/docs/**"]) == []
    assert _run_changed_scan(repo, manifest, base, excludes=["docs/**"]) == []
