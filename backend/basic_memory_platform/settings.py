"""Process configuration shared by the app and control-plane services."""

import os
from pathlib import Path

from basic_memory_platform.infrastructure.deployment import load_config

DATA_ROOT = Path(os.getenv("BMP_DATA_DIR", "./platform-data")).resolve()
CONFIG = load_config(DATA_ROOT)
if CONFIG is None:
    raise RuntimeError("Run basic-memory-platform to initialize this installation")
SECRET = CONFIG.secret
DATABASE_URL = CONFIG.database_url
