from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit
from urllib.request import url2pathname


class ReportPaths:
    """Translate local scanner locations into repository-relative paths."""

    def __init__(self, workspace: Path, target: Path) -> None:
        self.workspace = workspace.resolve()
        target = target.resolve()
        self.single_file = target if target.is_file() else None
        self.skill_dir = target.parent if self.single_file is not None else target
        self.skill_prefix = (
            self.skill_dir.relative_to(self.workspace) if self.skill_dir.is_relative_to(self.workspace) else None
        )

    def path_for_finding(self, finding: dict[str, Any]) -> str | None:
        if any(finding.get(key) for key in ("source_identity", "source_url", "source_digest", "transitive_depth")):
            return None
        reported = finding.get("path")
        if not isinstance(reported, str) or "://" in reported:
            return None
        return self._repository_path(reported)

    def paths_for_sarif_location(self, location: object) -> tuple[str, str] | None:
        """Return the decoded scanner path and repository path for a SARIF location."""
        artifact = _artifact_location(location)
        return self._artifact_paths(artifact) if artifact is not None else None

    def rebase_result_locations(self, result: dict[str, Any]) -> None:
        """Update local artifact URIs in a copy of a SARIF result."""
        for field in ("locations", "relatedLocations"):
            locations = result.get(field)
            if not isinstance(locations, list):
                continue
            for location in locations:
                artifact = _artifact_location(location)
                if artifact is None:
                    continue
                paths = self._artifact_paths(artifact)
                if paths is not None:
                    _, repository_path = paths
                    artifact["uri"] = quote(repository_path, safe="/!")

    def _artifact_paths(self, artifact: dict[str, Any]) -> tuple[str, str] | None:
        uri = artifact.get("uri")
        if not isinstance(uri, str) or "uriBaseId" in artifact:
            return None
        properties = artifact.get("properties")
        if isinstance(properties, dict) and any(
            properties.get(key) for key in ("sourceIdentity", "sourceUrl", "sourceDigest", "transitiveDepth")
        ):
            return None
        try:
            parts = urlsplit(uri)
        except ValueError:
            return None
        if parts.query or parts.fragment:
            return None
        if parts.scheme == "file" and parts.netloc in {"", "localhost"}:
            try:
                path = url2pathname(parts.path)
            except OSError:
                return None
            if not Path(path).is_absolute():
                return None
        elif not parts.scheme and not parts.netloc:
            path = unquote(parts.path)
        else:
            return None
        repository_path = self._repository_path(path)
        return (path, repository_path) if repository_path is not None else None

    def _repository_path(self, reported: str) -> str | None:
        if self.skill_prefix is None or not reported:
            return None
        path = Path(reported)
        if not path.parts or ".." in path.parts:
            return None
        if path.is_absolute():
            return path.relative_to(self.workspace).as_posix() if path.is_relative_to(self.workspace) else None
        if path.anchor:
            return None
        if self.single_file is not None and self.single_file == self.workspace / path:
            return path.as_posix()
        if self.skill_prefix.parts and path.is_relative_to(self.skill_prefix):
            # Older reports may already include the repository prefix. Prefer the
            # scanner's skill-relative interpretation when that file or the
            # archive containing the reported member exists inside the skill.
            if not (self.skill_dir / path).is_file():
                outer_file, archive_separator, _ = path.as_posix().partition("!/")
                if not archive_separator or not (self.skill_dir / outer_file).is_file():
                    return path.as_posix()
        return (self.skill_prefix / path).as_posix()


def _artifact_location(location: object) -> dict[str, Any] | None:
    physical = location.get("physicalLocation") if isinstance(location, dict) else None
    artifact = physical.get("artifactLocation") if isinstance(physical, dict) else None
    return artifact if isinstance(artifact, dict) else None
