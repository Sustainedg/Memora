"""Basic Memory protocol and database-schema dialect compatibility helpers.

Every upstream URL, HTTP method, payload shape, CLI argument and database
column-type assumption that may change between Basic Memory releases is kept
here instead of being scattered across application and API modules.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

SEARCH_HTTP_METHOD = "QUERY"
HEALTH_OPENAPI_TITLE = "Basic Memory API"
REINDEX_DIMENSION_MISMATCH_EXIT = 42
EMBEDDING_FIELDS = ("provider", "model", "dimensions", "api_key", "api_base")
INTEGER_POSTGRES_TYPES = frozenset({"integer", "bigint", "smallint"})


def _base(base: str) -> str:
    if not isinstance(base, str) or not base:
        raise ValueError("Missing runtime endpoint")
    return base.rstrip("/")


def _project_uuid(external_id: str) -> str:
    return str(UUID(str(external_id)))


def search_project_url(base: str, external_id: str) -> str:
    return f"{_base(base)}/v2/projects/{_project_uuid(external_id)}/search/"


def search_scoped_url(base: str) -> str:
    return f"{_base(base)}/v2/search/"


def patch_project_url(base: str, external_id: str) -> str:
    return f"{_base(base)}/v2/projects/{_project_uuid(external_id)}"


def sync_registry_url(base: str) -> str:
    return f"{_base(base)}/v2/projects/config/sync"


def project_status_url(base: str, external_id: str) -> str:
    return f"{_base(base)}/v2/projects/{_project_uuid(external_id)}/status"


def proxy_project_url(base: str, external_id: str, subpath: str) -> str:
    return f"{_base(base)}/v2/projects/{_project_uuid(external_id)}/{subpath}"


def health_openapi_url(base: str) -> str:
    return f"{_base(base)}/openapi.json"


def search_payload(
    query: str, mode: str, project_ids: list[int] | None = None
) -> dict[str, object]:
    payload: dict[str, object] = {
        "text": query,
        "retrieval_mode": "fts" if mode == "indexed" else mode,
    }
    if project_ids is not None:
        payload["project_ids"] = list(project_ids)
    return payload


def parse_search_results(payload: object) -> list[dict[str, Any]]:
    """Validate the upstream search envelope and its row shape."""
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("Invalid search response")
    rows: list[dict[str, Any]] = []
    for row in payload["results"]:
        if not isinstance(row, dict) or not isinstance(row.get("file_path"), str):
            raise ValueError("Invalid search response")
        rows.append(row)
    return rows


def is_healthy_openapi_payload(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    info = payload.get("info")
    return isinstance(info, dict) and info.get("title") == HEALTH_OPENAPI_TITLE


def sqlite_project_join(project_id_column_type: str) -> str:
    """Join search_vector_chunks to project for either upstream column type."""
    if "INT" in project_id_column_type.upper():
        return "p.id=s.project_id"
    return "p.external_id=s.project_id"


def postgres_project_column_is_integer(column_type: str) -> bool:
    return column_type in INTEGER_POSTGRES_TYPES


def postgres_project_filter_value(
    column_type: str, internal_id: object, external_id: str
) -> object:
    return (
        internal_id if postgres_project_column_is_integer(column_type) else external_id
    )


def normalize_index_status(payload: object) -> dict[str, object]:
    """Normalize one upstream project status response into plain values."""
    if not isinstance(payload, dict):
        raise ValueError("Project index status unavailable")
    readiness = payload.get("readiness")
    observed = payload.get("observed_files")
    if not isinstance(readiness, dict) or not isinstance(observed, list):
        raise ValueError("Project index status unavailable")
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
            raise ValueError("Project index status unavailable")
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


def reindex_command(project: str, *, full: bool) -> list[str]:
    command = ["bm", "reindex", "--project", project, "--search", "--embeddings"]
    if full:
        command.append("--full")
    return command


def expected_embedding_dimensions(provider: str, dimensions: int | None) -> int:
    if dimensions:
        return dimensions
    return 384 if provider == "fastembed" else 1536
