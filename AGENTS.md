# AGENTS.md — PLUTO vProctor production upgrade

Codex loads this file automatically. Keep it short. Detailed dev specs live in `dev-docs/planning/` and the log in `dev-docs/logs/UPGRADE_LOG.md`.

## Project
AI mock-interview and proctoring platform. FastAPI backend (`backend/`), React 19 + Vite frontend (`frontend/`), deployed on Zoho Catalyst AppSail. A separate worker (`backend/worker.py`, `Dockerfile.worker`) runs video and speech processing. Goal: deployment-grade reliability, and real job-market data instead of fictional roles.

## Source of truth, in this order
1. The code and the test results.
2. `dev-docs/logs/UPGRADE_LOG.md` (what was done, measured and decided).
3. `dev-docs/planning/00_MASTER_PROMPT.md`, `dev-docs/planning/01_AUDIT_FINDINGS.md`, `dev-docs/planning/02_HARDENING_TASKS.md`, `dev-docs/planning/03_REAL_JOBS_SPEC.md`.
4. `GEMINI.md` and `.agent/rules/` (original project rules; still apply).
If anything disagrees, trust the code and the log, and tell the owner.

## Process rules
- When asked for a plan: write the plan, then STOP. No edits until the owner replies "approved".
- Small commits, one concern each. Never merge to `main`; work on a branch and let the owner merge.
- Before saying a phase is done: run the ENTIRE backend suite, the frontend tests and the Vite build. Report exact counts. Never report a subset as the result.
- Do not claim something works unless you ran it. Say "not verified" instead.
- Destructive actions (deleting files or data, history rewrites, data migrations) need explicit approval, with a dry run and counts first.
- If something needs the owner (accounts, keys, provisioning, payments), stop and give an exact checklist.

## Hard rules
- No secrets in git, logs, output or chat. If you find one, report it so the owner can rotate it.
- Do NOT scrape Naukri.com, LinkedIn or Indeed. Official APIs only (Adzuna India first).
- Never fabricate job numbers. "Open postings" comes from stored rows or an API-reported total. "Vacancies" only when a posting states a number.
- No silent fallbacks. Every fallback (LLM, ASR, embeddings, job source) increments a metric and shows in the admin health-detail endpoint.
- Keep project guarantees: questions come only from the dataset; the test split is for evaluation only; the LLM never alone decides a score; the deterministic Layer-3 fallback stays.
- Providers: the owner pays for no new services. Use the Deepgram credit, Zoho Catalyst credits, self-hosted faster-whisper, and free tiers only.
- Alembic only for schema changes, with working downgrades. Migrations 0004 to 0009 are taken; new ones start at 0010.
- AppSail uses Python 3.10; the worker image uses Python 3.12. Do not import `av`, `cv2`, `mediapipe` or `faster_whisper` in the AppSail web process.

## Commands
- Backend tests: `backend\.venv\Scripts\python.exe -m pytest backend\tests -q`
- Frontend tests: `npm --prefix frontend test`
- Frontend build: `npm --prefix frontend run build`
- Fixture gate: `backend\.venv\Scripts\python.exe backend\scripts\evaluate_fixtures.py --gate-check`
- Migrations: `alembic upgrade head`, `alembic check`
- Live PostgreSQL tests need `TEST_POSTGRES_URL` and Docker (Docker is not installed yet).

## Tools to use (if installed; say so if one is missing)
- **Context7:** look up current docs for FastAPI, SQLAlchemy, Alembic, psycopg, httpx, React, Vite, MediaPipe, onnxruntime before writing code against them.
- **Catalyst by Zoho:** check AppSail limits, Stratus, Cron, Data Store and SDK behaviour before assuming anything about the platform.
- **Hugging Face:** check model cards, licenses and sizes for the embedding and speech models. Never upload data or use tokens without approval.
- **Playwright CLI:** end-to-end tests with fake camera and microphone (`--use-fake-device-for-media-stream --use-fake-ui-for-media-stream`).
- **Superpowers:** use its planning, test-first and verification-before-completion skills. They support the process rules above.
