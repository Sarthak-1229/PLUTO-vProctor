# Dedicated processing worker runbook

## Before rollout

1. Rotate the exposed bootstrap credential in Catalyst, reset the existing administrator login and revoke outstanding sessions. Rotation does not remove past commits. Do not publish the affected history until the owner has reviewed it.
2. Supply secrets in the environment. The backend packaging script excludes local environment files and candidate weights. Use separate web and worker database accounts. Override the staging SQLite default with the shared PostgreSQL database before enabling the external worker.
3. Stop writers for the maintenance window. With the migration account, check the current revision and back up the database. If processing_jobs exists, run the read-only query below. A count above one blocks revision 0010. Resolve duplicate work with the owner before applying changes. Do not remove rows automatically.
4. After an approved migration dry run, apply `alembic upgrade head` and run `alembic check`. The current head is `0010_one_active_market_ingest`. Both hosted processes check it before starting. Run web bootstrap with `AUTO_SEED_DB=true` first and confirm that role_families and questions are populated before starting the worker.
5. For a rollback, stop writers and obtain a fresh backup and row counts. Downgrading 0009 archives sessionless jobs in `alembic_0009_sessionless_jobs` and removes the market tables. Re-upgrading restores those jobs only. Other discarded data, including ASR accounting below 0008, requires separate restoration.

```sql
SELECT COUNT(*) AS active_refreshes
FROM processing_jobs
WHERE kind = 'MARKET_INGEST'
  AND status IN ('QUEUED', 'RUNNING', 'RETRYING');
```

## Market and budget checks

