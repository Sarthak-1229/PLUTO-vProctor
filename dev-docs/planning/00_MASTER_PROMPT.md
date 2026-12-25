# PLUTO vProctor — Production Upgrade: Master Instructions for Antigravity

You are upgrading `https://github.com/Sarthak-1229/PLUTO-vProctor` (branch `main`, commit `8145319`) from a working demo to a production-grade deployment on Zoho Catalyst, and replacing the fictional job catalogue with real, live market data.

## Read these files in order
1. `01_AUDIT_FINDINGS.md`: verified problems, with file references and severity.
2. `02_HARDENING_TASKS.md`: the work to make the existing app stable under load.
3. `03_REAL_JOBS_SPEC.md`: the real-job-market feature (replace fake roles, show live demand).

## Working rules (non-negotiable)
1. **Verify before you change.** Every finding in `01` is marked VERIFIED (read in code) or TO-VERIFY (needs a live check). For TO-VERIFY items, reproduce first, then fix. Write what you found in `docs/UPGRADE_LOG.md`.
2. **Do not break the existing guarantees** in `GEMINI.md`: dataset-grounded questions, test-split integrity, LLM never alone decides a score, deterministic Layer-3 fallback, `_GPU_LOCK` for local mode.
3. **No scraping of Naukri.com, LinkedIn, or Indeed.** Use official APIs or licensed aggregators only (see `03`). Naukri stays a deep link unless the owner obtains a partner/licensed feed.
4. **Never fabricate numbers.** Job counts shown to users must come from an API response or a database count. "Seats" is only shown when a posting actually states vacancies. Otherwise show "open postings".
5. **Never silently degrade.** Every fallback (LLM, ASR, embeddings, job source) must increment a metric and appear in `/api/admin/health/detail`. Today a wrong model name or expired key would make the app quietly use Layer-3 forever and nobody would notice.
6. **Migrations only through Alembic.** No manual schema edits. Every new table/column has a migration and a downgrade.
7. **Secrets** never enter git. Run a history scan (gitleaks) first (see `01` finding S-1).
8. After each phase: run `pytest backend/tests`, `npm --prefix frontend test`, `npm --prefix frontend run build`, then the phase's acceptance checks. Commit per phase with a clear message. Stop and report if any check fails.

## Phase order
| Phase | Scope | Source |
|---|---|---|
| P0 | Security cleanup (committed DB, keys, env), baseline load test | `02` §A |
| P1 | Data layer: managed PostgreSQL, Alembic, remove SQLite-on-/tmp dependency | `02` §B |
| P2 | Upload/recording path: streaming, Stratus, size/disk safety | `02` §C |
| P3 | Processing: durable job queue + separate worker for video/ASR | `02` §D |
| P4 | LLM/ASR resilience, metrics, paid-tier config | `02` §E |
| P5 | Realtime rooms (TURN, shared state), frontend robustness | `02` §F |
| P6 | Real jobs: role taxonomy, ingestion, demand dashboard | `03` |
| P7 | Observability, load test, go-live checklist | `02` §G |

P6 can start in parallel after P1, because it needs PostgreSQL.

## Definition of done (go-live gate)
- 50 concurrent candidates browsing/logging in: p95 API latency < 500 ms, 0 5xx.
- 10 concurrent interview uploads (10 min video each): 0 OOM, 0 lost recordings, every session reaches `ANALYZED` or an explicit `FAILED` with a retry button.
- Kill and restart the app mid-processing: queued jobs resume; no session stuck forever.
- Live-jobs page loads from DB in < 300 ms and never calls an external API inside a user request.
- Zero secrets in repo or git history. All fallbacks visible in health detail.
