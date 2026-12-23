"""Basic Memory project registration protocol."""

from pathlib import Path
from uuid import UUID

import httpx


async def update_project_path(url: object, external_id: str, target: Path) -> None:
    """BM config sync alone does not move an existing registration."""
    if not isinstance(url, str) or not target.is_absolute():
        raise ValueError("Invalid project registration")
    project_id = UUID(external_id)
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            response = await client.patch(
                f"{url}/v2/projects/{project_id}", json={"path": str(target)}
            )
            response.raise_for_status()
    except httpx.HTTPError as error:
        raise OSError("Project path update unavailable") from error


async def sync_registry(url: object) -> None:
    if not isinstance(url, str):
        raise ValueError("Missing runtime endpoint")
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            response = await client.post(f"{url}/v2/projects/config/sync")
            response.raise_for_status()
    except httpx.HTTPError as error:
        raise OSError("Project registration unavailable") from error


async def project_index_status(url: object, external_id: str) -> dict[str, object]:
    """Read a project index snapshot without asking the runtime to start.

    The response is normalized to plain Python values so application code can
    verify a checkpoint without depending on Basic Memory's response models.
    """
    if not isinstance(url, str):
        raise ValueError("Missing runtime endpoint")
    project_id = UUID(external_id)
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            response = await client.get(f"{url}/v2/projects/{project_id}/status")
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise OSError("Project index status unavailable") from error
    if not isinstance(payload, dict):
        raise OSError("Project index status unavailable")
    readiness = payload.get("readiness")
    observed = payload.get("observed_files")
    if not isinstance(readiness, dict) or not isinstance(observed, list):
        raise OSError("Project index status unavailable")
    stages: dict[str, dict[str, object]] = {}
    raw_stages = readiness.get("stages")
    if isinstance(raw_stages, list):
        for stage in raw_stages:
            if isinstance(stage, dict) and isinstance(stage.get("name"), str):
                stages[stage["name"]] = {
                    "phase": stage.get("phase"),
                    "pending": stage.get("pending"),
                    "total": stage.get("total"),
                }
    files: dict[str, dict[str, object]] = {}
    for item in observed:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise OSError("Project index status unavailable")
        files[item["path"]] = {
            "checksum": item.get("checksum"),
            "size": item.get("size"),
        }
    return {
        "total_files": payload.get("total_files"),
        "files_on_disk": readiness.get("files_on_disk"),
        "phase": readiness.get("phase"),
        "last_indexed_at": readiness.get("last_indexed_at"),
        "stages": stages,
        "observed_files": files,
    }
