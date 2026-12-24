import json
from pathlib import Path
from xml.etree import ElementTree

import pytest

from skillspector_action.badges import BADGE_FORMATS, write_badges


def _summary(*, accepted=0, mode="enforced", failed=False, **counts):
    severity_counts = dict.fromkeys(("critical", "high", "medium", "low", "info"), 0)
    severity_counts.update(counts)
    return {
        "scan_status": "completed",
        "scan_scope": "full",
        "findings_count": sum(counts.values()),
        "suppressed_count": accepted,
        "severity_counts": severity_counts,
        "risk_score": 91,
        "risk_severity": "critical",
        "coverage": {"reported_count": 1, "incomplete_count": 0, "percent": 100.0},
        "policy": {"mode": mode, "passed": not failed, "failures": [{"check": "min-score"}] if failed else []},
    }


def _badge(directory: Path, summary, **options):
    svg_path, json_path = write_badges(directory, summary, **options)
    assert (svg_path, json_path) == (directory / "badge.svg", directory / "badge.json")
    endpoint = json.loads(json_path.read_text(encoding="utf-8"))
    assert endpoint.keys() == {"schemaVersion", "label", "message", "color"}
    assert endpoint["schemaVersion"] == 1
    root = ElementTree.parse(svg_path).getroot()
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    assert root.attrib["role"] == "img"
    assert root.attrib["aria-label"] == f"{endpoint['label']}: {endpoint['message']}"
    assert root.findtext("{*}title") == root.attrib["aria-label"]
    assert [node.text for node in root.findall(".//{*}text")] == [endpoint["label"], endpoint["message"]]
    assert root.find("{*}rect").attrib["fill"] == endpoint["color"]
    return endpoint


@pytest.mark.parametrize(
    ("summary", "message", "color"),
    [
        (_summary(), "0 findings", "#167346"),
        (_summary(high=3, low=27), "3 high · 30 total", "#914d00"),
        (_summary(critical=1, failed=True), "fail · 1 critical", "#b4232b"),
        (_summary(failed=True), "fail · 0 findings", "#b4232b"),
        (_summary(accepted=5), "0 open · 5 accepted", "#1765a3"),
        (_summary(critical=1, mode="report-only"), "1 critical", "#914d00"),
    ],
)
def test_summary_badges(tmp_path, summary, message, color):
    assert _badge(tmp_path, summary) == {
        "schemaVersion": 1,
        "label": "SkillSpector",
        "message": message,
        "color": color,
    }


@pytest.mark.parametrize(
    ("format", "message"),
    [
        ("summary", "3 high · 30 total"),
        ("count", "30 findings"),
        ("status", "findings"),
        ("severity", "high"),
        ("score", "score 91"),
        ("policy", "pass"),
        ("coverage", "coverage 100%"),
    ],
)
def test_changed_only_formats_use_distinct_measures(tmp_path, format, message):
    summary = _summary(high=3, low=27, accepted=4)
    summary["scan_scope"] = "changed-only"
    summary["policy"]["count_severity"] = "high"
    badge = _badge(tmp_path, summary, format=format)
    assert badge["message"] == f"{message} · changed only"


@pytest.mark.parametrize("format", sorted(BADGE_FORMATS))
def test_unavailable_results_take_precedence_over_policy(tmp_path, format):
    for status in ("empty", "skipped"):
        result = _badge(tmp_path, {"scan_status": status, "scan_scope": "changed-only"}, format=format)
        assert result["message"] == "not scanned · changed only"
        assert result["color"] == "#4b5563"
    summary = _summary(failed=True, critical=1)
    summary["coverage"].update(incomplete_count=1, percent=80)
    assert _badge(tmp_path, summary, format=format)["message"] == "incomplete"
    assert _badge(tmp_path, None, format=format)["message"] == "scan error"


def test_report_only_and_missing_coverage(tmp_path):
    summary = _summary(critical=1, mode="report-only")
    summary["coverage"].update(reported_count=0, percent=None)
    assert _badge(tmp_path, summary, format="policy")["message"] == "report only"
    badge = _badge(tmp_path, summary, format="coverage")
    assert badge["message"] == "coverage unknown"
    assert badge["color"] == "#4b5563"


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("  日本語 🔎 <&>\"'\t\r\nZIP  ", "日本語 🔎 <&>\"' ZIP"),
        ("a\x00\x01\ud800\ufffe\uffff\u202eb", "ab"),
        ("\u202e\x00 ", "SkillSpector"),
        ("\u0300\u0301", "SkillSpector"),
        ("A" * 10000, "A" * 31 + "…"),
        ("界" * 18, "界" * 18),
        ("界" * 19, "界" * 17 + "…"),
    ],
)
def test_static_svg_and_bounded_unicode_label(tmp_path, label, expected):
    assert _badge(tmp_path, _summary(), label=label)["label"] == expected
    root = ElementTree.parse(tmp_path / "badge.svg").getroot()
    assert int(root.attrib["width"]) <= 16 + 7 * 36 + 16 + 7 * len("0 findings")
    assert {node.tag.split("}")[-1] for node in root.iter()} == {"svg", "title", "rect", "g", "text"}
    assert all(not key.startswith(("on", "href")) for node in root.iter() for key in node.attrib)


def test_repeated_writes_do_not_disclose_raw_reports_or_retain_old_result(tmp_path):
    summary = _summary(high=1)
    summary["findings"] = [{"path": "private/SKILL.md", "message": "secret", "tags": ["token"]}]
    summary["policy"]["failures"] = [{"message": "secret"}]
    directory = tmp_path / "reports"
    _badge(directory, summary, label="ZIP")
    for path in directory.iterdir():
        assert all(value not in path.read_text(encoding="utf-8") for value in ("private", "secret", "token"))
    _badge(directory, None)
    for path in directory.iterdir():
        assert "ZIP" not in path.read_text(encoding="utf-8")


def test_unknown_format_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="Unknown badge format"):
        write_badges(tmp_path, _summary(), format="other")
    assert not list(tmp_path.iterdir())
