"""Create a container version from a workspace and publish it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from gtm_agent.client import GTMClient
from gtm_agent.logging import get_logger

log = get_logger(__name__)


@dataclass
class PublishedVersion:
    version_id: str
    version_path: str
    container_version_url: str | None


def _extract_version(result: dict) -> dict:
    if isinstance(result, dict) and isinstance(result.get("containerVersion"), dict):
        return result["containerVersion"]
    return result


def publish(
    client: GTMClient,
    workspace_path: str,
    *,
    name: str | None = None,
    notes: str | None = None,
) -> PublishedVersion:
    version_name = name or f"gtm-agent {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"

    result = client.create_version(
        workspace_path,
        {"name": version_name, "notes": notes or ""},
    )
    version = _extract_version(result)

    version_path = version.get("path")
    if not isinstance(version_path, str):
        raise RuntimeError(
            f"create_version response did not include a containerVersion.path; got: {result!r}"
        )

    version_id = str(version.get("containerVersionId", ""))
    container_version_url = version.get("tagManagerUrl")
    if not isinstance(container_version_url, str):
        container_version_url = None

    client.publish_version(version_path)
    log.info("Published GTM version %s at %s", version_id, version_path)

    return PublishedVersion(
        version_id=version_id,
        version_path=version_path,
        container_version_url=container_version_url,
    )


__all__ = ["PublishedVersion", "publish"]
