# NetSentinel AI — Intelligent Network Anomaly Detection and Cybersecurity Investigation Platform

[![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688.svg)](https://fastapi.tiangolo.com)
[![React](https://img.shields.io/badge/Frontend-React%20%2B%20Vite%20%2B%20TypeScript-61DAFB.svg)](https://vitejs.dev)
[![scikit-learn](https://img.shields.io/badge/ML-scikit--learn-F7931E.svg)](https://scikit-learn.org)
[![TailwindCSS](https://img.shields.io/badge/Styling-Tailwind%20CSS-38B2AC.svg)](https://tailwindcss.com)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](https://www.python.org)

**NetSentinel AI** is a full-stack cybersecurity analytics and investigation platform for analyzing network flow telemetry, detecting anomalous behavior with unsupervised and supervised machine learning, explaining model predictions via statistical feature attributions, and triaging correlated security incidents.

> **License status:** Pending final license and copyright holder confirmation.

---

## Table of Contents

1. [Implemented Features vs Roadmap](#implemented-features-vs-roadmap)
2. [Project Structure](#project-structure)
3. [Prerequisites](#prerequisites)
4. [Quickstart & Configuration](#quickstart--configuration)
5. [Running the Application](#running-the-application)
6. [Database & Migration Strategy](#database--migration-strategy)
7. [Dataset Ingestion & ML Workflow](#dataset-ingestion--ml-workflow)
8. [Testing & Continuous Integration](#testing--continuous-integration)
9. [Cloud Deployment Preparation](#cloud-deployment-preparation)
10. [Troubleshooting](#troubleshooting)
11. [Academic Research Limitations](#academic-research-limitations)

---

## Implemented Features vs Roadmap

### Implemented

- **Authentication & Access Control:** Supabase Auth gate (`AuthGate`) on the frontend and backend JWT verification (JWKS asymmetric `ES256`/`RS256` default, optional legacy `HS256` via `SUPABASE_JWT_SECRET`). Single-user allowlist enforced via `SUPABASE_AUTHORIZED_USER_ID`. Only `/api/health` is public; OpenAPI/Swagger routes are intentionally disabled.
- **Dataset Ingestion:** CSV upload (up to 100 MB, 500,000 rows max), automatic role detection (labels, IPs, ports, timestamps), target-leakage removal, `inf`/`NaN` median imputation, 50-row preview, and on-demand synthetic CIC-IDS2017-style sample generation.
- **Multi-Paradigm ML Pipeline:**
  - **Unsupervised:** `IsolationForest` anomaly detection with normalized `[0.0, 1.0]` scores and risk bands.
  - **Supervised:** `RandomForestClassifier` multi-class classification with stratified train/test splitting, evaluation metrics (accuracy, macro precision/recall/F1, ROC-AUC, confusion matrix), and `.joblib` artifact persistence.
  - **Hybrid:** Explicitly combines unsupervised outlier scores with supervised non-benign probabilities (maximum used as a prioritization score, not a calibrated probability).
- **Explainable AI (XAI):** Global Gini feature importances and per-event standardized $z$-score feature attribution with plain-English domain reasoning.
- **Incident Correlation & Workspace:** Deterministic rule-based clustering (port probing, volumetric floods, targeted entities) with investigation notes and timeline.
- **Interactive Network Topology:** React Flow graph visualizing source/destination IP communications and flagged anomaly edges.
- **Evidence-Grounded AI Assistant:** Synthesizes facts, model predictions, hypotheses, and non-destructive triage steps; uses Google Gemini when `GEMINI_API_KEY` is configured and falls back cleanly to a local rule-based engine when omitted.
- **Reports & Exports:** Downloadable CSV analytical results and standalone formatted HTML incident reports.
- **Storage Abstraction:** Local filesystem storage for development (`STORAGE_BACKEND=local`) and private Supabase Storage buckets for hosted deployments (`STORAGE_BACKEND=supabase`).
- **Passive Monitoring & Windows Metadata Telemetry:** Simulated monitoring stream with authenticated WebSockets, plus least-privilege Windows-only Endpoint Snapshot Collector and Windows Interface Counter Telemetry panels (see [`docs/ENDPOINT_SNAPSHOT_COLLECTOR.md`](docs/ENDPOINT_SNAPSHOT_COLLECTOR.md) and [`docs/WINDOWS_INTERFACE_COUNTER_TELEMETRY.md`](docs/WINDOWS_INTERFACE_COUNTER_TELEMETRY.md)).
- **Database Safety & CI:** Alembic migration (`77a55fabdb7a`) with PostgreSQL support, read-only production schema compatibility verification, reproducible `backend/constraints.txt`, and GitHub Actions CI (`backend-test`, `postgres-staging-check`, and `frontend-check`).

### Planned / Not Yet Implemented

- Multi-user authentication and per-user data ownership isolation.
- Cloud/hosted live packet capture (`ALLOW_LIVE_CAPTURE=false` on Render; requires a separately authorized local capture agent and verified header-only provider).
- Streaming message brokers (Apache Kafka / RabbitMQ), eBPF Linux packet taps, deep learning autoencoders (LSTM/Transformers), and STIX/TAXII export.

---

## Project Structure

```text
NetSentinel-AI/
├── .github/workflows/backend-ci.yml  # Python 3.12.8 backend, Postgres 16, and frontend CI
├── backend/
│   ├── alembic/                      # Migration environment & version scripts
│   ├── app/
│   │   ├── api/                      # FastAPI routers (health, datasets, models, analysis, ...)
│   │   ├── core/                     # Settings, Supabase auth verification, resource limits
│   │   ├── db/                       # SQLAlchemy session, startup compatibility checks
│   │   ├── ml/                       # Preprocessor, detector, trainer, XAI, correlation
│   │   ├── models/                   # SQLAlchemy ORM models (7 tables)
│   │   ├── schemas/                  # Pydantic v2 schemas
│   │   └── services/                 # Storage, AI assistant, reports, telemetry collectors
│   ├── tests/                        # Pytest suite (isolated temp SQLite + opt-in PostgreSQL)
│   ├── alembic.ini
│   ├── constraints.txt               # Reproducible exact dependency constraints
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── components/               # Reusable UI, AuthGate, Windows telemetry panels
│   │   ├── pages/                    # 11 application pages
│   │   ├── services/                 # API client
│   │   └── types/                    # TypeScript interfaces
│   ├── package.json / package-lock.json
│   ├── vite.config.ts / vitest.config.ts
│   └── .env.example
├── docs/                             # Architecture, datasets, telemetry, deployment guides
├── scripts/                          # Dataset helper & Windows launch scripts
├── .env.example                      # Backend environment variable template
├── render.yaml                       # Render backend deployment blueprint
└── README.md
```

Runtime directories (`local-working-data/`, `data/uploads/`, `data/samples/`, `artifacts/models/`, and `reports/`) are created locally on demand and ignored by Git.

---

## Prerequisites

- **Python 3.12+** (Current pinned `numpy==2.5.4` and `scipy==1.18.1` require `>=3.12`; Render targets `3.12.8`; local development tested on Python `3.14.0` on Windows.)
- **Node.js 18+** (CI uses Node `22`; local development tested on `22.19.0`.)
- **Supabase Auth project** (required for signing into protected API routes — see below).

---

## Quickstart & Configuration

### 1. Backend Environment (Python)

Create the virtual environment inside `backend/.venv` and install dependencies using `constraints.txt`:

**Windows (PowerShell):**
```powershell
python -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt -c backend\constraints.txt
```

**Linux / macOS:**
```bash
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.txt -c backend/constraints.txt
```

### 2. Frontend Dependencies (Node.js)

```bash
cd frontend
npm ci
cd ..
```

### 3. Environment Variables (Required for Authentication)

Copy both example templates:

```powershell
# Windows (PowerShell)
Copy-Item .env.example .env
Copy-Item frontend\.env.example frontend\.env
```

```bash
# Linux / macOS
cp .env.example .env
cp frontend/.env.example frontend/.env
```

Configure **required** Supabase Auth settings (every API route except `/api/health` returns `401 Unauthorized` without a valid access token for the single authorized user):

- **Root `.env` (backend):**
  - `SUPABASE_URL`: your Supabase project URL.
  - `SUPABASE_AUTHORIZED_USER_ID`: UUID of the single manually created Supabase Auth user.
  - `SUPABASE_JWT_SECRET`: leave blank for modern asymmetric signing keys (JWKS verification); set only for legacy HS256 projects.
  - `GEMINI_API_KEY` *(optional)*: enables Google Gemini in the AI Assistant; blank uses the local rule-grounded fallback.
  - `CORS_ORIGINS`: JSON array of allowed exact origins (defaults cover `localhost:5173` and `127.0.0.1:5173`).
- **`frontend/.env` (browser-public settings only):**
  - `VITE_API_BASE_URL=/api` (uses Vite's dev proxy to `http://127.0.0.1:8000`).
  - `VITE_SUPABASE_URL`: same Supabase project URL.
  - `VITE_SUPABASE_ANON_KEY`: publishable/anon client key (**never** place the service-role key or JWT secret in any `VITE_*` variable).

---

## Running the Application

### Windows Launcher Script (Windows only)

```powershell
.\scripts\start-windows.ps1
```

(Or double-click `scripts\start-windows.bat`.) The launcher reuses verified NetSentinel processes already listening on ports `8000` and `5173` and refuses to terminate unknown processes.

### Manual Startup (Cross-Platform)

**Terminal 1 — FastAPI Backend (`http://127.0.0.1:8000`):**

```powershell
# Windows (PowerShell) — standard startup
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# Safe read-only startup (skips lifespan validation and empty-DB initialization)
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --lifespan off
```

```bash
# Linux / macOS
cd backend
./.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

- Health check (public): `http://127.0.0.1:8000/api/health`
- Interactive OpenAPI/Swagger UI (`/docs`, `/redoc`, `/openapi.json`) is **intentionally disabled** in `backend/app/main.py`.

**Terminal 2 — React / Vite Frontend (`http://127.0.0.1:5173`):**

```bash
cd frontend
npm run dev -- --host 127.0.0.1
```

Vite proxies `/api` requests and WebSockets to `http://127.0.0.1:8000` (`strictPort: true`). Press `Ctrl+C` in each terminal to stop the servers.

---

## Database & Migration Strategy

- **Local development (SQLite):** Defaults to `local-working-data/netsentinel.db` (outside `data/` and preserved backup directories).
  - If the SQLite database is completely empty (no tables/views), startup initializes tables via `create_all()`.
  - If the SQLite database already contains tables, startup performs a **read-only compatibility check** (never calling `create_all()` or silently stamping `alembic_version`).
- **Hosted / non-SQLite (PostgreSQL):**
  - Alembic is the authoritative schema migration mechanism; `Base.metadata.create_all()` is refused on `APP_ENV=production` or non-SQLite engines.
  - Run migrations explicitly against a confirmed empty PostgreSQL database before starting the server:
    ```bash
    cd backend
    alembic upgrade head
    ```
  - Production startup verifies `alembic_version` matches head and all expected tables/columns exist, failing loudly on any mismatch or drift. Downgrades intentionally raise `NotImplementedError`.
- See [`docs/DEPLOYMENT_PREPARATION.md`](docs/DEPLOYMENT_PREPARATION.md) for offline SQL inspection (`alembic upgrade head --sql`) and Render startup details.

---

## Dataset Ingestion & ML Workflow

1. Sign in at `http://127.0.0.1:5173`.
2. Open **Traffic Analysis** and either upload a CIC-IDS2017/custom CSV (up to 100 MB, 500,000 rows; training/analysis capped at 150,000 rows) or click **Generate Research Sample** to create a 400-row synthetic capture.
3. Train a Random Forest model in **Anomaly & ML Engine** (saved as `.joblib` via the active storage backend).
4. Execute **Run ML Pipeline** using one explicit mode: `unsupervised`, `supervised`, or `hybrid`.
5. Review flagged events in **Alert Center**, correlate incidents in **Incident Workspace**, explore **Network Topology**, query the **AI Assistant**, and export CSV/HTML reports.

See [`docs/DATASET_GUIDE.md`](docs/DATASET_GUIDE.md) and [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for methodology details.

---

## Testing & Continuous Integration

**Backend tests** (uses isolated temporary SQLite databases; live PostgreSQL integration test is opt-in and skipped by default):

```powershell
# Windows
backend\.venv\Scripts\python.exe -m pytest backend\tests -v
```

```bash
# Linux / macOS
backend/.venv/bin/python -m pytest backend/tests -v
```

**Opt-in disposable PostgreSQL integration test:**

Set `NETSENTINEL_TEST_POSTGRES_URL` (pointing to a confirmed empty disposable database) and `NETSENTINEL_TEST_POSTGRES_DISPOSABLE=1`, then run `python -m pytest backend/tests/test_postgres_integration.py -v`.

**Frontend checks:**

```bash
cd frontend
npm run lint
npm test
npm run build
```

**GitHub Actions (`.github/workflows/backend-ci.yml`):**

- `backend-test` (`ubuntu-latest`, Python `3.12.8`): installs with `constraints.txt`, runs `pip check`, verifies imports and `psycopg` driver, validates offline PostgreSQL DDL, and executes `pytest backend/tests -v`.
- `postgres-staging-check` (`ubuntu-latest`, Python `3.12.8` + ephemeral `postgres:16-alpine`): captures resolved Linux dependency versions, runs `test_postgres_integration.py`, and smoke-tests FastAPI lifespan + `/api/health` + auth guard against migrated PostgreSQL.
- `frontend-check` (`ubuntu-latest`, Node `22`): runs `npm ci`, `npm run lint`, `npm test`, and `npm run build`.

---

## Cloud Deployment Preparation

Render (`render.yaml`), PostgreSQL, private Supabase Storage, Vercel frontend configuration, environment variables, and safety notes are documented in [`docs/DEPLOYMENT_PREPARATION.md`](docs/DEPLOYMENT_PREPARATION.md).

---

## Troubleshooting

| Issue | Cause | Resolution |
| :--- | :--- | :--- |
| API calls return `401 Unauthorized` | Missing/invalid Supabase Auth token or unconfigured allowlist | Configure `SUPABASE_URL`, `SUPABASE_AUTHORIZED_USER_ID`, `VITE_SUPABASE_URL`, and `VITE_SUPABASE_ANON_KEY`, then sign in |
| Startup fails with `not initialized` or `revision mismatch` | Hosted/non-SQLite DB is unmigrated or drifted | Confirm target DB is safe, then run `cd backend && alembic upgrade head` |
| `uvicorn: command not found` | Using global Python instead of `backend/.venv` | Run via `backend\.venv\Scripts\python.exe -m uvicorn ...` (or `backend/.venv/bin/python`) |
| `Topology Unavailable` | Dataset has no IP columns | Include `Source IP` / `Destination IP` columns or generate a synthetic sample |
| Port `8000` or `5173` already in use | Existing server process bound to port | Identify the owning PID before restarting; never kill unknown processes |
| Upload returns `413` | File exceeds `MAX_UPLOAD_SIZE_MB` (default `100`) | Adjust `MAX_UPLOAD_SIZE_MB` in `.env` if appropriate |

---

## Academic Research Limitations

- Built as an undergraduate engineering research/demonstration platform — **not** a certified production SIEM/EDR.
- Statistical anomaly scores and uncalibrated classifier probabilities are triage aids requiring human analyst validation.
- Single-user allowlist only; no multi-tenant isolation or distributed rate limiting.
- Live cloud packet capture is unsupported; Windows metadata telemetry panels apply only to local Windows hosts.
