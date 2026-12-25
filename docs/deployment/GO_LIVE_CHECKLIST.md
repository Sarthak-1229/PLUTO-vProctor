# PLUTO vProctor — Go-Live Checklist & Deploy Runbook

> Generated on branch `upgrade` (HEAD migration: `0012_market_perf_indexes`). Do **not** deploy to production until every blocker in §1 is cleared.

## 1. Pre-Deploy Blockers & Verification Status (Updated 2026-12-24)

### Development deployment

- [x] [Zoho Web Client](https://pluto-vproctor-60088200944.development.catalystserverless.in/app/index.html) redirected to [AppSail](https://plutovproctor.development.catalystappsail.in/) in headless Chromium. Both page loads rendered with zero console or page errors. The direct AppSail response included a CSP without `cdn.jsdelivr.net`.
- [x] Public GETs to `/api/health`, `/api/ready`, `/api/auth/config` and `/api/market/roles` returned HTTP 200. Auth storage was `memory`. All three MediaPipe WASM resources returned HTTP 200, `application/wasm` and valid WASM magic bytes.
- [ ] **BLOCKED** — The 25 distinct IDs matched the real role catalog. All 25 counts were zero with `market_data_available=false`, no timestamp and no sources. Treat counts as unavailable until an authorized import can be reconciled with stored postings.
- [ ] **BLOCKED** — Confirm import isolation inside the deployed Python 3.10 process. Verify authenticated login, interview, upload, worker processing and report with an authorized staging account. Public GETs and mocked local browser tests only cover the public shell and local behavior.
- [x] **VERIFIED (Supabase Postgres provisioned at \$0):** Project **`pluto-vproctor`** (`ojursmzjyuiqtjxwzusb`, `ap-south-1` Mumbai) is `ACTIVE_HEALTHY` with Alembic schema **`0012_market_perf_indexes`** applied (**34/34 tables**, **RLS enabled on 34/34** for default-deny Data API protection; `get_advisors(security)` has zero WARN/ERROR lints).
- [ ] **Owner step — copy Supabase `DATABASE_URL` into Catalyst & deploy worker:** Grab the **Session Pooler URI** from Supabase Dashboard → Project Settings → Database, set it as `DATABASE_URL` in Catalyst AppSail `pluto-backend`, run `scripts/migrate_sqlite_to_postgres.py` (dry-run then real), and deploy `backend/Dockerfile.worker` with the same `DATABASE_URL`, matching `WORKER_API_TOKEN_SECRET`, and `WORKER_API_BASE_URL=https://plutovproctor.development.catalystappsail.in`.
- [x] **Node.js upgraded (`v24.13.0` → `v24.22.3`)** via `winget upgrade OpenJS.NodeJS.24` (Catalyst CLI security warning cleared). Keep the candidate relevance model inactive until owner approval.

### Release checks

- [x] `gitleaks` full-history scan (109 commits) triaged: **4 hits are all NOT real keys** (3 test/doc placeholders + 1 SHA-256 manifest hash).
- [x] `a257f28` answer-eval change reviewed; score-ordering verified under `force_fallback=True` (`99.2 > 63.5 > 0.2 > 0.0 >= 0.0`).
- [x] Worker interrupted Range download & checksum mismatch unit tests verified locally (`test_p3_durable_jobs.py`).
- [x] Vite `8.3.4 → 8.3.8` (`npm audit`: `0 vulnerabilities`); all 18 JS chunks `< 500 kB`; Playwright smoke E2E `3/3` passed.
- [x] **VERIFIED (Live PostgreSQL `16.16`):** `alembic upgrade head` (`0012_market_perf_indexes`), `alembic check`, `0008–0012` round-trip with live sessionless `MARKET_INGEST` row, offline `0009` PL/pgSQL `DO $$` block, both previously skipped PG pytest tests (`6/6` passed after fixing `test_p1_database.py`), and `migrate_sqlite_to_postgres.py` (dry-run + real copy, 33/33 tables matched).
- [x] **VERIFIED (Live TCP interrupted download):** `6.29 MB` recording cut at `300 KB` resumed at byte `307200` (`206 Partial Content`) against Uvicorn + PG16 with SHA-256 match (`0.19s`).
- [x] **VERIFIED (`grafana/k6` on PG16):** `market_api_bench.js` **`p95=107.17ms`** (`0%` err), `mixed_interview_start.js` **`p95=135.34ms`** (`0%` err), `browse.js` **`p95=397.23ms`** (`0%` err). Results in `docs/loadtest/POSTGRES_K6_RESULTS.md`.
- [x] **MEASURED (local fixture RAM/time):** `fixture_synth_001.webm` (`15s`): video peak `155.4 MB` (`3.82s`), audio peak `473.8 MB` (`3.07s`); keep `WORKER_CONCURRENCY=1` on 2 GB containers.
- [x] Docker build checks and the local offline model smoke script passed. The new `worker-image` GitHub Actions job builds `backend/Dockerfile.worker` and runs the smoke script without networking or provider credentials.
- [x] **VERIFIED (GitHub Actions run `51736815962` on `main` `cd8f19b`):** All 4 CI jobs passed (`Backend Unit, Proctoring & Monotonic Scoring Gate`, `Build worker and load baked models offline`, `Frontend Lint, Unit Tests & Build Gate`, `Fresh PostgreSQL Alembic Migration Gate`). Raw worker log bytes (`WORKER_IMAGE_BYTES`, `WORKER_SMOKE_PEAK_RSS_KIB`) require GitHub sign-in to view.
- [ ] **BLOCKED (owner):** Exposed old bootstrap admin password rotated in Catalyst, admin login reset, sessions revoked.
- [x] **MEASURED (Whisper CPU int8 on `dev-docs/benchmarks/benchmark_ref.wav`, `68.18s`, 4 threads):** `base.en` WER **`14.94%`** (`4.02 s/audio-min`, est. 10-min: `40.2s`, `0` hard fillers); `small.en` WER **`5.19%`** (`32.6 s/audio-min`, est. 10-min: `326.0s`, `0` hard fillers). Keep `WHISPER_MODEL_SIZE=base.en` until owner approves switching to `small.en` (or enabling Deepgram primary for filler capture). `distil-large-v3` not yet benchmarked (`~1.5 GB` download).
- [x] **VERIFIED (Deepgram `nova-2` full 68.18s test):** `5.19%` WER, **`4/4` spoken fillers** detected (`uh` 33.89s, `um` 45.49s, `uh` 53.73s, `uh` 62.65s), `7.46s` latency, ~\$0.0049/call (~\$0.038 total spent across smoke + feature suite). Audio Intelligence (`diarize`, `sentiment`, `topics`, `intents`, `summarize=v2`) & `detect_language` (`en`, `0.9997`) all passed.
- [x] **Configured weekly Adzuna lock (`d42e957`) + full filter/sort UI (`7718421`):** `ADZUNA_RESULTS_PER_PAGE=50`, `ADZUNA_MAX_QUERIES_PER_RUN=1`, `ADZUNA_MIN_INTERVAL_HOURS=168`, `ADZUNA_PUBLISHING_ENABLED=false` (1/25 test calls used: `50` jobs, `67,582` India total). Free no-card sources verified live: `arbeitnow` (`25`), `remotive` (`12`), `jobicy` (`20`), `themuse` (`403`).
- [ ] **Optional (owner):** Zoho QuickML credit balance & RPM/billing confirmed (kept as optional backup behind Groq primary).
- [x] **NOT NEEDED (candidate-only video):** TURN relay server not required because only the candidate's video is recorded/assessed (no two-way interviewer video stream).
- [ ] **BLOCKED (owner):** Adzuna written permission received before setting `ADZUNA_PUBLISHING_ENABLED=true`.
- [ ] **BLOCKED (owner):** Real-LLM scoring calibration spot-check (batched vs per-answer) with a real API key.
- [ ] **BLOCKED (staging deploy):** Authenticated `browse.js`, 200 MB `upload_chunked.js`, `ws_rooms.js`, and remote staging k6 runs.

## 2. Deploy Order
1. **Provision database & secrets** (PostgreSQL 16, Catalyst AppSail env vars, Worker env vars).
2. **Run database migrations:**
   ```bash
   alembic upgrade head
   alembic check
   ```
   Confirm revision is `0012_market_perf_indexes`.
3. **Deploy AppSail web service** (Python 3.10, `PROCESSING_MODE=worker`). Verify:
   - `python3.10 -c "import sys, backend.app.main; assert not [m for m in ('av','cv2','mediapipe','faster_whisper') if m in sys.modules]"`
   - `GET /api/health` → `200 ok`
   - `GET /api/ready` → `200` (DB & storage healthy)
   - `GET /api/auth/config` → `auth_token_storage: "memory"`
4. **Deploy Worker service** (`Dockerfile.worker`, Python 3.12) pointing to the same `DATABASE_URL`, `WORKER_API_BASE_URL`, and `WORKER_API_TOKEN_SECRET`.
5. **Confirm heartbeat:** `GET /api/admin/health/detail` shows `worker_alive: true`, `worker_alert: null`, `llm_quota`, `deepgram_budget`, `shared_metrics`.
6. **Verify `/metrics`** with `Authorization: Bearer $METRICS_TOKEN`.
6. **Smoke test:** candidate login (verify zero `pluto_access_token` in `localStorage`), fake-mic/cam interview, upload, worker processing, report badge (`scoring_mode`, `asr_provider`), logout across two tabs.

## 3. Environment Variables Reference

| Variable | Tier | Purpose |
|---|---|---|
| `ENVIRONMENT` | Both | `staging` or `production` (enables fail-fast safety checks) |
| `DATABASE_URL` | Both | PostgreSQL 16 connection URL (`postgresql+psycopg://...`) |
| `SECRET_KEY` | Web | User JWT signing secret (≥32 chars, random; **never equal to** `WORKER_API_TOKEN_SECRET`) |
| `AUTH_ENABLED` | Web | `true` in staging/production |
| `AUTH_TOKEN_STORAGE` | Web | `memory` (default) or `local` (instant rollback flag) |
| `COOKIE_SECURE` | Web | `true` in staging/production |
| `CORS_ORIGINS` | Web | Allowed HTTPS origins |
| `PROCESSING_MODE` | Both | `worker` in staging/production (prevents heavy ML imports on AppSail) |
| `WORKER_API_BASE_URL` | Worker | Public HTTPS origin of AppSail for resumable media downloads |
| `WORKER_API_TOKEN_SECRET` | Both | Dedicated HMAC secret for worker-only endpoints |
| `WORKER_API_TOKEN_SECRET_PREVIOUS` | Web | Optional previous secret for zero-downtime key rotation |
| `WORKER_CONCURRENCY` | Worker | Parallel jobs per worker container (default `1`) |
| `LLM_PROVIDER_ORDER` | Both | `groq` (default) or `quickml,groq` once QuickML confirmed |
| `LLM_ENDPOINT` / `LLM_API_KEY` / `LLM_MODEL` | Both | Primary cloud LLM (`qwen/qwen3.8-27b` on Groq free tier) |
| `LLM_BATCHED_MODE` | Both | `true` (Option B: 1 LLM call per interview) |
| `LLM_LIVE_FOLLOWUP_ENABLED` | Both | `false` (deterministic dataset follow-ups) |
| `LLM_QUOTA_MAX_DEFERRALS` / `LLM_QUOTA_MAX_DEFERRAL_SECONDS` | Worker | Deferral ceiling (`60` / `7200`s) before Layer-3 fallback |
| `DEEPGRAM_API_KEY` / `DEEPGRAM_MODEL` / `DEEPGRAM_BUDGET_USD` | Worker | Deepgram primary ASR (`$200` credit guard) |
| `ASR_PROVIDER_ORDER` | Worker | `deepgram,faster_whisper` |
| `WHISPER_MODEL_SIZE` | Worker | `base.en` (default until benchmark approves change) |
| `TURN_SERVER_URLS` / `TURN_SHARED_SECRET` / `TURN_CREDENTIAL_TTL_SECONDS` | Web | Ephemeral RFC coturn REST API HMAC credentials |
| `ADZUNA_PUBLISHING_ENABLED` | Both | **`false`** until Adzuna written permission received |
| `ADZUNA_APP_ID` / `ADZUNA_APP_KEY` / `ADZUNA_DAILY_CALL_BUDGET` / `ADZUNA_MAX_QUERIES_PER_RUN` | Worker | Official Adzuna India API (quota-guarded) |
| `METRICS_TOKEN` | Web | Bearer token for Prometheus `/metrics` scraper |
| `SENTRY_DSN` | Both | Optional Sentry DSN (empty = disabled) |
| `MAX_INTERVIEWS_PER_USER_PER_DAY` / `DAILY_INTERVIEW_CAP_ALLOWLIST` | Web | Daily cap (IST midnight reset) & exempt accounts |

## 4. Rollback Steps
- **Token storage regression:** set `AUTH_TOKEN_STORAGE=local` on AppSail (no code deploy needed).
- **Worker issue:** roll back worker container image; queued jobs remain safely persisted in `processing_jobs` and candidates see `"queued, waiting for the processing service"`.
- **LLM quota outage:** jobs defer up to 2h with `"waiting for scoring capacity"`, then automatically fall back to Layer-3 (`scoring_mode="fallback"`).
- **Schema rollback:** `alembic downgrade 0011_llm_usage_and_metrics` (pure DDL index drop for `0012`).
