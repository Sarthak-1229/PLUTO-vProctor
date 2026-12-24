# 02 — Hardening Tasks (P0–P5, P7)

Each task has an ID, what to do, and an acceptance check. Finding IDs refer to `01_AUDIT_FINDINGS.md`.

## A. P0 — Security cleanup and baseline
- **A1 (S-1, S-2).** Inspect `backend/app/pluto.db`. Purge from git history if it has real data. Add `*.db`, `.env*` (except `*.example`) to `.gitignore`. Run `gitleaks detect --log-opts="--all"`. Rotate all keys. *Accept:* gitleaks clean; `git ls-files | grep -E "\.db$|\.env"` shows only `*.example`.
- **A2 (S-3).** Create a Catalyst **Production** environment. Split `catalyst.json` env into `staging` and `production` blocks. Remove localhost from production CORS. Admin bootstrap password only from secret, forced change on first login. *Accept:* `GET /api/auth/config` on prod shows `demo_credentials_enabled:false`; CORS preflight from `http://localhost:5173` is rejected on prod.
- **A3.** Baseline: write `loadtest/` (k6 or Locust) with the scenarios in §G and run against the current deployment **before** changing anything. Save results in `docs/loadtest/baseline.md`. *Accept:* numbers recorded, so improvements are provable.

## B. P1 — Database
- **B1 (D-1).** Provision managed PostgreSQL in the same region as users (Mumbai). Options: AWS RDS, Aiven, Neon, Supabase. Verify AppSail can reach it outbound and measure round-trip latency (target < 15 ms). Set `DATABASE_URL`, `pool_size=10`, `max_overflow=10`, `pool_pre_ping=True`, `pool_recycle=1800`.
- **B2.** Run `alembic upgrade head`. Write a one-off script `scripts/migrate_sqlite_to_postgres.py` that copies existing users, resumes, sessions, reports, preserving IDs. Dry-run on a copy first; compare row counts per table. *Accept:* counts match; a migrated user can log in; an old report opens with its video timeline.
- **B3.** Remove cold-start SQLite restore and `Step 0` bundled-DB copy from `run.py` when `DATABASE_URL` is Postgres. Keep the snapshot code behind a flag as a backup only.
- **B4.** Nightly `pg_dump` to Stratus plus provider point-in-time recovery. *Accept:* restore drill completed once, timed, documented.
- **B5.** Add indexes after checking real query plans (`EXPLAIN ANALYZE`): `sessions(user_id, created_at)`, `session_questions(session_id)`, `proctoring_events(session_id, t_start)`, `reports(session_id)`, `external_job_postings(is_active, role_family_id)`.
- **B6.** Mirror to Zoho Data Store (`PlutoUsers`) is now redundant. Keep it only if you rely on it for recovery, otherwise remove it to cut write latency and failure modes.

## C. P2 — Upload and storage
- **C1 (U-1).** Rewrite `upload_recording`: `async for chunk in file.stream()` pattern (read 1 MB at a time) into `tempfile.NamedTemporaryFile`, validate magic bytes on the first chunk, enforce the cap while streaming (abort at limit, delete temp), then upload to Stratus from the file handle. Delete the temp file in `finally`. Do the same for resume uploads.
- **C2 (U-2).** Client: chunked upload (5 MB parts, `PUT /api/interview/{sid}/recording/parts/{n}`, then `POST …/finalize`), retry per part with backoff, progress bar. Server stores parts in Stratus and assembles on the worker.
- **C3.** Free-disk guard: refuse new uploads with a clear 503 and message if `/tmp` free space < 2× cap.
- **C4.** Retention job: delete recordings after N days (config, default 30) and honour candidate deletion requests across Postgres + Stratus. *Accept:* after `DELETE /api/interview/{sid}` no object remains under the session prefix.
- *Accept (C overall):* upload a 150 MB file while 9 others upload; app RSS stays under 1 GB; no 5xx.

## D. P3 — Durable processing
- **D1 (P-2).** Create table `processing_jobs(id, session_id, kind, status, attempts, max_attempts, run_after, locked_by, locked_at, last_error, created_at, updated_at)`. Worker claims with `FOR UPDATE SKIP LOCKED`. Retries with exponential backoff. Dead-letter status `FAILED` with the error shown to the admin.
- **D2.** Startup reconciler: any session in `RECORDED` with no active job → enqueue. Any job `RUNNING` with `locked_at` older than a timeout (e.g. 20 min) → release.
- **D3 (P-1, P-3).** Separate worker service (Docker image from `backend/Dockerfile`, which already installs ffmpeg/OpenCV) on a paid VM/container with ≥ 4 vCPU / 8 GB. It runs the video + audio pipelines and writes events/reports to Postgres and Stratus. The AppSail app only enqueues and serves. *Accept:* `python -c "import av, cv2, mediapipe, sklearn, faster_whisper"` passes in the worker image; a golden recording (`backend/tests/fixtures`) produces the expected events (use `evaluate_fixtures.py --gate-check` as the gate).
- **D4.** Status API returns `{state, stage, percent, eta_seconds, error}`. UI shows a real error with **Retry analysis**, and stops polling after a terminal state. Poll interval 1.5 s with backoff to 5 s.
- **D5.** Concurrency control: worker processes N jobs at once where N is set from measured memory per job (measure; do not guess).
- *Accept:* kill the worker mid-job → job is re-claimed and completes; kill the web app mid-upload → client resumes from the last good part.

