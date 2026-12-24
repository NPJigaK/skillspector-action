from __future__ import annotations

import json
import unicodedata
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

BADGE_FORMATS = frozenset({"summary", "count", "status", "severity", "score", "policy", "coverage"})

_NEUTRAL = "#4b5563"
_GREEN = "#167346"
_AMBER = "#914d00"
_RED = "#b4232b"
_BLUE = "#1765a3"


def write_badges(
    output_dir: Path, summary: dict | None, *, label: str = "SkillSpector", format: str = "summary"
) -> tuple[Path, Path]:
    if format not in BADGE_FORMATS:
        raise ValueError("Unknown badge format")
    label = _bounded_label(label)
    message, color = _result(summary, format)
    if summary is not None and summary.get("scan_scope") == "changed-only":
        message += " · changed only"

    output_dir.mkdir(parents=True, exist_ok=True)
    svg_path = output_dir / "badge.svg"
    json_path = output_dir / "badge.json"
    endpoint = {"schemaVersion": 1, "label": label, "message": message, "color": color}
    svg_path.write_text(_svg(label, message, color), encoding="utf-8")
    json_path.write_text(json.dumps(endpoint, ensure_ascii=False) + "\n", encoding="utf-8")
    return svg_path, json_path


def _result(summary: dict | None, format: str) -> tuple[str, str]:
    if summary is None:
        return "scan error", _NEUTRAL
    if summary["scan_status"] in {"empty", "skipped"}:
        return "not scanned", _NEUTRAL
    coverage = summary["coverage"]
    if coverage["incomplete_count"]:
        return "incomplete", _NEUTRAL

    policy = summary["policy"]
    failed = not policy["passed"]
    total = summary["findings_count"]
    accepted = summary["suppressed_count"]
    if failed:
        color = _RED
    elif total:
        color = _AMBER
    elif accepted:
        color = _BLUE
    else:
        color = _GREEN

    if format == "policy":
        if failed:
            return "fail", color
        if policy["mode"] == "report-only":
            return "report only", color
        if policy["mode"] == "skipped":
            return "policy skipped", _NEUTRAL
        return "pass", color
    if format == "status":
        if failed:
            return "fail", color
        if total:
            return "findings", color
        return ("accepted" if accepted else "no findings"), color

    if format == "score":
        message = f"score {summary['risk_score']}"
    elif format == "coverage":
        percent = coverage["percent"]
        message = "coverage unknown" if percent is None else f"coverage {percent:g}%"
        if percent is None and not failed:
            color = _NEUTRAL
    elif format == "count":
        message = f"{total} findings" if total != 1 else "1 finding"
    elif format == "severity" and not total:
        message = "no findings"
    elif not total:
        message = f"0 open · {accepted} accepted" if accepted else "0 findings"
    else:
        counts = summary["severity_counts"]
        highest = next(level for level in ("critical", "high", "medium", "low", "info") if counts[level])
        if format == "severity":
            message = highest
        else:
            message = f"{counts[highest]} {highest}"
            if counts[highest] != total:
                message += f" · {total} total"
    return (f"fail · {message}" if failed else message), color


def _columns(character: str) -> int:
    if unicodedata.category(character) in {"Mn", "Me"}:
        return 0
    return 2 if unicodedata.east_asian_width(character) in {"W", "F"} else 1


def _bounded_label(label: str) -> str:
    # Remove XML-invalid code points and directional overrides before measuring text.
    clean = "".join(
        " " if char.isspace() else char
        for char in label
        if char.isspace() or unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Cn"}
    )
    clean = " ".join(clean.split()) or "SkillSpector"
    width = 0
    for index, char in enumerate(clean):
        width += _columns(char)
        if index >= 32 or width > 36:
            # Reserve one column and one code point for the ellipsis.
            end = min(index, 31)
            if sum(map(_columns, clean[:end])) >= 36:
                end -= 1
            return clean[:end].rstrip() + "…"
    return clean if width else "SkillSpector"


def _svg(label: str, message: str, color: str) -> str:
    # Explicit text lengths keep the layout stable across fallback fonts.
    label_width = 16 + 7 * sum(map(_columns, label))
    message_width = 16 + 7 * sum(map(_columns, message))
    width = label_width + message_width
    title = f"{label}: {message}"
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="22" viewBox="0 0 {width} 22" role="img" aria-label={quoteattr(title)}>
  <title>{escape(title)}</title>
  <rect width="{width}" height="22" rx="4" fill="{color}"/>
  <rect width="{label_width}" height="22" rx="4" fill="#374151"/>
  <rect x="{label_width - 4}" width="4" height="22" fill="#374151"/>
  <g fill="#fff" font-family="Verdana,DejaVu Sans,sans-serif" font-size="11" text-anchor="middle">
    <text x="{label_width / 2}" y="15" textLength="{label_width - 16}" lengthAdjust="spacingAndGlyphs">{escape(label)}</text>
    <text x="{label_width + message_width / 2}" y="15" textLength="{message_width - 16}" lengthAdjust="spacingAndGlyphs">{escape(message)}</text>
  </g>
</svg>
"""
