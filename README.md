# Basic Memory Platform

Standalone self-hosted web control plane for installing and managing the upstream
Basic Memory package. This project does not vendor or import Basic Memory source.

## Start

```powershell
$env:BMP_SECRET_KEY = python -c "import secrets; print(secrets.token_urlsafe(48))"
python -m venv .venv
.venv\Scripts\pip install -e .
.venv\Scripts\basic-memory-platform
```

Open `http://127.0.0.1:8787`. API documentation is at `/docs`. The platform stores
its database and user data under `BMP_DATA_DIR` (default `./platform-data`). Set
`BMP_DATABASE_URL` once for the deployment to select its shared metadata database;
individual users cannot choose a database. Basic Memory is installed into the
platform-managed `basic-memory-runtime` virtual environment only after an
authenticated install request. Upgrades use the same environment.

Set a long random `BMP_SECRET_KEY` and keep `BMP_DATA_DIR` on persistent storage.
Back up that directory and any external database configured by `BMP_DATABASE_URL`.

The `workspace` relation is the ownership boundary. It is currently one workspace
per user and can later become a workspace membership model without adding tenancy
columns to Basic Memory's own tables.