- The worker reads external sources. Keep `ADZUNA_PUBLISHING_ENABLED=false` until the owner confirms existing rights for authenticated listings and derived statistics. Check the [Adzuna terms](https://developer.adzuna.com/docs/terms_of_service) and account limits before enabling. Do not enroll in a paid plan. Set the application ID and key only in the worker environment.
- `MARKET_INGEST_ENABLED=false` pauses automatic scheduling. Admin refresh can still queue work. Inspect `/api/market/status` after an import and `/api/admin/health/detail` for failed runs, freshness and ASR budget alerts. Public market responses can take up to five minutes to reflect a worker import.
- Set the total Deepgram budget and per-minute estimate to match remaining credits at initial deployment and the actual account rate. Keep paid overages disabled. Pending reservations count toward the total even if the worker loses the provider response. Reconcile these against provider usage before any manual adjustments.
- The LLM semaphore limits parallel calls per process. It cannot enforce an organization-wide daily or token quota. Monitor the provider console as well as the web and worker processes.


## Candidate-Facing Fallback Matrix

| Component / Event | Fallback Triggered | Impact on Candidate | Report Badge / UI Notice |
|---|---|---|---|
| **ASR budget ≥ 100% or HTTP 401/402/429/outage** | `deepgram` → self-hosted `faster_whisper` (`base.en` int8) | Slightly higher processing time; offline CPU transcription preserves interview completion | `asr_provider: "faster_whisper"` badge on report & PDF |
| **LLM free-tier 429 / RPM limit** (worker grading) | Bounded retries, optional QuickML and deterministic grading | Candidate sees normal processing progress while worker retries cleanly | `scoring_mode: "mixed"` or `"fallback"` pill + note |
| **Live follow-up > `FOLLOWUP_LLM_TIMEOUT_SEC` (3 s)** | An unused spoken dataset question when concepts are missing | The original answer remains separate | Skip when no eligible question remains |
| **Daily interview cap reached** (non-exempt users) | HTTP `429 daily_interview_limit_reached` | User-readable message showing quota resets at `12:00 AM IST` | Inline banner in screening step |

### No-Paid-Spend Environment Variables
- `ASR_PROVIDER_ORDER=deepgram,faster_whisper`
- `GROQ_WHISPER_ENABLED=false`
- `DEEPGRAM_MODEL=nova-2`
- `DEEPGRAM_PRICE_PER_MIN=0.0043`
- `DEEPGRAM_BUDGET_USD=200.0` (admin health alerts at `50%` & `80%`, auto-switches at `100%`)
- `LLM_MAX_CONCURRENCY=1` (Groq free tier: `10 RPM / 100 RPD / 8,000 TPM / 200,000 TPD` org-wide)
- `FOLLOWUP_LLM_TIMEOUT_SEC=3.0`
- `DAILY_INTERVIEW_CAP_ALLOWLIST=` (comma-separated emails or user IDs exempt from daily cap; `admin`/`super_admin` always exempt)

## 1. Stratus transfers

Recheck the AppSail request and startup limits for the current deployment before rollout.
- **Chosen transfer design:** The external worker fetches recordings via authenticated worker-only streaming endpoints on AppSail using **5 MB HTTP Range (`206 Partial Content`) resumable chunks**, retrying from the last received byte and verifying total byte size + **SHA-256 checksum** (`X-Content-SHA256`) at the end. Derived artifacts (`audio`/`reports`) upload via `PUT /api/worker/artifacts/{sid}/{kind}` with exponential-backoff retry.
  - Per-request cap: `10 MB` (`_MAX_RANGE_RESPONSE_BYTES`) to bound transfer size. Measure latency on the deployed connection.
  - *(Optional alternative for future direct Stratus access: `zcatalyst_sdk.initialize_app(credentials.RefreshTokenCredential(...))` using a Zoho Self-Client OAuth refresh token + ZAID.)*

## 2. Exact Environment Variables

### AppSail Web Tier (never runs inline ML)
| Variable | Required | Value / Notes |
|---|---|---|
| `ENVIRONMENT` | Yes | `production` (or `staging`) |
| `PROCESSING_MODE` | Yes | `worker` (never imports `av`/`cv2`/`mediapipe`/`faster_whisper`) |
| `DATABASE_URL` | Yes | Shared PostgreSQL URI (`?sslmode=require`) |
| `SECRET_KEY` | Yes | User JWT signing secret (**separate** from worker secret!) |
| `WORKER_API_TOKEN_SECRET` | **Yes** | Dedicated 48+ char random secret (**must differ from `SECRET_KEY`**) |
| `WORKER_API_TOKEN_SECRET_PREVIOUS` | Optional | Set temporarily during zero-downtime key rotation |
| `WORKER_TOKEN_TTL_SECONDS` | Optional | Default `1800` (30 min) |
| `WORKER_HEARTBEAT_TIMEOUT_SEC` | Optional | Default `120` (2 min alert threshold) |
| `WORKER_LOCK_TIMEOUT_SEC` | Optional | Default `1200` (20 min stale-lock recovery) |
| `STRATUS_BUCKET` | Yes | `pluto-storage` |

### Worker VM (`4 vCPU / 8 GB RAM / 40 GB SSD`, Mumbai region)
| Variable | Required | Value / Notes |
|---|---|---|
| `ENVIRONMENT` | Yes | `production` |
| `PROCESSING_MODE` | Yes | `worker` |
| `DATABASE_URL` | Yes | Least-privilege `pluto_worker` PostgreSQL URI (`?sslmode=require`) |
| `WORKER_API_BASE_URL` | Yes | `https://<your-prod-appsail-domain>` |
| `WORKER_API_TOKEN_SECRET` | **Yes** | Same dedicated secret as AppSail (**never `SECRET_KEY`**) |
| `WORKER_CONCURRENCY` | Optional | Default **`1`** (tune to `2` after measuring 10-min video RSS in Docker) |
| `WORKER_POLL_INTERVAL_SEC` | Optional | Default `2.0` |
| `WORKER_HEARTBEAT_INTERVAL_SEC` | Optional | Default `30` |
| `WORKER_RANGE_CHUNK_BYTES` | Optional | Default `5242880` (5 MB) |
| `LLM_API_KEY` | For primary cloud generation | Primary credential paired with `LLM_ENDPOINT` |
| `LLM_ENDPOINT` | Yes | `https://api.groq.com/openai/v1` |
| `LLM_MODEL` | Yes | `qwen/qwen3.8-27b` |
| `DEEPGRAM_API_KEY` | For Deepgram | Use the existing credit only |
| `ASR_PROVIDER` | Yes | `auto` |

## 3. Build & Run Worker Image
```bash
# Bakes faster-whisper model + face_landmarker.task into image (zero runtime downloads)
docker build -f backend/Dockerfile.worker -t pluto-worker:latest .

docker run -d --name pluto-worker --restart unless-stopped \
  --memory="6g" --cpus="4" \
  --env-file /etc/pluto/worker.env \
  pluto-worker:latest
```

## 4. Rotating `WORKER_API_TOKEN_SECRET` (Zero Downtime)
1. Generate a new independent worker signing secret in a secure credential manager. Keep both rotation keys distinct from the user signing key.
2. On **AppSail**: set `WORKER_API_TOKEN_SECRET_PREVIOUS` to the **old** secret and `WORKER_API_TOKEN_SECRET` to the **new** secret. Redeploy AppSail (accepts both old and new tokens).
3. On **Worker VM**: update `WORKER_API_TOKEN_SECRET` to the **new** secret and restart `pluto-worker` (gracefully drains / releases lock via `SIGTERM`).
4. Once `processing_jobs` shows no in-flight requests using old tokens (wait `>= WORKER_TOKEN_TTL_SECONDS`), **remove** `WORKER_API_TOKEN_SECRET_PREVIOUS` from AppSail and redeploy.

## 5. Proposed least-privilege PostgreSQL worker grants

Validate on a PostgreSQL 16 clone before granting access in production.
```sql
CREATE ROLE pluto_worker WITH LOGIN PASSWORD '<STRONG_UNIQUE_PASSWORD>';
GRANT CONNECT ON DATABASE pluto_db TO pluto_worker;
GRANT USAGE ON SCHEMA public TO pluto_worker;

GRANT SELECT ON TABLE alembic_version, jobs, questions, companies, role_families TO pluto_worker;
GRANT SELECT, INSERT, UPDATE ON TABLE asr_usage_logs, ingestion_runs, job_postings TO pluto_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE role_market_stats TO pluto_worker;
GRANT SELECT, INSERT, UPDATE ON TABLE processing_jobs, worker_heartbeats TO pluto_worker;
GRANT SELECT, UPDATE ON TABLE sessions, session_questions TO pluto_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE proctoring_events, reports TO pluto_worker;
GRANT USAGE, SELECT ON SEQUENCE proctoring_events_id_seq, reports_id_seq TO pluto_worker;
```
No `CREATE`/`ALTER`/`DROP`/`TRUNCATE`/`SUPERUSER`, and **zero** access to `users`, `refresh_tokens`, or `one_time_tokens`.

## 6. What the User & Admin See When the Worker Is Down
- **Recording is safe:** Upload completes to Stratus and the job row persists in `processing_jobs` (`status='QUEUED'`).
- **Candidate UI (`ProcessingStep.jsx`):** `GET /api/analysis/{sid}/status` returns `state: "delayed"` with message **`"queued, waiting for the processing service"`**. The UI replaces the spinner with an **amber clock card** telling the candidate their recording is safely saved and analysis will start automatically when the worker checks in.
- **No inline fallback on AppSail:** `PROCESSING_MODE=worker` / `ENVIRONMENT=production` never runs analysis inline (avoids OOM / missing-library crashes).
- **Admin health (`GET /api/admin/health/detail`):** reports `worker_alive: false`, `oldest_queued_job_age`, and **`worker_alert: "jobs waiting but no heartbeat for 2 min"`**.
- **Automatic recovery:** As soon as the worker restarts and posts its heartbeat, queued jobs drain automatically without manual intervention.

## 7. Disk & Finalize Requirement Note
During `POST /api/interview/{sid}/recording/finalize`, `/tmp` temporarily stages the assembled recording before uploading to Stratus and deleting temp parts. Keep `/tmp` free space **>= final recording size** (guarded by `check_free_disk_for_upload()`, capped at `200 MB`).
