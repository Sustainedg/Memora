"""Basic Memory project registration protocol."""

import httpx


async def sync_registry(url: object) -> None:
    if not isinstance(url, str):
        raise ValueError("Missing runtime endpoint")
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            response = await client.post(f"{url}/v2/projects/config/sync")
            response.raise_for_status()
    except httpx.HTTPError as error:
        raise OSError("Project registration unavailable") from error
