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

    def finding_for_output(self, finding: dict[str, Any]) -> dict[str, Any]:
        if any(finding.get(key) for key in ("source_identity", "source_url", "source_digest", "transitive_depth")):
            return finding
        reported = finding.get("path")
        if not isinstance(reported, str) or "://" in reported:
            return finding
        path = self._repository_path(reported)
        return {**finding, "path": path} if path is not None else finding

    def rebase_result_locations(self, result: dict[str, Any]) -> None:
        """Update local artifact URIs in a copy of a SARIF result."""
        for field in ("locations", "relatedLocations"):
            locations = result.get(field)
            if not isinstance(locations, list):
                continue
            for location in locations:
                physical = location.get("physicalLocation") if isinstance(location, dict) else None
                artifact = physical.get("artifactLocation") if isinstance(physical, dict) else None
                if isinstance(artifact, dict):
                    self._rebase_artifact(artifact)

    def _rebase_artifact(self, artifact: dict[str, Any]) -> None:
        uri = artifact.get("uri")
        if not isinstance(uri, str) or "uriBaseId" in artifact:
            return
        properties = artifact.get("properties")
        if isinstance(properties, dict) and any(
            properties.get(key) for key in ("sourceIdentity", "sourceUrl", "sourceDigest", "transitiveDepth")
        ):
            return
        try:
            parts = urlsplit(uri)
        except ValueError:
            return
        if parts.query or parts.fragment:
            return
        if parts.scheme == "file" and parts.netloc in {"", "localhost"}:
            try:
                path = url2pathname(parts.path)
            except OSError:
                return
            if not Path(path).is_absolute():
                return
        elif not parts.scheme and not parts.netloc:
            path = unquote(parts.path)
        else:
            return
        repository_path = self._repository_path(path)
        if repository_path is not None:
            artifact["uri"] = quote(repository_path, safe="/!")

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
            # scanner's skill-relative interpretation when that file exists.
            if not (self.skill_dir / path).is_file():
                return path.as_posix()
        return (self.skill_prefix / path).as_posix()
