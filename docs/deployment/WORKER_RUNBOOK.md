# Dedicated Processing Worker Runbook (P3)

## 1. Confirmed Platform Limits & Stratus Decision
- **Zoho Catalyst Stratus external access:** Stratus does **not** expose S3-compatible Access Key / Secret Key endpoints for external clients (S3 keys are only for importing into Stratus).
- **Zoho Catalyst AppSail HTTP timeout:** Official docs specify a strict **30-second execution limit per HTTP request** (and a 10-second port-bind deadline at startup).
- **Chosen transfer design:** The external worker fetches recordings via authenticated worker-only streaming endpoints on AppSail using **5 MB HTTP Range (`206 Partial Content`) resumable chunks**, retrying from the last received byte and verifying total byte size + **SHA-256 checksum** (`X-Content-SHA256`) at the end. Derived artifacts (`audio`/`reports`) upload via `PUT /api/worker/artifacts/{sid}/{kind}` with exponential-backoff retry.
  - Per-request cap: `10 MB` (`_MAX_RANGE_RESPONSE_BYTES`) so every AppSail call completes well under 30 s.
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
| `GROQ_API_KEY` / `LLM_API_KEY` | Yes | Rotated LLM API key |
| `LLM_ENDPOINT` | Yes | `https://api.groq.com/openai/v1` |
| `LLM_MODEL` | Yes | `qwen/qwen3.8-27b` |
| `DEEPGRAM_API_KEY` | Yes | Rotated Deepgram key |
| `ASR_PROVIDER` | Yes | `auto` (or `deepgram` / `groq`) |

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
1. Generate a new 48-byte secret (`python -c "import secrets; print(secrets.token_urlsafe(48))"`).
2. On **AppSail**: set `WORKER_API_TOKEN_SECRET_PREVIOUS` to the **old** secret and `WORKER_API_TOKEN_SECRET` to the **new** secret. Redeploy AppSail (accepts both old and new tokens).
3. On **Worker VM**: update `WORKER_API_TOKEN_SECRET` to the **new** secret and restart `pluto-worker` (gracefully drains / releases lock via `SIGTERM`).
4. Once `processing_jobs` shows no in-flight requests using old tokens (wait `>= WORKER_TOKEN_TTL_SECONDS`), **remove** `WORKER_API_TOKEN_SECRET_PREVIOUS` from AppSail and redeploy.

## 5. Least-Privilege PostgreSQL Worker User
```sql
CREATE ROLE pluto_worker WITH LOGIN PASSWORD '<STRONG_UNIQUE_PASSWORD>';
GRANT CONNECT ON DATABASE pluto_db TO pluto_worker;
GRANT USAGE ON SCHEMA public TO pluto_worker;

GRANT SELECT ON TABLE jobs, questions, companies TO pluto_worker;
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