## E. P4 — LLM and ASR resilience
- **E1 (L-1).** On startup and in `/api/admin/health/detail`: list models from the configured endpoint; report `llm_ok`, `asr_ok`, `embedding_backend`, `fallback_rate_last_1h`. Fail readiness if the configured model is not available.
- **E2 (P-4).** Take `_GPU_LOCK` only when provider is local Ollama. Add `asyncio.Semaphore(LLM_MAX_CONCURRENCY)` for cloud (default 8, tune to your plan's limits).
- **E3 (L-2).** Retry on 429/5xx: 3 attempts, exponential backoff with jitter, honour `Retry-After`. Circuit breaker. Per-request timeout from config. Keep Layer-3 fallback, but mark every report with `scoring_mode: llm|fallback` and show the candidate a small note when the fallback was used, so scores aren't silently different.
- **E4.** Upgrade to paid tiers for LLM and ASR. Put monthly spend alerts and a daily cost cap in the provider dashboards. Add a per-user daily interview cap (config) to stop abuse.
- **E5 (L-3).** Ship MiniLM through `onnxruntime` on the worker so cloud grading matches the local 96.0% R@5 retrieval quality. *Accept:* `scripts/evaluate_retrieval.py --backend onnx` within 1 point of the torch result.

## F. P5 — Realtime and frontend
- **F1 (R-2).** Add TURN credentials (generate short-lived credentials server-side; never ship static TURN secrets to the browser). Test from a phone hotspot and a corporate network.
- **F2 (R-1).** Convert DB-touching `async def` handlers to `def` or async SQLAlchemy. Pin AppSail to one instance for WebSockets, or add Redis pub/sub. Add heartbeat/ping every 20 s and auto-reconnect with state resync via the room snapshot endpoint.
- **F3 (R-3).** Self-host MediaPipe WASM and the model; update CSP.
- **F4 (R-4).** Feature-detect `SpeechRecognition`; degrade gracefully.
- **F5.** Frontend resilience: global fetch wrapper with timeout, retry on idempotent GETs, offline banner, error boundary around each route, consistent loading/empty/error states. Persist interview progress so a refresh does not lose the session (the FSM already stores state in `sessionStorage`; verify it covers a reload during `ASKING`).
- **F6 (R-5).** Playwright E2E with fake camera/mic: register → profile resume → role select → screening → system check → calibration → 2 questions → upload → report → PDF download. Run in CI.
- **F7.** Accessibility and mobile: confirm the unsupported-browser banner blocks mobile interviews cleanly; keyboard navigation on forms.

## G. P7 — Observability, load test, go-live

**Observability**
- Sentry (backend + frontend) with release tags; structured JSON logs with `X-Request-ID`; `/metrics` (Prometheus) or provider equivalent: request latency, queue depth, job duration, fallback counters, LLM/ASR error rates, job-ingestion success per source.
- Uptime monitor on `/api/ready` from at least two regions; alert to email/WhatsApp/Slack on 2 consecutive failures; alert on queue depth > 20 or oldest job age > 10 min.

**Load-test scenarios** (`loadtest/`)
1. *Browse:* 50 users: login, list roles, open recommendations, open live jobs.
2. *Interview:* 10 users: start session, 8 answer submissions, upload 100 MB recording, poll status, fetch report.
3. *Spike:* 0 → 100 users in 60 s on browse endpoints.
4. *Soak:* 20 users for 60 min; watch memory growth, DB connections, queue depth.
5. *Chaos:* restart web, restart worker, block LLM provider, block ASR provider, block each jobs API → system degrades visibly but never hangs.

**Go-live checklist**
- [ ] Production Catalyst environment, custom domain, TLS, HSTS
- [ ] Postgres with backups and a tested restore
- [ ] Worker running; `import` check passes; golden fixture passes
- [ ] Secrets rotated; gitleaks clean; admin password changed
- [ ] LLM model verified via `/models`; paid tiers active; cost alerts set
- [ ] TURN verified from two different networks
- [ ] Load tests pass the master-prompt gates; results committed to `docs/loadtest/`
- [ ] Runbook updated: how to retry a stuck job, rotate a key, restore the DB, roll back a release
- [ ] A staged soft launch (e.g. 20 real users) before wide release
