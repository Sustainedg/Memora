"""Restricted HTTP proxy adapter for human users on isolated engines."""

from __future__ import annotations

from pathlib import Path

import httpx

from memora.domain.engine import (
    EngineDeploymentMode,
    EngineScope,
    EngineUnavailableError,
    EngineUnsupportedCapabilityError,
    ProxyResponse,
)
from memora.infrastructure.engines.basic_memory import dialect
from memora.infrastructure.engines.basic_memory.storage import storage_for_scope

_FILTERED_REQUEST_HEADERS = {"host", "authorization", "content-length"}
_FORWARDED_RESPONSE_HEADERS = {"accept-query"}


class BasicMemoryProxyClient:
    """Forward one verified project-scoped request to the upstream API."""

    def __init__(
        self,
        runtime,
        registry=None,
        *,
        data_root: Path | None = None,
    ) -> None:
        self._runtime = runtime
        self._registry = registry
        self._data_root = Path(data_root) if data_root is not None else None

    def _storage(self, scope: EngineScope):
        return storage_for_scope(scope, self._data_root)

    async def forward_project_request(
        self,
        scope: EngineScope,
        external_id: str,
        *,
        method: str,
        path: str,
        query_params: list[tuple[str, str]],
        headers: dict[str, str],
        body: bytes,
    ) -> ProxyResponse:
        if scope.mode == EngineDeploymentMode.SHARED:
            raise EngineUnsupportedCapabilityError(
                "HTTP proxy is unavailable in shared mode"
            )
        self._storage(scope)
        status = await self._runtime.ensure_ready(scope)
        url = self._runtime.running_url(scope)
        if not status.running:
            raise EngineUnavailableError(status.reason or "Basic Memory is unavailable")
        if not isinstance(url, str):
            raise EngineUnavailableError("Basic Memory API has no active endpoint")
        endpoint = dialect.proxy_project_url(url, external_id, path)
        outgoing = {
            key: value
            for key, value in headers.items()
            if key.lower() not in _FILTERED_REQUEST_HEADERS
        }
        try:
            async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
                upstream = await client.request(
                    method,
                    endpoint,
                    params=query_params,
                    content=body,
                    headers=outgoing,
                )
        except (httpx.HTTPError, OSError) as error:
            raise EngineUnavailableError(
                "Could not reach the workspace Basic Memory API",
                code="proxy_unreachable",
            ) from error
        return ProxyResponse(
            status_code=upstream.status_code,
            content=upstream.content,
            media_type=upstream.headers.get("content-type"),
            headers={
                key: value
                for key, value in upstream.headers.items()
                if key.lower() in _FORWARDED_RESPONSE_HEADERS
            },
        )
