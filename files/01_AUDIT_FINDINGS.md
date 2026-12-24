# 01 — Audit Findings

**Scope of this audit.** I cloned the repo at commit `8145319` and read the deploy config (`catalyst.json`, `backend/app-config.json`, `requirements-hosted.txt`, `run.py`), `config.py`, `job_queue.py`, `external_jobs_service.py`, `routers/interview.py`, `routers/jobs.py`, parts of `security_service.py`, `llm_client.py`, `connection_manager.py`, `admin_rooms.py`, `jobs.json`, plus your three documents. I did **not** run the app or the tests, and I did **not** read the frontend source. Antigravity must complete the checklist in `02` §G for everything not marked VERIFIED.

Status: **VERIFIED** = seen in code. **TO-VERIFY** = strong suspicion, needs a live check.
Severity: **CRITICAL** (outage/data loss/security), **HIGH** (user-visible failure under load), **MEDIUM**, **LOW**.

---

## A. Security

| ID | Sev | Status | Finding | Fix |
|---|---|---|---|---|
| S-1 | CRITICAL | CONFIRMED (nuance) | `backend/app/pluto.db` (1.68 MB, 23 tables) is tracked in git, and `run.py` L51-60 copies it to `/tmp/pluto.db` on cold start. **Step 2 check:** `users` has 3 rows only, ALL `@pluto.proctor` (2 `candidate`, 1 `super_admin`) — no external user emails. Still CRITICAL: `bootstrap.py` L433-482 holds hardcoded dev passwords (`[REDACTED - rotated]`, `[REDACTED - rotated]`) and `alembic_version` is behind head (`0003`). | Confirm prod accounts don't use dev passwords; purge `*.db` from history (with approval), add `*.db` to `.gitignore`, replace with schema-only bootstrap. |
| S-2 | HIGH | CONFIRMED (needs rotation) | SRS notes Groq/Deepgram keys shared in chat logs. `git grep` found 0 live key matches in tracked files; no `.env` in `git log --all`. `gitleaks` is **not installed** here. | Rotate every key now (Groq, Deepgram, QuickML, AssemblyAI, SMTP, JWT `SECRET_KEY`). Install and run `gitleaks detect` on full history. |
| S-3 | MEDIUM | CONFIRMED | `catalyst.json` (L12, L20, L34) & `backend/app-config.json` (L8, L16, L28) set `ENVIRONMENT: staging`, default admin email `admin@pluto.proctor`, and `localhost` origins in CORS on the live app. | Use a separate Catalyst **Production** environment. Production CORS = production origins only. Admin email/password come from secrets, and force password change on first login. |
| S-4 | MEDIUM | CONFIRMED | Rate limiter is an in-memory `defaultdict(deque)` (`security_service.py` L30-31). Resets on restart and is per-instance. | Move to Redis (or Postgres) backed limiter. Rate-limit by IP *and* account on login/OTP/forgot-password. |
| S-5 | LOW | CONFIRMED | Dev domain `*.development.catalystappsail.in` is the public URL (`catalyst.json` L19). | Custom domain + production environment + HSTS preload after verifying. |

## B. Data & persistence

| ID | Sev | Status | Finding | Fix |
|---|---|---|---|---|
| D-1 | CRITICAL | CONFIRMED | Production DB is SQLite at `/tmp/pluto.db`, synced to Zoho storage by a debounced snapshot after writes (`main.py` L122-129). Container restart/crash inside the debounce window loses recent writes. Single-writer SQLite serializes writes. | Managed PostgreSQL (see `02` §B). Keep snapshot only as DR backup, not source of truth. |
| D-2 | HIGH | CONFIRMED (worse) | `storage_service.py` L297-310 (`save_file`) writes to `/tmp/pluto_storage` (512 MB disk) AND uploads to Stratus, but **never deletes the local temp copy**. Disk fills up permanently. | Stream to Stratus and delete local temp file immediately after upload (see §C). |
| D-3 | MEDIUM | CONFIRMED | Docs disagree. **Verified ground truth:** `models.py` = **23 tables**, `jobs.json` = **18 jobs / 6 companies**, `questions.json` = **1,799**, `skills_taxonomy.json` = **30**, pytest = **245 passed / 2 failed / 1 skipped**, frontend = **21 passed**. `ARCHITECTURE.md` / `DATABASE_SCHEMA.md` / `INDEX.md` still say 22 tables / 12 jobs. | Regenerate one doc from code. Treat `models.py` as truth. |
| D-4 | MEDIUM | CONFIRMED | `external_job_postings` rows are upserted with `is_active = True` (`external_jobs_service.py` L301/L322) and never deactivated or deleted. Closed jobs stay forever. | `is_active` + `last_seen_at`; expire after 2 missed refreshes or 30 days (see `03`). |

