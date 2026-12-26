# Cloud Deployment Preparation

This document records local preparation only. No hosting provider, database, storage bucket, or deployment has been created or changed.

## Prepared architecture

- **Frontend:** the existing React/Vite app remains under `frontend/`. Configure the existing Vercel project to use `frontend` as its root directory, `npm run build` as its build command, and `dist` as its output directory. Set the public build-time variable `VITE_API_BASE_URL` to the Render API URL ending in `/api`. No Vercel configuration file was added, so this preparation does not change the existing Vercel project.
- **Backend:** `render.yaml` describes a free Render web service. It installs `backend/requirements.txt`, applies additive Alembic migrations, starts Uvicorn on Render's `$PORT`, and uses `/api/health` as its health check.
- **Database:** local development continues to default to the existing SQLite path. PostgreSQL URLs are normalized to the `psycopg` SQLAlchemy driver. Alembic is the authoritative schema migration mechanism for hosted and non-SQLite databases. The initial Alembic migration (`77a55fabdb7a`) creates the current 7-table schema on a confirmed empty database; its downgrade deliberately refuses to drop tables.
- **Migration guard & transaction safety:** in online mode, `alembic/env.py` runs `ensure_initial_schema_is_empty()` inside Alembic's own transaction (preventing SQLAlchemy 2.x autobegin from leaving `alembic_version` uncommitted) and skips the empty-schema check for read-only inspection commands (`current`, `heads`, `branches`, `history`, `show`). The baseline revision also keeps the guard in online mode while allowing offline DDL generation via `alembic upgrade head --sql`.
- **Authentication:** application APIs require a Supabase Auth access token. This configuration is for a single-user demonstration: the backend only accepts the configured `SUPABASE_AUTHORIZED_USER_ID`; it does not implement per-user data ownership.
- **Public surface:** only `/api/health` is intentionally public. OpenAPI/docs and the root service route are disabled or protected; monitoring WebSockets validate the same allowlisted Supabase user.
- **Files and models:** `STORAGE_BACKEND=local` keeps local filesystem behavior. `STORAGE_BACKEND=supabase` stores uploaded CSVs, generated samples, trained joblib pipelines, and analysis CSV exports in a private Supabase Storage bucket. The bucket is accessed only by the backend with the service-role key. Existing local files are not copied.
- **AI:** Gemini remains an optional backend integration. If `GEMINI_API_KEY` is absent, the local evidence-grounded fallback remains active.
- **Monitoring:** simulated monitoring remains available. Render sets `ALLOW_LIVE_CAPTURE=false`; cloud capture cannot see a user's Windows network. The current local Scapy path is also fail-closed because it receives complete packets before parsing; live capture must remain disabled until a verified header-only provider is implemented. A separate local capture agent will need explicit authorization and a secure connection to the backend.

## Backend environment variables

Set these only in the backend host's server-side environment:

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Supabase PostgreSQL connection URL. Keep credentials here, never in the frontend. |
| `CORS_ORIGINS` | JSON array of exact allowed browser origins, e.g. `["https://your-app.vercel.app"]`. Do not use `*`. |
| `FRONTEND_ORIGIN` | Optional single frontend origin appended to `CORS_ORIGINS`. |
| `STORAGE_BACKEND` | `supabase` for hosted persistent files; `local` for development. |
| `SUPABASE_URL` | Supabase project URL. |
| `SUPABASE_SERVICE_ROLE_KEY` | Private backend-only service-role secret. |
| `SUPABASE_AUTHORIZED_USER_ID` | UUID of the one Supabase Auth user allowed to use the demo. |
| `SUPABASE_JWT_SECRET` | Optional legacy HS256 signing secret; leave unset when using Supabase asymmetric signing keys and JWKS. |
| `SUPABASE_JWT_AUDIENCE` | Access-token audience; defaults to `authenticated`. |
| `SUPABASE_STORAGE_BUCKET` | Private bucket name; defaults to `netsentinel-storage`. |
| `GEMINI_API_KEY` | Optional private Gemini key; blank preserves local fallback. |
| `ALLOW_LIVE_CAPTURE` | Set to `false` on hosted services. |
| `PORT` | Supplied by Render and consumed by the Uvicorn start command. |

