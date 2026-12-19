"""Platform environment variables with a legacy ``BMP_`` fallback.

Memora replaced the ``BMP_`` prefix of every platform environment variable
with ``MEMORA_``. Installations that predate the rename keep their ``.env``
files and their compose files, so the platform still reads the old names.
It also writes the old names when it hands control to another process, so a
release published before the rename keeps working during a rollback.
"""

import os

#: The prefix of every platform environment variable.
PREFIX = "MEMORA_"

#: The prefix used before the rename. It is read, never advertised.
LEGACY_PREFIX = "BMP_"


def get(name: str, default: str | None = None) -> str | None:
    """Return a platform variable, honouring the legacy prefix."""
    value = os.environ.get(f"{PREFIX}{name}")
    if value is None:
        value = os.environ.get(f"{LEGACY_PREFIX}{name}")
    return default if value is None else value


def export(environment: dict[str, str], name: str, value: str) -> None:
    """Set a platform variable under both prefixes in a child environment."""
    environment[f"{PREFIX}{name}"] = value
    environment[f"{LEGACY_PREFIX}{name}"] = value