## C. Upload / memory

| ID | Sev | Status | Finding | Fix |
|---|---|---|---|---|
| U-1 | CRITICAL | CONFIRMED | `upload_recording` (`routers/interview.py` L277-300) does `content = await file.read()` (cap 500 MB) into RAM, then `storage_service.save_file(..., content)` copies again. Exceeds 512 MB disk and OOM-kills 2 GB instance under concurrent uploads. | Stream in 1 MB chunks to temp file, check magic bytes on first chunk, cap at 150 MB, stream to Stratus & delete temp. Prefer signed-URL direct upload if Stratus supports it. |
| U-2 | HIGH | CONFIRMED (code) | Zero chunked/resumable upload, `AbortController`, or retry/backoff on recording upload (`App.jsx` L496, `LiveInterviewRoom.jsx` L126 send a single `POST` blob). Live 30s timeout not stress-tested (read-only). | Chunked/resumable upload (5 MB parts + finalize) and client retry with backoff. |

## D. Processing pipeline

| ID | Sev | Status | Finding | Fix |
|---|---|---|---|---|
| P-1 | CRITICAL | CONFIRMED | `backend/catalyst_libs/` (123 entries) is **missing** `av`, `cv2`/`opencv`, `mediapipe`, `sklearn`, `faster_whisper`, `ctranslate2`, `torch`, `sentence_transformers`, `onnxruntime`, `psycopg`/`psycopg2`, `redis`. `audio_pipeline.py` L15 does `import av` at top. Server-side proctoring cannot run on AppSail. Also add `psycopg2`/`psycopg` before P1. | Move heavy processing to a dedicated worker (see P-2/P-3). Bundle `psycopg` for AppSail P1. |
| P-2 | CRITICAL | CONFIRMED | `JobQueue` (`job_queue.py` L64-65) is in-memory (`self._jobs`, `asyncio.Queue`). Docstring falsely claims Redis fallback. Also `analysis_service.py` L18 `_analysis_status` is in-memory. Restart loses queued jobs. | Durable Postgres `jobs` table with `SELECT … FOR UPDATE SKIP LOCKED` or Redis/RQ. Re-enqueue stale `RECORDED` sessions on boot; add Retry button. |
| P-3 | HIGH | CONFIRMED | Single 2 GB / CPU-only AppSail container (`catalyst.json` L9, `backend/app-config.json` L5). | Separate worker, 4 vCPU / 8 GB, Mumbai region (`ap-south-1` or equivalent). |
| P-4 | MEDIUM | PARTIALLY WRONG / NUANCED | In `llm_client.py`, Layer 1 cloud calls (`_try_quickml_async` L160, `_try_quickml_sync` L206) run **outside** `_GPU_LOCK`/`_THREAD_GPU_LOCK`, so healthy cloud calls are concurrent. **Real bugs:** on cloud error it falls through to Layer 2 Ollama under `_GPU_LOCK` (L266/L314, 45s timeout + retry), AND `job_queue.py` L200 holds synchronous `threading.Lock()` across an `await` unconditionally! | Bypass Layer 2 Ollama entirely when in cloud mode. Replace `threading.Lock()` across `await` with `asyncio.Lock()` (local GPU mode only). |

## E. LLM / ASR

