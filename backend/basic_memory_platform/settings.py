"""Process configuration shared by the app and control-plane services."""

import os
from pathlib import Path

DATA_ROOT = Path(os.getenv("BMP_DATA_DIR", "./platform-data")).resolve()
DATABASE_URL = os.getenv(
    "BMP_DATABASE_URL", f"sqlite+aiosqlite:///{(DATA_ROOT / 'platform.db').as_posix()}"
)
SECRET = os.getenv("BMP_SECRET_KEY")
if not SECRET:
    raise RuntimeError(
        "Set BMP_SECRET_KEY to a random secret before starting the platform"
    )
