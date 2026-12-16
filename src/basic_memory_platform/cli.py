"""Platform server command."""

import uvicorn


def main() -> None:
    """Start the standalone management web server."""
    uvicorn.run("basic_memory_platform.app:app", host="127.0.0.1", port=8787)
