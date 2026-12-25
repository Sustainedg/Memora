"""Transitional compatibility shell for Basic Memory registration calls."""

from memora.infrastructure.engines.basic_memory.registry_client import (
    project_index_status_at_url,
    sync_registry_at_url,
    update_project_path_at_url,
)

update_project_path = update_project_path_at_url
sync_registry = sync_registry_at_url


async def project_index_status(url: object, external_id: str) -> dict[str, object]:
    return await project_index_status_at_url(url, external_id)


__all__ = ["project_index_status", "sync_registry", "update_project_path"]