| ID | Sev | Status | Finding | Fix |
|---|---|---|---|---|
| L-1 | HIGH | DISPROVED (model valid) / Gap confirmed | Live `GET https://api.groq.com/openai/v1/models` returned **HTTP 200** with **`qwen/qwen3.8-27b`** and **`whisper-large-v3-turbo`** active. **Gap confirmed:** no startup `/models` check or `/api/admin/health/detail` endpoint yet. | Add startup `/models` validation and expose model/health status in `/api/admin/health/detail`. |
| L-2 | HIGH | CONFIRMED | `llm_client.py` has zero global semaphore, zero cloud 429/5xx retry/backoff, zero circuit breaker, and zero fallback metrics (only `print()`). | Paid tiers, global concurrency semaphore, exponential backoff with jitter, circuit breaker (open after 5 failures/60 s), fallback-rate metric. |
| L-3 | MEDIUM | CONFIRMED | `answer_eval_service.py` L103-112 falls back to TF-IDF when `sentence_transformers` is absent (no `torch`/`onnxruntime` in `catalyst_libs/`). `docs/EVALUATION_SUMMARY.md` L92/L94 confirms Recall@5 drops from **96.0% (MiniLM)** to **80.5% (TF-IDF)**. | Run MiniLM via `onnxruntime` or an embedding service on the worker so cloud and local grading match. |

## F. Realtime & frontend

| ID | Sev | Status | Finding | Fix |
|---|---|---|---|---|
| R-1 | HIGH | CONFIRMED (line note) | `ConnectionManager` (`connection_manager.py` L18) is process-local. In `admin_rooms.py`, **note:** L137 (`generate_invite_endpoint`) is plain `def` (OK), while **L261 (`cancel_room_endpoint`) IS `async def`**, and 7 other `async def` endpoints (`start`..`end`, L152–L232) run sync SQLAlchemy on the event loop. | Keep AppSail at 1 instance for WebSockets or use Redis pub/sub. Convert DB-touching handlers to plain `def` or async SQLAlchemy. |
| R-2 | HIGH | CONFIRMED (config) | `transport_adapter.py` supports TURN env vars, but `config.py` L117-120 defaults to STUN-only (`TURN_SERVER_URLS = []`) and deploy configs set none. | Add a paid TURN service (Twilio, Cloudflare, Metered, or self-hosted coturn). |
| R-3 | MEDIUM | CONFIRMED (unpinned `@latest`) | `frontend/src/utils/liveGazeDetector.js` L157 loads `https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@latest/wasm` (unpinned!). `errors.py` L35/L39 whitelists `cdn.jsdelivr.net` in CSP. | Self-host pinned WASM under `frontend/public/wasm/` and tighten CSP. |
| R-4 | MEDIUM | CONFIRMED | `InterviewRoom.jsx` L289-290 silently returns when `SpeechRecognition` is unavailable; no Safari/Firefox banner shown. | Detect support; on Safari/Firefox disable live preview, rely on server ASR, and show a clear banner. |
| R-5 | MEDIUM | CONFIRMED | Zero Playwright/Cypress/E2E browser tests anywhere in repo. | Add Playwright suite with fake media devices covering login → screening → interview → report. |

## G. Live jobs (current feature)

| ID | Sev | Status | Finding | Fix |
|---|---|---|---|---|
| J-1 | HIGH | CONFIRMED | `GET /api/jobs/live` (`routers/jobs.py` L150) is sync and triggers `refresh_external_jobs` inline (`external_jobs_service.py` L394-395) across 4 sequential APIs × 8s timeout (~32s > 30s gateway limit). | Background scheduler only. User requests read from DB. |
| J-2 | HIGH | CONFIRMED | Sources are Arbeitnow, Remotive, Jobicy, The Muse only; `openings_count` is always `None`; no India-specific API sources. | Add India-capable official/licensed sources (`03`). |
| J-3 | HIGH | CONFIRMED | `_map_to_local_job_id` (`external_jobs_service.py` L76, L100, L106) starts `best_score = -1.0`, tests `"ml" in title_low` (matches `html`/`xml`), and falls back to `local_jobs[0].id`. | Token-based matching with minimum score, else `unmapped`. Unit-test with `03` §6 cases. |
| J-4 | MEDIUM | CONFIRMED | `backend/app/data/jobs.json` has 18 invented roles across 6 fictional companies (Aetheria, CyberNova, OmniStack, QuantumByte, Synapse, Vanguard). | Replace with real role families (`03`). |

---

## I. New Backend Findings (Step 2)

