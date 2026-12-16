"""Run a one-shot operation inside the separately installed Basic Memory runtime."""

import asyncio
import json
import sys


def main() -> None:
    request = json.load(sys.stdin)
    if request["provider"] == "fastembed":
        from basic_memory.repository.fastembed_provider import (
            FastEmbedEmbeddingProvider,
        )

        provider = FastEmbedEmbeddingProvider(
            model_name=request["model"], dimensions=request["dimensions"] or 384
        )
    elif request["provider"] == "openai":
        from basic_memory.repository.openai_provider import OpenAIEmbeddingProvider

        provider = OpenAIEmbeddingProvider(
            model_name=request["model"],
            api_key=request["api_key"],
            base_url=request["api_base"],
            dimensions=request["dimensions"] or 1536,
        )
    else:
        from basic_memory.repository.openai_provider import OpenAIEmbeddingProvider

        provider = OpenAIEmbeddingProvider(
            model_name=request["model"],
            api_key=request["api_key"],
            base_url=request["api_base"],
        )
    asyncio.run(provider.embed_query("platform connection test"))
    print(json.dumps({"status": "connected"}))


if __name__ == "__main__":
    main()
