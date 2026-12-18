"""One-shot operations inside the workspace's isolated Basic Memory interpreter."""

import asyncio
import json
import math
import sys


def main() -> None:
    from basic_memory.config import ConfigManager

    request = json.load(sys.stdin.buffer)
    config = ConfigManager().config
    if request["action"] == "index":
        from basic_memory.cli.commands.db import _reindex

        if not request["project"]:
            raise ValueError("Missing project")
        asyncio.run(
            _reindex(
                config,
                search=True,
                embeddings=True,
                full=request["full"],
                project=request["project"],
            )
        )
        return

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
    main()
