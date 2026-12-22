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
