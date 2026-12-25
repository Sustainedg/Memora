"""Run inside the isolated interpreter. Report only the socket we actually own."""

import socket
import sys

import uvicorn


def main() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        print(listener.getsockname()[1], flush=True)
        sys.stdout = sys.stderr
        uvicorn.Server(
            uvicorn.Config("basic_memory.api.app:app", host="127.0.0.1")
        ).run(sockets=[listener])


if __name__ == "__main__":
    main()
