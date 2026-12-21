# PostgreSQL Cutover, Backup & Restore Runbook (P1)

## 1. Exact Catalyst Environment Variables to Set
Set these in **Catalyst Console → AppSail → Environment Variables** (or local git-ignored `backend/.env.appsail`). **Never commit or paste secret values in chat.**

| Variable | Required | Example / Notes |
|---|---|---|
| `ENVIRONMENT` | Yes | `production` (or `staging`) |
| `DEBUG` | Yes | `false` |
| `DATABASE_URL` | Yes | `postgresql://<user>:<password>@<host>:5432/<db>?sslmode=require` (Mumbai region) |
| `SECRET_KEY` | Yes | Rotated random 48+ char secret |
| `BOOTSTRAP_ADMIN_EMAIL` | Yes (first boot) | Your real admin email |
| `BOOTSTRAP_ADMIN_PASSWORD` | Yes (first boot) | Strong secret; forces password change on first login |
| `CORS_ORIGINS` | Yes | JSON list of production origins only (no `localhost`!) |
| `APP_PUBLIC_URL` | Yes | `https://<your-prod-domain>` |
| `STRATUS_BUCKET` | Yes | `pluto-storage` |
| `GROQ_API_KEY` / `LLM_API_KEY` | Yes | Rotated LLM API key |
| `LLM_ENDPOINT` | Yes | `https://api.groq.com/openai/v1` |
| `LLM_MODEL` | Yes | `qwen/qwen3.8-27b` |
| `DEEPGRAM_API_KEY` | Yes | Rotated Deepgram key (for cloud ASR) |
| `ASR_PROVIDER` | Yes | `auto` (or `deepgram` / `groq`) |
| `DB_POOL_SIZE` | Optional | Default `10` |
| `DB_MAX_OVERFLOW` | Optional | Default `10` |
| `DB_POOL_RECYCLE` | Optional | Default `1800` |
| `ENABLE_SQLITE_STRATUS_SYNC` | Optional | Auto-disabled on PostgreSQL |
| `ENABLE_DATASTORE_MIRROR` | Optional | Defaults to `false` on PostgreSQL |

## 2. Provisioning (User Action)
- Provision a managed PostgreSQL 15/16 instance in **Mumbai (`ap-south-1` or equivalent)** (AWS RDS, Aiven, Neon, or Supabase).
- Enable **Point-in-Time Recovery (PITR)** and TLS (`sslmode=require`).
- Note: `backend/app/db/database.py` automatically normalizes `postgres://` and `postgresql://` to `postgresql+psycopg://` and enables pooling (`DB_POOL_SIZE=10`, `DB_MAX_OVERFLOW=10`, `pool_pre_ping=True`, `DB_POOL_RECYCLE=1800`).

## 3. Rebuild AppSail `catalyst_libs/` with Linux `cp310` `psycopg[binary]` Wheels
`backend/requirements-hosted.txt` now includes `psycopg[binary]>=3.1.18,<4.0.0`.
Before deploying AppSail against PostgreSQL, install Linux `cp310` wheels into `backend/catalyst_libs/`:
```powershell
pip install --target backend/catalyst_libs `
  --platform manylinux2014_x86_64 --python-version 3.10 --only-binary=:all: --upgrade `
  "psycopg[binary]>=3.1.18,<4.0.0"

# Verify wheel landed cleanly (look for psycopg and psycopg_binary folders)
Get-ChildItem backend/catalyst_libs | Where-Object { $_.Name -match 'psycopg' }
```

## 4. Apply Migrations & Dry-Run Data Copy
```powershell
# 1. Verify schema migration on PostgreSQL
$env:ALEMBIC_DATABASE_URL = "<your-postgres-url>"
backend\.venv\Scripts\alembic.exe upgrade head

# 2. Dry-run row counts from existing SQLite snapshot (no writes)
backend\.venv\Scripts\python.exe scripts\migrate_sqlite_to_postgres.py `
  --sqlite-path backend\app\pluto.db --dry-run

# 3. Execute copy (refuses to overwrite non-empty tables unless --truncate is passed)
$env:DATABASE_URL = "<your-postgres-url>"
backend\.venv\Scripts\python.exe scripts\migrate_sqlite_to_postgres.py `
  --sqlite-path backend\app\pluto.db
```

## 5. Latency & Query Plan Verification
Run from an AppSail shell or nearby host and confirm round-trip `< 15 ms`:
```sql
\timing on
SELECT 1;
EXPLAIN ANALYZE SELECT * FROM sessions WHERE candidate_user_id = 'usr_test' ORDER BY created_at DESC LIMIT 20;
EXPLAIN ANALYZE SELECT * FROM proctoring_events WHERE session_id = 'sess_test' ORDER BY t_start ASC;
EXPLAIN ANALYZE SELECT * FROM external_job_postings WHERE is_active = true AND mapped_job_id = 'job_sec_analyst';
```

## 6. Behavior Change on PostgreSQL
- `settings.sqlite_stratus_sync_enabled` is automatically **`False`** when `DATABASE_URL` is PostgreSQL — cold-start SQLite restore and per-write debounced Stratus snapshot sync are bypassed.
- `settings.datastore_mirror_enabled` defaults to **`False`** on PostgreSQL (set `ENABLE_DATASTORE_MIRROR=true` only if you explicitly want Zoho Data Store mirroring).

## 7. Nightly Backup & Restore Drill
```powershell
# Backup (compresses with gzip, optionally uploads to Stratus db_backups/)
$env:DATABASE_URL = "<your-postgres-url>"
backend\.venv\Scripts\python.exe scripts\backup_postgres.py --out-dir backups --upload-stratus

# Restore drill into a SEPARATE staging/empty database (time it and record in docs/UPGRADE_LOG.md)
gzip -dc backups\pluto_pg_backup_<timestamp>.sql.gz | psql "<your-restore-test-url>"
```

## 8. Rollback to SQLite (if Live Cutover Fails)
Because the SQLite Stratus snapshot (`db_snapshots/pluto.db`) and your local `backend/app/pluto.db` are **never deleted** during cutover:
1. In **Catalyst Console → AppSail → Environment Variables**, change `DATABASE_URL` back to `sqlite:////tmp/pluto.db`.
2. Ensure `ENABLE_SQLITE_STRATUS_SYNC` is unset (or `true`) and `ENABLE_DATASTORE_MIRROR` is unset.
3. Restart / redeploy AppSail — on cold start, `CatalystContextMiddleware` automatically restores the last saved `db_snapshots/pluto.db` from Stratus.
4. Keep the PostgreSQL database untouched for post-mortem inspection (do **not** drop it until root cause is fixed).
5. Verify rollback with `GET /api/health` (`200`), `GET /api/ready` (`200`), and one existing user login + report view.
