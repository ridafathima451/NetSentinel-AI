# NetSentinel AI — System Architecture & Methodology

## 1. High-Level Architecture

NetSentinel AI is organized into decoupled layers:

```text
┌─────────────────────────────────────────────────────────────┐
│                       React Frontend                        │
│   (Vite + TypeScript + Tailwind CSS + Recharts + React Flow)│
│   - AuthGate (Supabase Auth sign-in)                        │
│   - 11 Analyst Pages + Windows Telemetry Panels             │
└──────────────────────────────┬──────────────────────────────┘
                               │ REST / JSON + Authenticated WebSockets
                               │ (Vite /api proxy in dev; CORS allowlist)
┌──────────────────────────────▼──────────────────────────────┐
│                    FastAPI Backend Engine                   │
│   - Auth Guard (Supabase JWT: JWKS ES256/RS256 or HS256)    │
│   - Public: /api/health (OpenAPI/Swagger disabled)          │
│   - Protected Routers/Routes: /system/status, /datasets,    │
│     /analysis, /models, /alerts, /investigations,           │
│     /assistant, /reports, /topology, /monitoring            │
│   - Per-process concurrency & payload/row limits            │
│   - Persistence: SQLAlchemy ORM + Alembic migrations        │
│     (Local dev: SQLite | Hosted: PostgreSQL via psycopg3)   │
│   - File/Model Storage: Local filesystem or private         │
│     Supabase Storage bucket (backend service-role key)      │
└──────────────┬──────────────────────────────┬───────────────┘
               │                              │
┌──────────────▼──────────────┐┌──────────────▼───────────────┐
│     Machine Learning Core   ││     Incident Response Core   │
│ - Traffic Preprocessor      ││ - Deterministic Correlation  │
│ - Isolation Forest Detector ││ - Investigation Timeline     │
│ - Random Forest Classifier  ││ - Evidence-Grounded Copilot  │
│ - Explainability (Z-Scores) ││   (Gemini or local fallback) │
│ - Joblib Artifact Storage   ││ - CSV / HTML Report Engine   │
│                             ││ - Passive Monitoring &       │
│                             ││   Windows Metadata Telemetry │
└─────────────────────────────┘└──────────────────────────────┘
```

---

## 2. Security & Runtime Architecture

- **Authentication:** Every non-health endpoint and monitoring WebSocket requires a valid Supabase Auth access token matching the configured `SUPABASE_AUTHORIZED_USER_ID` (single-user allowlist; no multi-tenant ownership isolation).
- **Disabled API Docs:** `docs_url`, `redoc_url`, and `openapi_url` are set to `None` in `backend/app/main.py` to minimize public surface.
- **Database Startup Safety (`backend/app/db/init_db.py`):**
  - Production and non-SQLite databases (PostgreSQL) **never** execute `Base.metadata.create_all()`. Startup runs read-only checks confirming `alembic_version` matches the single expected head revision and all modeled tables/columns exist.
  - Local development SQLite databases (`local-working-data/netsentinel.db`) initialize via `create_all()` only when completely empty; existing populated databases are checked read-only without silent stamping or modification.
  - Protected directories (`data/`, external backup/recovery locations) are rejected by `Settings` validation for SQLite URLs.
- **Storage Backend (`backend/app/services/storage.py`):**
  - `STORAGE_BACKEND=local`: stores uploads, samples, `.joblib` pipelines, and exports under `local-working-data/`.
  - `STORAGE_BACKEND=supabase`: stores artifacts in a private Supabase Storage bucket using server-side bearer requests with `SUPABASE_SERVICE_ROLE_KEY`.
- **Resource Bounds (`backend/app/core/limits.py`):** Upload size (100 MB), CSV rows (500,000), CSV columns (256), and analysis/training rows (150,000) are capped, and intensive operations share a per-process single-slot concurrency limit.
- **Passive Telemetry (Windows Local Only):**
  - Endpoint Snapshot Collector (`endpoint_snapshot_collector.py`) and Windows Interface Counter Telemetry (`windows_interface_telemetry.py`) guard `ctypes.WinDLL` calls behind `os.name == "nt"` and never execute at import time on Linux.
  - Cloud live packet capture is disabled (`ALLOW_LIVE_CAPTURE=false`).

---

## 3. Machine Learning Methodology

### A. Unsupervised Anomaly Detection (Isolation Forest)
- **Algorithm**: `sklearn.ensemble.IsolationForest`
- **Purpose**: Identifies outlier network behaviors without assuming labels exist.
- **Normalization**: Scikit-learn's `decision_function` returns raw anomaly scores (lower = more anomalous). NetSentinel AI normalizes these into $[0.0, 1.0]$ where:
  - $\ge 0.85$: **CRITICAL** Risk
  - $0.70 - 0.84$: **HIGH** Risk
  - $0.50 - 0.69$: **MEDIUM** Risk
  - $< 0.50$: **LOW** Risk

### B. Supervised Classification (Random Forest)
- **Algorithm**: `sklearn.ensemble.RandomForestClassifier`
- **Validation**: Train/Test splitting (configurable default 25%) with stratified sampling.
- **Metrics Reported**:
  - Accuracy (Test partition)
  - Macro & Weighted Precision, Recall, F1-Score
  - Multi-class / Binary ROC-AUC
  - Confusion Matrix heatmap
  - Class-wise performance reports

### C. Explicit Analysis Modes
- **Unsupervised** fits Isolation Forest on the selected candidate features and does not use dataset labels.
- **Supervised** requires an explicitly selected trained classifier and a recognized benign class in its training labels. Its anomaly flag comes from the predicted class; its score is the classifier-estimated probability of any non-benign class.
- **Hybrid** runs both branches. An event is flagged if either branch flags it, and its prioritization score is the maximum of the Isolation Forest normalized score and classifier-estimated non-benign probability.
- Classifier probability estimates are not guaranteed to be calibrated. The hybrid maximum is a prioritization score, not a probability. Missing classifiers, unreadable artifacts, incompatible features, or missing benign classes produce explicit errors rather than falling back to another mode.

### D. Explainable AI (XAI)
- **Global Feature Importance**: Derived from Gini impurity reduction across tree splits.
- **Per-Event Attribution**: Computes standard deviation score ($z$-score) against reference baseline distributions:
  $$z = \frac{|x_i - \mu_i|}{\sigma_i}$$
- **Domain Rationale**: Matches anomalous features (e.g. forward packet burst, zero flow duration) to documented cybersecurity attack patterns.

---

## 4. Incident Correlation Rules

NetSentinel AI uses deterministic correlation rules:
1. **Port Probing**: Same Source IP touching $\ge 3$ distinct destination ports.
2. **Volumetric Flood**: Same Source IP generating multiple high-risk anomalies.
3. **Targeted Entity**: Same Destination IP receiving anomalies from multiple distinct sources.

---

## 5. Verification & CI Architecture

GitHub Actions (`.github/workflows/backend-ci.yml`) runs three isolated jobs with no production secrets:
1. **`backend-test`**: Ubuntu + Python `3.12.8`, reproducible install via `backend/constraints.txt`, `pip check`, import & driver checks, offline PostgreSQL DDL generation, and full `pytest backend/tests -v`.
2. **`postgres-staging-check`**: Ubuntu + Python `3.12.8` + ephemeral `postgres:16-alpine` service container, capturing resolved Linux dependencies, running opt-in `test_postgres_integration.py`, and smoke-testing FastAPI lifespan + `/api/health` + auth guard.
3. **`frontend-check`**: Ubuntu + Node `22`, running `npm ci`, `npm run lint`, `npm test`, and `npm run build`.
