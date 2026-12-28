"""Run inside the isolated interpreter. Report only the socket we actually own."""

import os
import socket
import sys
from pathlib import Path

import uvicorn


def protect_project_roots(users: Path) -> None:
    """BM validates config again while serving requests, even after startup.

    Only Memora creates users/<owner>/project/<name>. Keep mkdir(exist_ok=True)
    working for existing roots and allow subfolders inside a project. This is
    a guard against Python's automatic mkdir, not an authorization boundary.
    """

    def guard(event: str, args: tuple[object, ...]) -> None:
        if event != "os.mkdir" or not isinstance(args[0], (str, bytes)):
            return
        path = Path(os.path.abspath(os.fsdecode(args[0])))
        if path.parent.name == "project" and path.parent.parent.parent == users:
            if path.is_dir():
                raise FileExistsError("Managed project root already exists")
            raise PermissionError("Only Memora can create project roots")

    sys.addaudithook(guard)


def main() -> None:
    if len(sys.argv) == 2:
        protect_project_roots(Path(sys.argv[1]))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        print(listener.getsockname()[1], flush=True)
        sys.stdout = sys.stderr
        uvicorn.Server(
            uvicorn.Config("basic_memory.api.app:app", host="127.0.0.1")
        ).run(sockets=[listener])


if __name__ == "__main__":
    main()
