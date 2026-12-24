"""Publish a small, validated summary from a read-only PR workflow."""

import io
import json
import os
import re
import sys
import zipfile
import zlib
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

SCOPE = "skills"
SCAN_PATH = ".github/workflows/skillspector-scan.yml"
SEVERITIES = ("info", "low", "medium", "high", "critical")
MAX_BYTES = 8192
REASONS = {
    "skills-scanned": "Skills scanned",
    "full-scan-fallback": "Changed-only scan fell back to a full scan",
    "no-matching-skills": "No matching skills",
    "no-changed-skills": "No changed skills",
    "no-matching-skills-after-fallback": "Full scan after fallback found no matching skills",
}


def require(condition):
    if not condition:
        raise ValueError("Invalid feedback or run metadata")


def fields(value, *keys):
    require(type(value) is dict and value.keys() == set(keys))
    return value


def integer(value, minimum=0, maximum=2**63 - 1):
    require(type(value) is int and minimum <= value <= maximum)
    return value


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def policy_lines(policy, counts, score, scanned, severity):
    fields(policy, "mode", "passed", "failures")
    mode = policy["mode"]
    failures = policy["failures"]
    require(mode in ("enforced", "report-only", "skipped"))
    require(type(failures) is list and len(failures) <= 5)
    require(policy["passed"] is (not failures))
    require(mode == "enforced" or not failures)
    outcome = "skipped" if mode == "skipped" else ("failed" if failures else "passed")
    lines = ["**Report only**"] if mode == "report-only" else [f"Policy ({mode}) **{outcome}**"]
    seen = set()
    for failure in failures:
        check = failure["check"]
        require(check not in seen)
        seen.add(check)
        extra = ["count_severity"] if check == "max-findings" else []
        fields(failure, "check", "actual", "limit", *extra)
        actual, limit = failure["actual"], failure["limit"]
        if check == "on-empty":
            require(integer(actual) == scanned == 0 and integer(limit) == 1)
            lines.append("- `on-empty` requires at least one skill.")
        elif check == "min-score":
            require(integer(actual) == score and actual >= integer(limit, -(2**63)))
            lines.append(f"- `min-score` reached ({actual} ≥ {limit}).")
        elif check == "max-findings":
            threshold = failure["count_severity"]
            require(threshold in ("all", *SEVERITIES))
            start = 0 if threshold == "all" else SEVERITIES.index(threshold)
            require(integer(actual) == sum(counts[s] for s in SEVERITIES[start:]))
            require(actual > integer(limit))
            label = "all" if threshold == "all" else f"{threshold} and above"
            lines.append(f"- `max-findings` ({label}) exceeded ({actual} > {limit}).")
        else:
            require(check in ("fail-on", "fail-on-assessment") and limit in SEVERITIES[1:])
            if check == "fail-on":
                require(actual == severity)
            if check == "fail-on-assessment" and actual in ("missing", "incomplete"):
                lines.append(f"- `{check}` requires an assessment at the {limit} threshold. Assessment {actual}.")
            else:
                require(actual in SEVERITIES and SEVERITIES.index(actual) >= SEVERITIES.index(limit))
                lines.append(f"- `{check}` reached ({actual} ≥ {limit}).")
    return lines


def feedback_lines(data, conclusion):
    require(0 < len(data) <= MAX_BYTES)
    result = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)
    fields(
        result,
        "scan_scope",
        "scan_status",
        "scan_reason",
        "scanned_count",
        "findings_count",
        "suppressed_count",
        "risk_score",
        "risk_severity",
        "severity_counts",
        "coverage",
        "policy",
    )
    scope, status, reason = result["scan_scope"], result["scan_status"], result["scan_reason"]
    require(scope in ("full", "changed-only") and reason in REASONS)
    scanned = integer(result["scanned_count"])
    require(status == "completed" if scanned else status in ("empty", "skipped"))
    require((reason in ("skills-scanned", "full-scan-fallback")) == bool(scanned))
    if reason != "skills-scanned":
        require((reason == "no-changed-skills") == (scope == "changed-only"))
    counts = fields(result["severity_counts"], *SEVERITIES)
    active = integer(result["findings_count"])
    require(sum(integer(counts[s]) for s in SEVERITIES) == active)
    suppressed = integer(result["suppressed_count"])
    score = integer(result["risk_score"], maximum=100)
    severity = result["risk_severity"]
    require(severity in ("none", *SEVERITIES))
    require(scanned or (active == suppressed == score == 0 and severity == "none"))
    coverage = fields(result["coverage"], "incomplete_count", "reported_count", "percent")
    incomplete = integer(coverage["incomplete_count"], maximum=scanned)
    reported = integer(coverage["reported_count"], maximum=scanned)
    percent = coverage["percent"]
    require(percent is None or (type(percent) in (int, float) and 0 <= percent <= 100))
    if percent is not None:
        require(reported == scanned > 0 and (percent == 100 or incomplete > 0))
    policy = result["policy"]
    lines = policy_lines(policy, counts, score, scanned, severity)
    failed = policy["mode"] == "enforced" and not policy["passed"]
    require(conclusion == ("failure" if failed else "success"))
    require((status == "skipped") == (policy["mode"] == "skipped"))
    title = "Partial scan" if incomplete else status.capitalize()
    heading = f"**{title}** · {scope} · {REASONS[reason]}"
    if not scanned:
        return [heading, "No skills were scanned.", *lines]
    coverage_label = "unknown" if percent is None else f"{percent:.2f}%"
    return [
        heading,
        f"Minimum coverage {coverage_label} · {scanned} scanned · {reported} reporting coverage · {incomplete} incomplete",
        f"Active findings **{active}** · {suppressed} suppressed · Risk {severity} ({score})",
        " · ".join(f"{s.capitalize()} {counts[s]}" for s in reversed(SEVERITIES)),
        *lines,
    ]