| ID | Sev | Status | Finding | Fix |
|---|---|---|---|---|
| BE-1 | HIGH | CONFIRMED | `external_job_postings` has **no Alembic migration** — causes both failures in `backend/tests/test_migrations.py`. Also revision `0004` is already taken by `0004_phase3_rooms_signaling.py` (spec calls new migration `0004_real_jobs`). | Add Alembic migration `0005_*` with downgrade covering `external_job_postings` + 5 indexes (and P6 fields). |
| BE-2 | HIGH | CONFIRMED | `job_queue.py` L200 holds synchronous `threading.Lock()` (`_GPU_LOCK`) across `await analysis_service.run_analysis()`, risking event-loop blocking/deadlock with concurrent workers. | Replace with `asyncio.Lock()` (or move off-loop) and scope strictly to local GPU mode. |
| BE-3 | MEDIUM | CONFIRMED | `POST /api/jobs/live/refresh` (`routers/jobs.py` L175) has no auth/admin guard or rate limit — any caller can trigger 4 outbound HTTP fetches. | Require `admin`/`super_admin` (or internal scheduler secret) + rate-limit. |
| BE-4 | MEDIUM | CONFIRMED | `answer_eval_service.py` L210 calls `self.bm25.score(question, 0)`, always scoring training doc index `0` instead of the question's reference answer. | Score against the matching reference answer text (or question-answer pair doc index). |

## J. New Frontend Findings (Step 2)

| ID | Sev | Status | Finding | Fix |
|---|---|---|---|---|
| FE-1 | HIGH | CONFIRMED | `ProcessingStep.jsx` has no `FAILED` terminal state, timeout notice, or "Retry analysis" button. `App.jsx` L522-554 stops polling only on >6 HTTP errors and falls through to `loadFinalReport()` even if analysis failed. | Render explicit `FAILED` / `STALE` states + Retry button calling `POST /api/analysis/{id}/run`. |
| FE-2 | HIGH | CONFIRMED | `LiveInterviewRoom.jsx` L366-369 (`ws.onclose`) only sets `'Signaling disconnected'` — zero auto-reconnect, backoff, or snapshot resync. | Add bounded exponential-backoff WS reconnect and snapshot resync on reopen. |
| FE-3 | HIGH | CONFIRMED | `App.jsx` L496 & `LiveInterviewRoom.jsx` L126 send the full WebM blob in one request with no progress bar, timeout, or retry; `App.jsx` L496 doesn't check `res.ok` before launching `/analysis/{id}/run`. | Implement chunked/resumable upload with progress, retry, and strict `res.ok` checking. |
| FE-4 | MEDIUM | CONFIRMED | `authClient.js` L72-97 has no `AbortController` timeout, transient 5xx/network retry, or offline handling. | Add configurable request timeouts, idempotent GET retry, and offline banner. |
| FE-5 | MEDIUM | CONFIRMED | `authClient.js` L8-23 persists JWT access token in `localStorage` (`pluto_access_token`), expanding XSS blast radius alongside the HttpOnly refresh cookie. | Keep access token in memory only; rely on HttpOnly refresh cookie + CSRF on reload. |
| FE-6 | MEDIUM | CONFIRMED | `BrowserSupportBanner.jsx` is dismissible only and does not block mobile or unsupported browsers; `hasAudioCtx` (L13) is unused. | Gate unsupported browsers from starting camera/recording steps; clean up unused check. |
| FE-7 | MEDIUM | CONFIRMED | `ReportView.jsx` (and backend report payload) expose no `scoring_mode` (`llm` vs `fallback`) or `asr_provider` badge. | Emit and display `scoring_mode` and `asr_provider` transparently in report UI & PDF. |
| FE-8 | MEDIUM | CONFIRMED | `frontend/nginx.conf` omits `Content-Security-Policy`, `Strict-Transport-Security`, and `Permissions-Policy` (only backend `errors.py` middleware sets them). | Mirror security headers in `nginx.conf` for Docker/Nginx deployments. |
| FE-9 | LOW | CONFIRMED | `App.jsx` L253-259 restores only `'interview'`/`'report'` on reload (not `'processing'`/`'screening'`); `WaitingRoom.jsx` L21 polls `/snapshot` every 2s with silent catch; single global `ErrorBoundary` (`App.jsx` L617). | Restore `'processing'` step, surface lobby poll errors after N failures, add per-route error boundaries. |

## H. What is already good (keep it)
Argon2id + JWT + CSRF + token_version revocation, RBAC and ownership checks, magic-byte upload checks, hashed room codes, WebSocket frame cap, strict CSP/HSTS, deterministic fallbacks, Alembic present, held-out evaluation methodology, and a real test suite. The upgrade is mostly infrastructure, durability, and data, not a rewrite.
