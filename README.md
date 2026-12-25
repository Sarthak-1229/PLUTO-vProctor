<div align="center">

<!-- Neo-Brutalist Hero Banner matching frontend/src/ theme (#F4F0EA, #FFE600, #67E8F9, #A7F3D0, #FECDD3, #000) -->
<img src="docs/assets/pluto-hero.svg" alt="PLUTO vProctor — Multimodal AI Video Interview & Proctoring Platform" width="100%" />

<br />

<!-- Flat Neo-Brutalist Action Badges -->
<p>
  <a href="https://plutovproctor.development.catalystappsail.in"><img src="https://img.shields.io/badge/LIVE_DEMO-APPSAIL-FFE600?style=for-the-badge&logo=fastapi&logoColor=000000&labelColor=FFE600" alt="Live AppSail Demo" /></a>
  <a href="https://pluto-vproctor-60088200944.development.catalystserverless.in/app/index.html"><img src="https://img.shields.io/badge/WEB_CLIENT-CATALYST-67E8F9?style=for-the-badge&logo=react&logoColor=000000&labelColor=67E8F9" alt="Zoho Web Client" /></a>
  <a href=".github/workflows/ci.yml"><img src="https://img.shields.io/badge/CI_GATES-PYTEST_%7C_PG16_%7C_VITE-A7F3D0?style=for-the-badge&logo=githubactions&logoColor=000000&labelColor=A7F3D0" alt="CI Gates" /></a>
  <a href="docs/deployment/GO_LIVE_CHECKLIST.md"><img src="https://img.shields.io/badge/SECURITY-MEMORY_JWT_%2B_CSRF-FECDD3?style=for-the-badge&logo=jsonwebtokens&logoColor=000000&labelColor=FECDD3" alt="Security Model" /></a>
</p>

<!-- Quick Jump Bar -->
<p>
  <a href="#-live-portals"><b>Live Portals</b></a> ·
  <a href="#-7-step-interview-flow"><b>Interview Flow</b></a> ·
  <a href="#-system-architecture"><b>Architecture</b></a> ·
  <a href="#-scoring--benchmarks"><b>Scoring &amp; Benchmarks</b></a> ·
  <a href="#-quickstart"><b>Quickstart</b></a> ·
  <a href="#-docker-pg16--worker"><b>Docker &amp; Worker</b></a> ·
  <a href="#-repository-layout"><b>Repo Layout</b></a> ·
  <a href="#-documentation"><b>Docs</b></a>
</p>

</div>

---

> **PLUTO vProctor** (*Personalized Learning & Unified Test Operations — Virtual Proctor*) combines **automated self-practice mock interviews** and **live recruiter-hosted WebRTC rooms** with real-time 478-landmark iris gaze tracking, acoustic disfluency DSP, a deterministic 4-bucket rubric, and tamper-evident millisecond deduction dossiers — styled with a bold **Neo-Brutalist** UI.

---

## Live Portals

| Portal / Surface | URL | Mode / Role | Key Capabilities |
| :--- | :--- | :--- | :--- |
| **Hosted AppSail (API + SPA)** | [`plutovproctor.development.catalystappsail.in`](https://plutovproctor.development.catalystappsail.in) | Public / Candidate / Admin | FastAPI backend, React 19 SPA, self-hosted MediaPipe WASM, `/api/health`, `/api/ready`, `/api/auth/config` |
| **Zoho Web Client Redirect** | [`pluto-vproctor-60088200944.development.catalystserverless.in`](https://pluto-vproctor-60088200944.development.catalystserverless.in/app/index.html) | Browser Entry | Lightweight redirect shell to AppSail origin |
| **Local Candidate Portal** | `http://localhost:5173/login` | `candidate` | Resumes, job recommendations, 7-step practice wizard, roadmap, PDF dossier export |
| **Local Admin Console** | `http://localhost:5173/admin/login` | `admin` / `super_admin` | Room scheduling, live WebRTC host controls, question sets, candidate governance, audit trails |
| **OpenAPI Swagger Docs** | `http://127.0.0.1:8000/docs` | Dev / Operator | Interactive REST & schema docs |

---

## 7-Step Interview Flow

<img src="docs/assets/pluto-pipeline.svg" alt="7-Step Self-Practice and Evaluation Pipeline" width="100%" />

| Mode | Target User | Media Transport | Question Selection | Output |
| :--- | :--- | :--- | :--- | :--- |
| **Self-Practice Mode** | Candidates & learners | Client `MediaRecorder` + chunked resumable upload | 0/1 Knapsack + MMR over **1,799** verified dataset questions | Instant dossier, clickable deduction timeline, PDF & roadmap |
| **Hosted Live Room** | Recruiters & candidates | Dual-stream P2P WebRTC (with ephemeral coturn HMAC creds) | Custom versioned Admin Question Sets or catalog selection | Live proctoring alerts, synchronized room controls, audit report |

---

## System Architecture

```mermaid
flowchart TD
    subgraph Browser["Frontend SPA — React 19 + Vite 8 (Neo-Brutalist UI)"]
        UI_Practice["7-Step Practice Wizard"]
        UI_Live["Live Hosted Room (WebRTC + WS)"]
        UI_Admin["Admin Console & Governance"]
        WASM["Self-Hosted MediaPipe WASM\n(478 landmarks · 0 CDN calls)"]
    end

    subgraph Web["AppSail Web Tier — FastAPI (Python 3.10/3.12)"]
        MW["CSP · CSRF · Request-ID · Rate Limiter"]
        Auth["Argon2id · Memory JWT · HttpOnly Refresh\nBroadcastChannel Multi-Tab Sync"]
        Rooms["WebSocket Room Manager\n(heartbeat + snapshot resync)"]
        Market["Market API (ETag + 304)\nAdzuna Quota Guard"]
    end

    subgraph Worker["Dedicated CPU Worker (backend/Dockerfile.worker · Py 3.12)"]
        Queue["Durable Job Queue\n(SELECT ... FOR UPDATE SKIP LOCKED)"]
        ASR["ASR: Deepgram / Faster-Whisper (int8)\n+ Acoustic Filler DSP"]
        CV["Gaze & Head Pose Pipeline\n(One-Euro Filter · 3D Euler)"]
        Eval["Batched LLM Rubric + ONNX MiniLM\n+ Deterministic Layer-3 Fallback"]
    end

    subgraph Data["Persistence & Storage"]
        DB[("PostgreSQL 16 (or SQLite WAL)\nAlembic 0001 → 0012")]
        Obj[("Zoho Stratus / Local Disk\nResumable HTTP 206 Range")]
    end

    Browser <-->|"REST + ETag + Chunked Upload"| MW
    UI_Live <-->|"WS Signaling"| Rooms
    UI_Live <-.->|"P2P Audio/Video"| UI_Live
    MW --> Auth & Rooms & Market
    Web --> DB & Obj
    Worker <-->|"HMAC-Signed Range Download"| Web
    Worker --> Queue
    Queue --> ASR & CV --> Eval --> DB
```

> **Isolation guarantee:** The AppSail web process **never** imports `av`, `cv2`, `mediapipe`, or `faster_whisper`. Heavy ML runs exclusively inside the dedicated CPU worker (`backend/worker.py`).

---

## Scoring & Benchmarks

<img src="docs/assets/pluto-scoring.svg" alt="Deterministic 4-Bucket Scoring Weights" width="100%" />

### Verified Performance & Quality Snapshot

| Category | Metric | Measured Result | Notes |
| :--- | :--- | :--- | :--- |
| **PostgreSQL 16 Load (`k6`)** | `market_api_bench.js` | **`p95 = 107.17 ms`** (`0%` err) | 4,331 reqs on live PG 16.16 |
| **PostgreSQL 16 Load (`k6`)** | `mixed_interview_start.js` | **`p95 = 135.34 ms`** (`0%` err) | 80 reqs, full start flow |
| **PostgreSQL 16 Load (`k6`)** | `browse.js` (unauth) | **`p95 = 397.23 ms`** (`0%` err) | 1,236 reqs |
| **Retrieval Quality** | ONNX MiniLM (`all-MiniLM-L6-v2`) | **`96.0%` Recall@5** | Baked 86.2 MB ONNX model |
| **Answer Ordering Guarantee** | Layer-3 Fallback (`force_fallback=True`) | **`99.2 > 63.5 > 0.2 > 0.0 >= 0.0`** | Reference > Partial > Vague > Off-topic >= Empty |
| **Frontend Bundle** | Vite 8.3.8 production build | **18 JS chunks, all `< 500 kB`** | Largest: `vendor-react` `210.91 kB`, `index` `115.70 kB` |
| **Range Download Resume** | Live TCP interrupt @ 300 KB | **`206 Partial Content` · SHA-256 match** | `6.29 MB` recording, `0.19s` |
| **Worker Sizing (15s fixture)** | Video / Audio peak RAM | **`155.4 MB` / `473.8 MB`** | `WORKER_CONCURRENCY=1` recommended for 2 GB RAM |

<details>
<summary><b>Whisper CPU Benchmark Results (click to expand)</b></summary>

<br />

Measured on `dev-docs/benchmarks/benchmark_ref.wav` (copied locally in `storage/benchmarks/`, **68.18s**, stereo 48 kHz resampled to 16 kHz mono, CPU `int8`, 4 threads) using [`scripts/benchmark_whisper_models.py`](scripts/benchmark_whisper_models.py):

| Model | Load Time | Transcribe Time | Sec / Audio Min | Est. 10-min Interview | WER | Hard Fillers (`um`/`uh`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `base.en` *(current default)* | `2.12s` *(warm)* | `4.57s` | `4.02 s/min` | **`40.2s`** | **`14.94%`** | `0` *(of 4 in ref)* |
| `small.en` | `37.50s` *(cold dl)* | `37.05s` | `32.60 s/min` | **`326.0s`** (~5.4m) | **`5.19%`** | `0` *(of 4 in ref)* |
| `distil-large-v3` | — | — | — | — | *not yet run* | *~1.5 GB download* |

**Recommendation (default unchanged):** Keep `WHISPER_MODEL_SIZE=base.en` for fast CPU turnaround (`~40s` per 10-min interview). Switch to `small.en` only if your worker latency budget accepts `~5.4 min` per 10-min interview for **~3× lower WER (`5.19%`)**, and prefer Deepgram as primary ASR (`ASR_PROVIDER_ORDER=deepgram,faster_whisper`) for accurate filled-pause capture once `DEEPGRAM_API_KEY` is configured.

</details>

<details>
<summary><b>Core Hand-Implemented Algorithms (click to expand)</b></summary>

<br />

- **Search & Matching:** Trie prefix autocomplete, Levenshtein edit distance, KMP & Rabin-Karp substring match, BM25 relevance, TF-IDF cosine, RapidFuzz.
- **Optimization & Diversity:** 0/1 Knapsack duration budgeting, Maximal Marginal Relevance (MMR), MinHash near-duplicate filtering, Interval Merge, RAKE keyword extraction.
- **Real-Time Vision & Signal:** One-Euro adaptive filter, Kalman/sliding-window smoothing, 3D Euler head pose from 478 MediaPipe landmarks + iris centers (468/473), acoustic energy silence & WPM analysis.
- Full complexity reference: [`docs/ALGORITHMS.md`](docs/ALGORITHMS.md).

</details>

---

## Quickstart

<details open>
<summary><b>Local Development — Windows One-Click or Dual-Terminal (click to toggle)</b></summary>

<br />

### Prerequisites
- **Python** `3.12` (or `3.11`) · **Node.js** `22+` (`24.22.1+` recommended) · **Chrome / Edge** desktop browser with webcam & mic.

### 1. Install Dependencies
```powershell
# Backend virtual environment
python -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install --upgrade pip
backend\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt

# Frontend dependencies
npm --prefix frontend ci
```

### 2. Configure Environment
Copy `.env.example` to `.env` (never commit `.env` files):
```ini
ENVIRONMENT=development
AUTH_ENABLED=True
HOSTED_ROOMS_ENABLED=True
DATABASE_URL=sqlite:///./backend/app/pluto.db
LLM_PROVIDER_ORDER=groq
LLM_LIVE_FOLLOWUP_ENABLED=false
WHISPER_MODEL_SIZE=base.en
ADZUNA_PUBLISHING_ENABLED=false
```

### 3. Run the Platform
```powershell
# Option A: One-click Windows launcher
.\run_dev.bat

# Option B: Manual dual-terminal
# Terminal 1 (Backend API on :8000)
backend\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
# Terminal 2 (Frontend Vite on :5173)
npm --prefix frontend run dev
```

</details>

<details>
<summary><b>Docker, PostgreSQL 16 & CPU Worker (click to expand)</b></summary>

<br />

### Build & Smoke-Test the Offline Worker Image
```bash
docker build -f backend/Dockerfile.worker -t pluto-worker:local .
docker run --rm --network none --memory 2g --memory-swap 2g \
  -e HF_HUB_OFFLINE=1 -e WORKER_CONCURRENCY=1 \
  -e DATABASE_URL=sqlite:///:memory: \
  pluto-worker:local python -m backend.scripts.smoke_worker_image
```

### Fresh PostgreSQL 16 + Alembic Migrations (`0001` → `0012`)
```bash
docker run -d --name pluto-pg -e POSTGRES_USER=pluto_user -e POSTGRES_PASSWORD=pluto_password -e POSTGRES_DB=pluto_db -p 127.0.0.1:5432:5432 postgres:16-alpine
export DATABASE_URL="postgresql://pluto_user:pluto_password@127.0.0.1:5432/pluto_db"
alembic upgrade head
alembic check
```

See [`docs/deployment/POSTGRES_RUNBOOK.md`](docs/deployment/POSTGRES_RUNBOOK.md) and [`docs/deployment/WORKER_RUNBOOK.md`](docs/deployment/WORKER_RUNBOOK.md).

</details>

<details>
<summary><b>Security, Resilience & Governance (click to expand)</b></summary>

<br />

- **Authentication:** Argon2id password hashing, **memory-only access tokens** (`AUTH_TOKEN_STORAGE=memory`, zero `localStorage` persistence), rotating HttpOnly refresh token families, double-submit CSRF, `BroadcastChannel('pluto_auth')` multi-tab login/logout sync, `navigator.locks` refresh race guard.
- **Hardened Transport:** Strict CSP (zero CDN dependency — all 6 MediaPipe WASM files self-hosted in `frontend/public/mediapipe/wasm/`), magic-byte resume upload validation (PDF/DOCX/TXT, max 5 MB), ephemeral RFC coturn HMAC-SHA1 TURN credentials.
- **Worker & Quota Resilience:** Durable `processing_jobs` queue with `SKIP LOCKED`, quota deferral ceiling (`LLM_QUOTA_MAX_DEFERRALS=60`, `LLM_QUOTA_MAX_DEFERRAL_SECONDS=7200`) surfacing `"waiting for scoring capacity"` before clean Layer-3 fallback, daily interview cap (IST midnight reset), Prometheus `/metrics` (bearer-gated), optional Sentry hook.
- **Secret Hygiene:** `gitleaks` full-history triage verified clean (0 real keys leaked in git history). Always run `gitleaks protect --staged --no-banner` before committing.
- Full reference: [`docs/SECURITY.md`](docs/SECURITY.md).

</details>

<details>
<summary><b>Deploy to Zoho Catalyst (click to expand)</b></summary>

<br />

```powershell
# 1. Build frontend and validate package
npm --prefix frontend run build
backend\.venv\Scripts\python.exe scripts\validate_deployment_package.py

# 2. Sync frontend/dist -> backend/static_dist (when SERVE_SPA=true)
# 3. Deploy AppSail and Web Client separately (avoids PowerShell comma split)
catalyst deploy --only appsail
catalyst deploy --only client
```

Full checklist, env var matrix, and rollback steps: [`docs/deployment/GO_LIVE_CHECKLIST.md`](docs/deployment/GO_LIVE_CHECKLIST.md) and [`docs/deployment/ZOHO_DEPLOYMENT_GUIDE.md`](docs/deployment/ZOHO_DEPLOYMENT_GUIDE.md).

</details>

<details>
<summary><b>Automated Verification & CI Gates (click to expand)</b></summary>

<br />

| Gate | Command | Status |
| :--- | :--- | :--- |
| **Backend Tests** | `backend\.venv\Scripts\python.exe -m pytest backend/tests/ -q --tb=short` | **361 passed**, 2 PG-only skipped, 0 failed (`157.30s`) |
| **Fixture Gate** | `backend\.venv\Scripts\python.exe backend/scripts/evaluate_fixtures.py --gate-check` | **PASSED** (`Look-away 100%`, `Median err 2.07s ≤ 4.0s`) |
| **Frontend Lint** | `npm --prefix frontend run lint` | **0 errors** (`oxlint`) |
| **Frontend Unit Tests** | `npm --prefix frontend test` | **37/37 passed** |
| **Frontend Build** | `npm --prefix frontend run build` | **1,966 modules**, all 18 JS chunks `< 500 kB` |
| **Deploy Validator** | `backend\.venv\Scripts\python.exe scripts/validate_deployment_package.py` | **0 Errors · 0 Warnings · 0 Blockers** |
| **Worker Imports** | `python -c "import av, cv2, mediapipe, sklearn, faster_whisper; print('WORKER_IMPORTS_OK')"` | **WORKER_IMPORTS_OK** |
| **GitHub Actions** | [`.github/workflows/ci.yml`](.github/workflows/ci.yml) | `worker-image` · `backend-test-gate` · `postgres-migration-gate` · `frontend-build-gate` |

</details>

---

## Repository Layout

The repository separates **runtime/deployment files** from **development-only archive docs** (`dev-docs/`, excluded from Docker & Catalyst builds):

```text
PLUTO-vProctor/
├── backend/                  # FastAPI API, Alembic (0001–0012), worker.py, Dockerfiles, tests/
├── frontend/                 # React 19 + Vite 8 Neo-Brutalist SPA, self-hosted MediaPipe WASM, e2e/
├── datasets/                 # Curated 1,799-question catalog (eval test split strictly isolated)
├── deploy/                   # Catalyst redirect shell, staging TURN & Zoho templates
├── loadtest/                 # grafana/k6 scripts (market, interview start, browse, upload, ws)
├── scripts/                  # Benchmarks, migration, deploy, validation & eval CLI tools
├── docs/                     # ACTIVE docs: Architecture, API, Schema, Security, Manuals, Deployment
│   └── assets/               # Neo-Brutalist SVG banners & diagrams for README.md
├── dev-docs/                 # ARCHIVE: planning/, logs/, spec/, reports/, benchmarks/, loadtest/
├── storage/                  # Git-ignored local recordings, resumes, temp audio & benchmarks/
├── catalyst.json             # Zoho Catalyst AppSail + Web Client config
├── docker-compose*.yml       # Local SQLite, standard & staging Compose stacks
└── run_dev.bat / run_dev.sh  # One-click local startup scripts
```

---

## Documentation

| Active Reference (`docs/`) | Development Archive (`dev-docs/`) |
| :--- | :--- |
| [Documentation Index](docs/INDEX.md) | [Dev Archive Index](dev-docs/README.md) |
| [System Architecture](docs/ARCHITECTURE.md) | [Upgrade Log](dev-docs/logs/UPGRADE_LOG.md) |
| [API Reference](docs/API.md) | [Planning & Audit Specs](dev-docs/planning/) |
| [Database Schema](docs/DATABASE_SCHEMA.md) | [Engineering Specs](dev-docs/spec/) |
| [Algorithms & Complexity](docs/ALGORITHMS.md) | [PostgreSQL k6 Load Results](dev-docs/loadtest/POSTGRES_K6_RESULTS.md) |
| [Scoring Methodology](docs/SCORING.md) | [Dataset & Eval Reports](dev-docs/reports/) |
| [Security Architecture](docs/SECURITY.md) | [Benchmark Studies](dev-docs/benchmarks/) |
| [Go-Live Checklist](docs/deployment/GO_LIVE_CHECKLIST.md) | [Decisions & Limitations](dev-docs/logs/) |
| [Candidate Manual](docs/manuals/CANDIDATE_USER_MANUAL.md) · [Admin Manual](docs/manuals/ADMIN_USER_MANUAL.md) | [Mini Project Report (.docx)](dev-docs/reports/PLUTO_vProctor_Mini_Project_Report.docx) |

---

## Owner Actions Before Full Production Cutover

- [ ] Provision managed **PostgreSQL 16** and deploy the dedicated **CPU worker** pointing to the shared DB & matching `WORKER_API_TOKEN_SECRET`.
- [ ] Rotate the old bootstrap admin password from pre-redaction history in Catalyst.
- [ ] Set `DEEPGRAM_API_KEY` (for live 30s smoke test & filled-pause ASR) and confirm Zoho QuickML / TURN credentials as needed.
- [ ] Obtain written Adzuna permission before changing `ADZUNA_PUBLISHING_ENABLED=false` → `true`.
- [ ] Upgrade local Node.js to `v24.22.1+` when using Zoho Catalyst CLI.
