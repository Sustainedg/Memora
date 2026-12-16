# Basic Memory Platform

Standalone self-hosted web control plane for installing and managing the upstream
Basic Memory package. This project does not vendor or import Basic Memory source.

## Start

```powershell
$env:BMP_SECRET_KEY = (python -c "import secrets; print(secrets.token_urlsafe(48))")
python -m venv .venv
.venv\Scripts\pip install -e .
.venv\Scripts\basic-memory-platform
```

Open `http://localhost:8787`. API documentation is at `/docs`. For remote access, put
the service behind HTTPS and configure the reverse proxy before allowing registration.
The platform stores
its database and user data under `BMP_DATA_DIR` (default `./platform-data`).
`BMP_DATABASE_URL` is the deployment-wide database setting for both platform metadata
and the Basic Memory backend: leave it at the SQLite default for private per-account
SQLite files, or set it to a PostgreSQL URL to provision an isolated PostgreSQL database
per account on the same server. The PostgreSQL role needs `CREATEDB`. Users cannot
choose a backend or connection string. Basic Memory is installed into the
platform-managed `basic-memory-runtime` virtual environment only after an
authenticated install request. Upgrades use the same environment.

The first account created on a fresh platform receives the administrator role and
can install or upgrade the shared Basic Memory runtime. Later registrations receive
workspace-only access. Run one platform process/replica so first-account assignment
and package upgrades remain serialized.

The administrator overview aggregates registered users, workspace count, notes,
storage, vector readiness, and Basic Memory version. It reports aggregate counts only;
workspace note contents stay visible to their owners.

Set a long random `BMP_SECRET_KEY` and keep `BMP_DATA_DIR` on persistent storage.
Back up that directory and the PostgreSQL databases configured through `BMP_DATABASE_URL`.

Each workspace has a private configuration and Markdown directory and, when using
PostgreSQL, a platform-provisioned database. The platform starts one loopback-only
Basic Memory API process per active workspace and proxies its API through the
authenticated `/api/memory/` route. The `workspace` relation is the ownership
boundary and can later become a workspace membership model without adding tenancy
columns to Basic Memory's own tables.

The dashboard includes an embedding setup panel (FastEmbed or OpenAI-compatible API),
a live provider connection test, note/storage/vector summaries, and up to five Markdown
previews. API keys are returned only as a configured/not-configured state; leaving the
key input empty preserves a saved key. The `clear_api_key` setup field removes it.

## Web interface development

The independently built TypeScript/Vite frontend lives in `frontend/` and is served
by the FastAPI application from the packaged static assets. For local development:

```powershell
cd frontend
corepack enable
pnpm install --frozen-lockfile
pnpm dev
```

The Vite development server uses the same origin for API requests by default; run the
platform on port 8787 and configure a proxy in `vite.config.ts` when developing the UI.
Build assets with `pnpm build` from `frontend/`. Docker builds the frontend and Python
application in separate stages.
