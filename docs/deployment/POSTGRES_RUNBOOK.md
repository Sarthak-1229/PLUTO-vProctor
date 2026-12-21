# PostgreSQL Cutover, Backup & Restore Runbook (P1)

## 1. Provisioning (User Action)
- Provision a managed PostgreSQL 15/16 instance in **Mumbai (`ap-south-1` or equivalent)** (AWS RDS, Aiven, Neon, or Supabase).
- Enable **Point-in-Time Recovery (PITR)** and TLS (`sslmode=require`).
- Set `DATABASE_URL` in Catalyst Console env vars / local `backend/.env.appsail` (**never commit or paste in chat**).
- Note: `backend/app/db/database.py` automatically normalizes `postgres://` and `postgresql://` to `postgresql+psycopg://` and enables pooling (`DB_POOL_SIZE=10`, `DB_MAX_OVERFLOW=10`, `pool_pre_ping=True`, `DB_POOL_RECYCLE=1800`).

## 2. Rebuild AppSail `catalyst_libs/` with `psycopg[binary]`
`backend/requirements-hosted.txt` now includes `psycopg[binary]>=3.1.18,<4.0.0`.
Before deploying AppSail against PostgreSQL, install Linux `cp310` wheels into `backend/catalyst_libs/`:
```powershell
pip install --target backend/catalyst_libs `
  --platform manylinux2014_x86_64 --python-version 3.10 --only-binary=:all: --upgrade `
  "psycopg[binary]>=3.1.18,<4.0.0"
```

## 3. Apply Migrations & Dry-Run Data Copy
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

## 4. Latency & Query Plan Verification
Run from an AppSail shell or nearby host and confirm round-trip `< 15 ms`:
```sql
\timing on
SELECT 1;
EXPLAIN ANALYZE SELECT * FROM sessions WHERE candidate_user_id = 'usr_test' ORDER BY created_at DESC LIMIT 20;
EXPLAIN ANALYZE SELECT * FROM proctoring_events WHERE session_id = 'sess_test' ORDER BY t_start ASC;
EXPLAIN ANALYZE SELECT * FROM external_job_postings WHERE is_active = true AND mapped_job_id = 'job_sec_analyst';
```

## 5. Behavior Change on PostgreSQL
- `settings.sqlite_stratus_sync_enabled` is automatically **`False`** when `DATABASE_URL` is PostgreSQL — cold-start SQLite restore and per-write debounced Stratus snapshot sync are bypassed.
- `settings.datastore_mirror_enabled` defaults to **`False`** on PostgreSQL (set `ENABLE_DATASTORE_MIRROR=true` only if you explicitly want Zoho Data Store mirroring).

## 6. Nightly Backup & Restore Drill
```powershell
# Backup (compresses with gzip, optionally uploads to Stratus db_backups/)
$env:DATABASE_URL = "<your-postgres-url>"
backend\.venv\Scripts\python.exe scripts\backup_postgres.py --out-dir backups --upload-stratus

# Restore drill into a SEPARATE staging/empty database (time it and record in docs/UPGRADE_LOG.md)
gzip -dc backups\pluto_pg_backup_<timestamp>.sql.gz | psql "<your-restore-test-url>"
```
