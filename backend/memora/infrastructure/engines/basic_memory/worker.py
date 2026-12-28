"""One-shot operations inside the workspace's isolated Basic Memory interpreter."""

import asyncio
import json
import math
import sys
from pathlib import Path


def main() -> None:
    request = json.load(sys.stdin.buffer)
    if request["action"] == "index":
        from importlib.metadata import distribution

        project = request["project"]
        if (
            not isinstance(project, str)
            or not project.strip()
            or project.startswith("-")
        ):
            raise ValueError("Missing project")
        (entry,) = distribution("basic-memory").entry_points.select(
            group="console_scripts", name="bm"
        )
        sys.argv = ["bm", "reindex", "--project", project, "--search", "--embeddings"]
        if request["full"]:
            sys.argv.append("--full")
        raise SystemExit(entry.load()())

    from basic_memory.config import ConfigManager

    config = ConfigManager().config
    from basic_memory.repository.embedding_provider_factory import (
        create_embedding_provider,
    )

    fields = ("provider", "model", "dimensions", "api_key", "api_base")
    candidate = config.model_copy(
        update={"semantic_embedding_" + key: request.get(key) for key in fields}
    )
    provider = create_embedding_provider(candidate)
    try:
        vector = asyncio.run(provider.embed_query("platform connection test"))
    except (ValueError, RuntimeError) as error:
        if "dimension" in str(error).lower():
            raise SystemExit(42) from error
        raise
    expected = request.get("dimensions") or (
        384 if request["provider"] == "fastembed" else 1536
    )
    if len(vector) != expected:
        raise SystemExit(42)
    if not any(vector) or not all(map(math.isfinite, vector)):
        raise ValueError("Invalid embedding")
    print(json.dumps({"status": "connected"}))


if __name__ == "__main__":
    # Both scripts run in the isolated interpreter, outside the Memora package.
    from runtime_server import protect_project_roots

    protect_project_roots(Path(sys.argv[1]))
    main()
