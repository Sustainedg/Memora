"""Platform server command."""

import os

import uvicorn


def main() -> None:
    """Start the standalone management web server."""
    uvicorn.run(
        "basic_memory_platform.app:app",
        host=os.getenv("BMP_HOST", "127.0.0.1"),
        port=int(os.getenv("BMP_PORT", "8787")),
    )
