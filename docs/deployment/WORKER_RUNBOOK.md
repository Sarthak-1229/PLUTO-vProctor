# Dedicated Processing Worker Runbook (P3)

## 1. Confirmed Stratus Access Decision (Amendment 1)
- **Finding from official Zoho Catalyst docs:** Catalyst Stratus does **not** expose S3-compatible Access Key / Secret Key endpoints for external clients (S3 keys are only for importing into Stratus).
- **Chosen architecture:** The external worker fetches recordings and uploads artifacts via **authenticated worker-only streaming endpoints on AppSail**:
  - `GET /api/worker/recordings/{sid}`
  - `PUT /api/worker/artifacts/{sid}/{kind}` (`audio` | `reports`)
  - Protected by short-lived HMAC-SHA256 `X-Worker-Token` scoped strictly to a single `(job_id, session_id)` (no long-lived Zoho OAuth refresh token ever lives on the worker VM).
- *(Alternative if you ever want direct Stratus access: `zcatalyst_sdk.initialize_app(credentials.RefreshTokenCredential(...))` with a Zoho Self-Client OAuth refresh token + ZAID.)*

## 2. Build & Run Worker Image (Linux VM — Mumbai `ap-south-1` recommended)
- **Recommended VM size:** **4 vCPU / 8 GB RAM / 40 GB SSD** (CPU-only; no GPU needed).
- **Build (bakes `faster-whisper` model + `face_landmarker.task` into the image — zero runtime downloads):**
  ```bash
  docker build -f backend/Dockerfile.worker -t pluto-worker:latest .
  ```
- **Run:**
  ```bash
  docker run -d --name pluto-worker --restart unless-stopped \
    --memory="6g" --cpus="4" \
    -e ENVIRONMENT=production \
    -e PROCESSING_MODE=worker \
    -e DATABASE_URL="postgresql://pluto_worker:<PASSWORD>@<PG_HOST>:5432/<DB>?sslmode=require" \
    -e WORKER_API_BASE_URL="https://<your-prod-appsail-domain>" \
    -e WORKER_API_TOKEN_SECRET="<SAME_SECRET_AS_APPSAIL>" \
    -e WORKER_CONCURRENCY=1 \
    -e GROQ_API_KEY="<ROTATED_KEY>" \
    -e LLM_ENDPOINT="https://api.groq.com/openai/v1" \
    -e LLM_MODEL="qwen/qwen3.8-27b" \
    -e DEEPGRAM_API_KEY="<ROTATED_KEY>" \
    -e ASR_PROVIDER="auto" \
    pluto-worker:latest
  ```

## 3. Least-Privilege PostgreSQL Worker User (Amendment 7)
Create a dedicated database role for the worker — **no DDL (`CREATE`/`ALTER`/`DROP`), no `TRUNCATE`, no `SUPERUSER`, and no access to `users`, `refresh_tokens`, or `one_time_tokens`**:
```sql
CREATE ROLE pluto_worker WITH LOGIN PASSWORD '<STRONG_UNIQUE_PASSWORD>';
GRANT CONNECT ON DATABASE pluto_db TO pluto_worker;
GRANT USAGE ON SCHEMA public TO pluto_worker;

-- Read-only catalog/context tables
GRANT SELECT ON TABLE jobs, questions, companies TO pluto_worker;

-- Queue, heartbeat, and session analysis tables
GRANT SELECT, INSERT, UPDATE ON TABLE processing_jobs, worker_heartbeats TO pluto_worker;
GRANT SELECT, UPDATE ON TABLE sessions, session_questions TO pluto_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE proctoring_events, reports TO pluto_worker;
GRANT USAGE, SELECT ON SEQUENCE proctoring_events_id_seq, reports_id_seq TO pluto_worker;
```

## 4. Environment Variables (AppSail Web Tier)
Set on AppSail so it **never** attempts inline processing or heavy ML imports:
- `PROCESSING_MODE=worker`
- `WORKER_API_TOKEN_SECRET=<SAME_SECRET_AS_WORKER>`
- `WORKER_HEARTBEAT_TIMEOUT_SEC=120`
- `WORKER_LOCK_TIMEOUT_SEC=1200`

## 5. Disk & Finalize Requirement Note
During chunked recording `POST /api/interview/{sid}/recording/finalize`, `/tmp` temporarily stages the assembled recording before uploading to Stratus and deleting temp parts. Keep `/tmp` free space **>= final recording size** (guarded automatically by `check_free_disk_for_upload()`, capped at `200 MB`).
