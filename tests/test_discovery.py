from pathlib import Path

from skillspector_action.discovery import discover_skill_targets, targets_for_changed_files


def test_discovers_skill_directories(tmp_path: Path) -> None:
    (tmp_path / "skills" / "alpha").mkdir(parents=True)
    (tmp_path / "skills" / "alpha" / "SKILL.md").write_text("# Alpha\n", encoding="utf-8")
    (tmp_path / "skills" / "beta").mkdir(parents=True)
    (tmp_path / "skills" / "beta" / "SKILL.md").write_text("# Beta\n", encoding="utf-8")

    assert discover_skill_targets(tmp_path) == [
        tmp_path / "skills" / "alpha",
        tmp_path / "skills" / "beta",
    ]


def test_single_skill_file_is_a_target(tmp_path: Path) -> None:
    skill_file = tmp_path / "SKILL.md"
    skill_file.write_text("# Root\n", encoding="utf-8")

    assert discover_skill_targets(skill_file) == [skill_file]


def test_a_direct_manifest_is_the_target_when_the_manifest_changes(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    manifest = skill_dir / "SKILL.md"
    manifest.write_text("# Alpha\n", encoding="utf-8")

    assert discover_skill_targets(manifest) == [manifest]
    assert targets_for_changed_files(manifest, ["SKILL.md"]) == [manifest]


def test_a_direct_manifest_is_the_target_when_a_supporting_file_changes(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    manifest = skill_dir / "SKILL.md"
    manifest.write_text("# Alpha\n", encoding="utf-8")
    (skill_dir / "notes.md").write_text("notes\n", encoding="utf-8")

    assert targets_for_changed_files(manifest, ["notes.md"]) == [manifest]


def test_a_direct_manifest_ignores_a_change_outside_its_directory(tmp_path: Path) -> None:
    manifest = tmp_path / "skills" / "alpha" / "SKILL.md"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("# Alpha\n", encoding="utf-8")

    assert targets_for_changed_files(manifest, ["../beta/notes.md"]) == []


def test_changed_files_map_to_owning_skill_directory(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Alpha\n", encoding="utf-8")
    (skill_dir / "notes.md").write_text("notes\n", encoding="utf-8")

    assert targets_for_changed_files(tmp_path, ["skills/alpha/notes.md"]) == [skill_dir]


def test_removed_manifest_replaced_by_directory_is_not_a_skill(tmp_path: Path) -> None:
    manifest = tmp_path / "skills/alpha/SKILL.md"
    manifest.mkdir(parents=True)
    (manifest / "notes.md").write_text("notes\n", encoding="utf-8")

    assert targets_for_changed_files(tmp_path, ["skills/alpha/SKILL.md", "skills/alpha/SKILL.md/notes.md"]) == []


def test_excludes_remove_discovered_and_changed_targets(tmp_path: Path) -> None:
    alpha = tmp_path / "skills" / "alpha"
    beta = tmp_path / "skills" / "beta"
    alpha.mkdir(parents=True)
    beta.mkdir(parents=True)
    (alpha / "SKILL.md").write_text("# Alpha\n", encoding="utf-8")
    (beta / "SKILL.md").write_text("# Beta\n", encoding="utf-8")

    assert discover_skill_targets(tmp_path, excludes=["skills/beta/**", "skills/beta"]) == [alpha]
    assert targets_for_changed_files(
        tmp_path,
        ["skills/alpha/SKILL.md", "skills/beta/SKILL.md"],
        excludes=["skills/beta/**", "skills/beta"],
    ) == [alpha]


def test_a_direct_manifest_tolerates_a_self_referencing_symlink(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    manifest = skill_dir / "SKILL.md"
    manifest.write_text("# Alpha\n", encoding="utf-8")
    (skill_dir / "notes.md").symlink_to("notes.md")

    assert targets_for_changed_files(manifest, ["SKILL.md", "notes.md"]) == [manifest]


def test_a_direct_manifest_excludes_a_symlink_by_its_tracked_name(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    manifest = skill_dir / "SKILL.md"
    manifest.write_text("# Alpha\n", encoding="utf-8")
    (skill_dir / "other.txt").write_text("other\n", encoding="utf-8")
    (skill_dir / "notes.md").symlink_to("other.txt")

    assert targets_for_changed_files(manifest, ["notes.md"], excludes=["notes.md"]) == []


def test_a_direct_manifest_excludes_its_configured_name_when_it_is_a_symlink(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "other.md").write_text("# Other\n", encoding="utf-8")
    (skill_dir / "SKILL.md").symlink_to("other.md")

    assert targets_for_changed_files(
        skill_dir / "SKILL.md", ["SKILL.md"], excludes=["SKILL.md"]
    ) == []


def test_a_direct_manifest_keeps_its_configured_name_as_the_target(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "other.md").write_text("# Other\n", encoding="utf-8")
    manifest = skill_dir / "SKILL.md"
    manifest.symlink_to("other.md")

    assert targets_for_changed_files(manifest, ["SKILL.md"]) == [manifest]


def test_a_direct_manifest_excludes_itself_by_a_pattern(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    manifest = skill_dir / "SKILL.md"
    manifest.write_text("# Alpha\n", encoding="utf-8")

    assert targets_for_changed_files(manifest, ["SKILL.md"], excludes=["*.md"]) == []


def test_a_direct_manifest_excluded_self_link_still_scans(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    manifest = skill_dir / "SKILL.md"
    manifest.write_text("# Alpha\n", encoding="utf-8")
    (skill_dir / "notes.md").symlink_to("notes.md")

    assert targets_for_changed_files(
        manifest, ["SKILL.md", "notes.md"], excludes=["notes.md"]
    ) == [manifest]
