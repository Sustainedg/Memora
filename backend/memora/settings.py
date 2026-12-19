"""Process configuration shared by the app and control-plane services."""

from memora.infrastructure.deployment import data_root, load_config

DATA_ROOT = data_root()
CONFIG = load_config(DATA_ROOT)
if CONFIG is None:
    raise RuntimeError("Run memora to initialize this installation")
SECRET = CONFIG.secret
DATABASE_URL = CONFIG.database_url
