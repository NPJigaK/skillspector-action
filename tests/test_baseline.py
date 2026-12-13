import json
from pathlib import Path

from skillspector_action.baseline import filter_baselined_findings, message_hash


def test_baseline_suppresses_matching_finding(tmp_path: Path) -> None:
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        json.dumps(
            {
                "version": 1,
                "findings": [
                    {
                        "rule_id": "SS001",
                        "path": "skills/alpha/SKILL.md",
                        "message_hash": message_hash("dangerous instruction")[:16],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    findings = [
        {
            "rule_id": "SS001",
            "message": "dangerous instruction",
            "path": "skills/alpha/SKILL.md",
        },
        {
            "rule_id": "SS002",
            "message": "new issue",
            "path": "skills/alpha/SKILL.md",
        },
    ]

    active, suppressed = filter_baselined_findings(findings, baseline_path)

    assert active == [findings[1]]
    assert suppressed == [findings[0]]


def test_missing_baseline_keeps_all_findings(tmp_path: Path) -> None:
    findings = [{"rule_id": "SS001", "message": "issue", "path": "SKILL.md"}]

    active, suppressed = filter_baselined_findings(findings, tmp_path / "missing.json")

    assert active == findings
    assert suppressed == []


def _baseline(tmp_path: Path, path: str, message: str = "dangerous instruction", rule_id: str = "SS001") -> Path:
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        json.dumps(
            {
                "version": 1,
                "findings": [
                    {
                        "rule_id": rule_id,
                        "path": path,
                        "message_hash": message_hash(message)[:16],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return baseline_path


def _finding(path: str, message: str = "dangerous instruction", rule_id: str = "SS001") -> dict[str, str]:
    return {"rule_id": rule_id, "message": message, "path": path}


def test_a_dot_prefixed_baseline_entry_does_not_suppress_the_undotted_path(tmp_path: Path) -> None:
    baseline_path = _baseline(tmp_path, ".agents/SKILL.md")

    active, suppressed = filter_baselined_findings(
        [_finding(".agents/SKILL.md"), _finding("agents/SKILL.md")],
        baseline_path,
    )

    assert suppressed == [_finding(".agents/SKILL.md")]
    assert active == [_finding("agents/SKILL.md")]


def test_a_dot_prefixed_finding_is_not_suppressed_by_the_undotted_entry(tmp_path: Path) -> None:
    baseline_path = _baseline(tmp_path, "agents/SKILL.md")

    active, suppressed = filter_baselined_findings(
        [_finding("agents/SKILL.md"), _finding(".agents/SKILL.md")],
        baseline_path,
    )

    assert suppressed == [_finding("agents/SKILL.md")]
    assert active == [_finding(".agents/SKILL.md")]


def test_a_literal_dot_slash_prefix_still_matches_the_plain_path(tmp_path: Path) -> None:
    baseline_path = _baseline(tmp_path, "./agents/SKILL.md")

    active, suppressed = filter_baselined_findings(
        [_finding("agents/SKILL.md"), _finding(".agents/SKILL.md")],
        baseline_path,
    )

    assert suppressed == [_finding("agents/SKILL.md")]
    assert active == [_finding(".agents/SKILL.md")]


def test_an_absolute_path_is_not_the_same_entry_as_the_relative_one(tmp_path: Path) -> None:
    baseline_path = _baseline(tmp_path, "/repo/agents/SKILL.md")

    active, suppressed = filter_baselined_findings(
        [_finding("/repo/agents/SKILL.md"), _finding("repo/agents/SKILL.md")],
        baseline_path,
    )

    assert suppressed == [_finding("/repo/agents/SKILL.md")]
    assert active == [_finding("repo/agents/SKILL.md")]


def test_a_parent_directory_reference_is_not_the_same_entry_as_the_plain_path(tmp_path: Path) -> None:
    baseline_path = _baseline(tmp_path, "../agents/SKILL.md")

    active, suppressed = filter_baselined_findings(
        [_finding("../agents/SKILL.md"), _finding("agents/SKILL.md")],
        baseline_path,
    )

    assert suppressed == [_finding("../agents/SKILL.md")]
    assert active == [_finding("agents/SKILL.md")]


def test_backslash_separators_match_slash_separators(tmp_path: Path) -> None:
    baseline_path = _baseline(tmp_path, "skills\\alpha\\SKILL.md")

    active, suppressed = filter_baselined_findings(
        [_finding("skills/alpha/SKILL.md")],
        baseline_path,
    )

    assert suppressed == [_finding("skills/alpha/SKILL.md")]
    assert active == []


def test_repeated_dot_slash_prefixes_are_removed_but_leading_dots_are_kept(tmp_path: Path) -> None:
    baseline_path = _baseline(tmp_path, "././.agents/SKILL.md")

    active, suppressed = filter_baselined_findings(
        [_finding(".agents/SKILL.md"), _finding("agents/SKILL.md")],
        baseline_path,
    )

    assert suppressed == [_finding(".agents/SKILL.md")]
    assert active == [_finding("agents/SKILL.md")]