`frontend/.env.example` documents the Vite variables. Set `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` to the Supabase project URL and public anon/publishable key for browser sign-in. These are public client settings; never use the service-role key or JWT signing secret in a `VITE_*` variable. `VITE_API_BASE_URL` is public and must contain only the backend API URL, never a secret. The frontend derives the WebSocket URL from this same setting.

## Database and migration safety

Alembic is the authoritative schema migration mechanism for hosted and non-SQLite databases. The backend startup lifespan (`initialize_database_on_startup()` in `backend/app/db/init_db.py`) enforces the following rules:

- **Hosted / production or non-SQLite databases (PostgreSQL):**
  - `Base.metadata.create_all()` is **never** called automatically (and calling `init_db()` directly raises `RuntimeError`).
  - Startup performs a read-only check verifying that `alembic_version` exists, contains exactly the single expected head revision (`77a55fabdb7a` currently), and that all expected application tables and columns exist.
  - If the database is empty, missing `alembic_version`, has an empty or mismatched `alembic_version`, or is missing required tables/columns, startup fails immediately with an explicit `RuntimeError`. It never stamps, resets, drops, or overwrites an existing database.
- **Local development SQLite (`APP_ENV=development` and SQLite URL):**
  - Only when a SQLite database is completely empty (no tables and no views) does startup initialize tables via `create_all()`.
  - For any existing populated SQLite database, `create_all()` is **not** called. Startup runs a read-only schema compatibility check: missing tables/columns, an empty `alembic_version`, or a mismatched `alembic_version` revision fail clearly. An existing unversioned local SQLite database whose tables and columns match the models logs a warning and starts without stamping or modifying the database.
  - Starting Uvicorn with `--lifespan off` continues to skip startup initialization and checks when running read-only against a local database.
- **`backend/alembic.ini`:** `sqlalchemy.url` is intentionally left blank; `alembic/env.py` always loads `DATABASE_URL` from `app.core.config.settings`.

### Safe hosted PostgreSQL setup sequence

1. Provision a **fresh, empty** PostgreSQL database (no application tables or views in the default schema).
2. Inspect the migration SQL offline if desired (connects to no database):
   ```bash
   cd backend
   APP_ENV=production DATABASE_URL="postgresql://user:pass@host:5432/db" alembic upgrade head --sql
   ```