def unpack(archive):
    # Read a single member in memory. Never extract paths supplied by the scan.
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        members = bundle.infolist()
        require(len(members) == 1 and members[0].filename == "feedback.json")
        require(members[0].file_size <= MAX_BYTES)
        require(members[0].compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
        with bundle.open(members[0]) as stream:
            return stream.read(MAX_BYTES + 1)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class GitHub:
    def __init__(self, repository, token):
        require(re.fullmatch(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+", repository))
        self.repository = repository
        self.base = f"https://api.github.com/repos/{repository}"
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}

    def request(self, path, method="GET", body=None):
        data = json.dumps({"body": body}).encode() if body is not None else None
        request = Request(self.base + path, data=data, headers=self.headers, method=method)
        with build_opener(NoRedirect).open(request, timeout=15) as response:
            return json.load(response)

    def download(self, artifact):
        request = Request(f"{self.base}/actions/artifacts/{integer(artifact)}/zip", headers=self.headers)
        try:
            with build_opener(NoRedirect).open(request, timeout=15) as response:
                return response.read(65536 + 1)
        except HTTPError as error:
            location = error.headers.get("Location", "")
            require(error.code == 302 and urlsplit(location).scheme == "https")
        # The signed download URL needs no API credentials.
        with urlopen(location, timeout=15) as response:
            return response.read(65536 + 1)


def feedback(api, run):
    name = f"skillspector-feedback-{integer(run['run_attempt'])}"
    artifacts = api.request(f"/actions/runs/{integer(run['id'])}/artifacts?name={name}")["artifacts"]
    require(len(artifacts) == 1 and artifacts[0]["name"] == name)
    require(integer(artifacts[0]["size_in_bytes"]) <= 65536)
    archive = api.download(artifacts[0]["id"])
    require(len(archive) <= 65536)
    return feedback_lines(unpack(archive), run["conclusion"])


def associated(run, repository_id, number, sha):
    prs = run["pull_requests"]
    return (
        run["event"] == "pull_request"
        and run["path"] == SCAN_PATH
        and run["head_repository"]["id"] == repository_id
        and run["head_sha"] == sha
        and len(prs) == 1
        and prs[0]["number"] == number
        and prs[0]["head"]["sha"] == sha
    )


def order(run):
    return integer(run["run_number"]), integer(run["run_attempt"])


def publish(api, event):
    trigger = event["workflow_run"]
    repo_id = integer(event["repository"]["id"])
    prs = trigger["pull_requests"]
    if len(prs) != 1 or trigger["head_repository"]["id"] != repo_id:
        return
    number = integer(prs[0]["number"])
    sha = trigger["head_sha"]
    require(re.fullmatch(r"[0-9a-f]{40}", sha))
    if not associated(trigger, repo_id, number, sha):
        return
    pr = api.request(f"/pulls/{number}")
    if pr["state"] != "open" or pr["head"]["repo"]["id"] != repo_id:
        return
    current_sha = pr["head"]["sha"]
    require(re.fullmatch(r"[0-9a-f]{40}", current_sha))
    # A newer pending publisher may have been displaced by a late completion.
    # Always select the newest completed scan for this PR and current head.
    workflow = integer(trigger["workflow_id"])
    runs = api.request(
        f"/actions/workflows/{workflow}/runs?event=pull_request&status=completed&head_sha={current_sha}&per_page=100"
    )
    require(runs["total_count"] <= 100)
    candidates = [r for r in runs["workflow_runs"] if associated(r, repo_id, number, current_sha)]
    if not candidates:
        return
    run = max(candidates, key=order)
    require(current_sha != sha or order(run) >= order(trigger))
    version = order(run)
    marker = f"<!-- skillspector:{SCOPE} -->"
    prefix = f"{marker}\n<!-- scan:{version[0]}:{version[1]} -->"
    existing = None
    for page in range(1, 11):
        comments = api.request(f"/issues/{number}/comments?per_page=100&page={page}")
        for comment in comments:
            if comment["user"]["login"] != "github-actions[bot]" or not comment["body"].startswith(marker + "\n"):
                continue
            require(existing is None)
            existing = comment
            previous = re.match(r"<!-- scan:([0-9]+):([0-9]+) -->", comment["body"][len(marker) + 1 :])
            if previous and tuple(map(int, previous.groups())) >= version:
                return
        if len(comments) < 100:
            break
    else:
        raise ValueError("Too many comments")
    try:
        lines = feedback(api, run)
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        zipfile.BadZipFile,
        RuntimeError,
        RecursionError,
        zlib.error,
    ):
        lines = ["**Scan error** · No valid scan result was available."]
    url = f"https://github.com/{api.repository}/actions/runs/{integer(run['id'])}/attempts/{version[1]}"
    body = "\n\n".join([prefix, f"### SkillSpector · {SCOPE}", *lines, f"[View scan run]({url})"])
    require(len(body) <= 2048)
    if api.request(f"/pulls/{number}")["head"]["sha"] != current_sha:
        return
    if existing:
        api.request(f"/issues/comments/{integer(existing['id'])}", "PATCH", body)
    else:
        api.request(f"/issues/{number}/comments", "POST", body)


if __name__ == "__main__":
    try:
        api = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"])
        publish(api, json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8")))
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        # Keep untrusted data, signed URLs and credentials out of the log.
        print("::warning::SkillSpector comment unavailable. See the scan run and job summary.", file=sys.stderr)