3. Run migrations explicitly (or let `render.yaml`'s `startCommand` execute this step on the free plan):
   ```bash
   cd backend
   alembic upgrade head
   ```
   - On Render's free plan, `render.yaml` runs `cd backend && alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port $PORT`; if `alembic upgrade head` fails, `uvicorn` does not start.
   - If upgrading to a paid plan or multiple instances, move `alembic upgrade head` into Render's `preDeployCommand` so concurrent instances do not race on migrations.
4. Start the FastAPI backend (`uvicorn app.main:app --host 0.0.0.0 --port $PORT`). Its lifespan verifies the database is at the Alembic head revision and matches the models before accepting requests.
5. On subsequent releases with new additive revisions, `alembic upgrade head` applies only pending revisions and keeps existing data intact. Never run `alembic downgrade` against production data (downgrades intentionally raise `NotImplementedError`).

Do not point the baseline migration at a database that already contains application tables unless its schema has been independently verified and migration history has been safely reconciled. Never silently stamp an unverified database. The current preparation does not migrate or copy the local SQLite database; moving existing records and files is a separate, reviewed data-migration task.

## Automated CI verification (Python 3.12.8 on Ubuntu)

A GitHub Actions workflow is defined at `.github/workflows/backend-ci.yml` to verify compatibility with the Render runtime (`PYTHON_VERSION: 3.12.8` in `render.yaml`) on `ubuntu-latest`:

- **Triggers:** pushes to `main`, pull requests targeting `main`, and manual `workflow_dispatch`.
- **Permissions:** read-only (`contents: read`).
- **Steps (both jobs install identically):**
  1. Checks out the repository and installs Python `3.12.8` (asserting the exact patch version), caching pip downloads on both `backend/requirements.txt` and `backend/constraints.txt`.
  2. Installs dependencies reproducibly with `pip install -r backend/requirements.txt -c backend/constraints.txt` and runs `pip check`.
  3. **`backend-test` job:** verifies `app.main`, `psycopg`/`psycopg_binary` (`pq` backend), SQLAlchemy, Alembic, FastAPI, Pydantic, NumPy, pandas, scikit-learn, joblib, PyJWT, and `google-genai` imports; generates offline PostgreSQL DDL via `alembic -c alembic.ini upgrade head --sql` and asserts expected DDL + `INSERT INTO alembic_version`; runs `python -m pytest backend/tests -v`.
  4. **`postgres-staging-check` job:** uses an ephemeral `postgres:16-alpine` service container (no secrets or external services) to run `backend/tests/test_postgres_integration.py` (verifying empty-DB rejection, Alembic upgrade commit, zero model drift, idempotency, read-only production startup, and rolled-back ORM writes) followed by a FastAPI lifespan + `/api/health` + auth-guard smoke test.
  5. **On failure (`if: failure()`):** prints `python --version`, platform string, and `python -m pip freeze` in both jobs for fast diagnostics.
- **Reproducible dependency locking (`backend/constraints.txt`):**
  - Uses standard `pip` constraints so `backend/requirements.txt` stays unchanged and no new package manager is required.
  - Captures exact verified versions from the working local `backend/.venv` (18 direct + 43 cross-platform transitive + 2 Windows-only transitive packages marked `sys_platform == "win32"`). `pip` itself is omitted.
  - `uvloop` (Linux/macOS only, via `uvicorn[standard]`) is absent on Windows and therefore remains unconstrained until verified and optionally pinned from Python `3.12.8` Linux CI.
  - **Local reproducible install:** `pip install -r backend/requirements.txt -c backend/constraints.txt`.
  - Once hosted Python `3.12.8` CI passes with `backend/constraints.txt`, update `render.yaml`'s `buildCommand` to include `-c backend/constraints.txt` so Render installs the exact same dependency set.
- **Isolation & secrets:** no GitHub secrets, production Supabase credentials, Gemini API keys, or real PostgreSQL URLs are required. Job-level environment variables point exclusively to disposable paths under `${{ runner.temp }}` and test-only placeholder values, preserving the safety checks in `backend/tests/conftest.py`.
- **Status note:** hosted CI runs only after changes are pushed to GitHub or a pull request is opened against `main`. The workflow also includes a `frontend-check` job (Node `22`, `npm ci`, `npm run lint`, `npm test`, `npm run build`) with placeholder `VITE_*` variables and no real secrets.

### Running disposable PostgreSQL staging verification manually

When no local PostgreSQL server or Docker is installed, create a **completely separate empty staging database** (for example, a fresh free Supabase project dedicated to staging — never your production or populated database):

1. Confirm the staging database's `public` schema has **no tables and no views**. (If extensions are installed, ensure they are not placed in `public`.)
2. If using Supabase Supavisor **transaction pooler** (port `6543`) instead of the direct/session pooler connection (port `5432`), verify `psycopg3` prepared-statement compatibility before deploying; prefer the session pooler or direct connection URL for Alembic migrations.
3. Export credentials only in your local terminal session (never paste them into chat, commit them, or overwrite your existing `.env`):
   ```powershell
   $env:NETSENTINEL_TEST_POSTGRES_URL = "postgresql+psycopg://<user>:<password>@<host>:<port>/<empty_staging_db>"
   $env:NETSENTINEL_TEST_POSTGRES_DISPOSABLE = "1"
   backend\.venv\Scripts\python.exe -m pytest backend\tests\test_postgres_integration.py -v
   Remove-Item Env:NETSENTINEL_TEST_POSTGRES_URL, Env:NETSENTINEL_TEST_POSTGRES_DISPOSABLE
   ```
   The test verifies the database is empty before running `alembic upgrade head`, checks `alembic_version`, checks model parity, runs `upgrade head` a second time for idempotency, tests production startup read-only, rolls back its ORM smoke-test rows, and never drops tables or databases.

## Before any deployment

1. Review this preparation and approve deployment separately.
2. Ensure the repository contents have been reviewed and audited (no `.env`, databases, backups, or private datasets).
3. In Supabase, create a free project and a **private** Storage bucket matching `SUPABASE_STORAGE_BUCKET`; obtain the PostgreSQL URL and service-role key without sharing them in chat.
4. In Supabase Auth, enable the email provider, manually create the single permitted user, disable public sign-ups, and configure the allowed redirect/site URLs for the Vercel app. Record that user's UUID for `SUPABASE_AUTHORIZED_USER_ID`. Prefer asymmetric JWT signing keys so the backend verifies access tokens via the project's JWKS endpoint; only configure `SUPABASE_JWT_SECRET` for legacy HS256 signing.
5. In Render, configure the environment variables above. Set `CORS_ORIGINS` to the exact Vercel production origin and `APP_ENV=production`. Confirm that the free plan's sleep, cold-start, connection, storage, and bandwidth limits are acceptable.
6. In Vercel, review (do not overwrite) the existing project's root/build/output settings and set the public `VITE_API_BASE_URL`, `VITE_SUPABASE_URL`, and `VITE_SUPABASE_ANON_KEY` after backend creation is approved.
7. Deploy first to a non-production preview and verify authentication, database migrations, health, CORS, private file upload/download, model training/loading, reports, Gemini fallback/key behavior, simulated monitoring, and WebSockets.
8. Migrate local data only through a separately approved, tested procedure. Do not upload existing personal datasets or the local database by default.

## Blockers and limitations

- This configuration restricts access to one configured Supabase Auth user and does not implement per-user ownership isolation. Keep Supabase public sign-ups disabled and protect that account with a strong password and MFA where available. CORS is not authentication.
- Upload, analysis, and model training share a per-process single-slot concurrency limit; upload size, CSV row/column counts, analysis rows, and training parameters are bounded. This is not a request-rate limiter and does not coordinate across multiple instances, so configure edge-level rate/resource limits before broader public use.
- The Gemini assistant sends selected alert/dataset context to Google's API when a key is configured. Review data-handling requirements and user consent before enabling it for sensitive traffic.
- Render free services may sleep and have cold starts. In-memory monitoring state and worker threads are process-local and are lost on restarts or scaling; free hosting does not promise durable or continuous WebSocket/background monitoring.
- No trained artifact is required for application startup: unsupervised Isolation Forest analysis is fitted for each analysis job. Supervised Random Forest pipelines and preprocessing artifacts are serialized together as `.joblib` objects; hosted training stores them in private Supabase Storage, and model records point to those objects. The local `.joblib` artifacts are ignored by Git and are not included in the deployment. If a database references an unavailable artifact, the API reports an explicit error instead of silently substituting another model. To reuse an existing trained model, migrate only its selected artifact and matching metadata through a separately approved process; do not upload its training dataset by default.
- Live Scapy capture is disabled in the Render blueprint. Use simulation in the cloud; actual host packet capture needs a separately installed local agent and a deliberately designed secure connection to the backend.
- Supabase free-tier limits, retention, sleep, and quotas can change. Check current provider terms and usage limits before approval.
