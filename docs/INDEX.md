# PLUTO vProctor — Documentation Index

**Platform:** Multimodal AI Video Interview & Proctoring Platform (Local Offline + Zoho Catalyst AppSail + Dedicated CPU Worker)

> Historical audits, upgrade logs, specs, load-test results, benchmark studies, and academic reports live in [`../dev-docs/`](../dev-docs/README.md) so `docs/` stays focused on active architecture, manuals, and deployment runbooks.

---

## Directory Overview

```text
docs/
├── INDEX.md                      # This documentation index
├── ARCHITECTURE.md               # End-to-end system & hybrid cloud architecture
├── API.md                        # REST API & WebSocket signaling specification
├── DATABASE_SCHEMA.md            # SQLAlchemy / Alembic schema & ER specification
├── ALGORITHMS.md                 # Hand-implemented algorithms & Big-O complexity reference
├── SCORING.md                    # 4-bucket scoring weights & timeline deduction policy
├── SECURITY.md                   # Auth, RBAC, CSRF, CSP, header & upload security model
├── assets/                       # Neo-Brutalist SVG assets rendered in README.md
├── deployment/                   # Docker, PostgreSQL 16, worker & Zoho Catalyst runbooks
└── manuals/                      # Candidate, administrator, operator & troubleshooting manuals
```

---

## 1. User & Operator Manuals (`docs/manuals/`)

| Document | Audience | Description |
|---|---|---|
| **[Candidate User Manual](manuals/CANDIDATE_USER_MANUAL.md)** | Candidates | Registration, resume library, job recommendations, 7-step practice flow, hosted rooms, scoring dossiers, PDF export, and GDPR erasure. |
| **[Administrator User Manual](manuals/ADMIN_USER_MANUAL.md)** | Recruiters & Admins | `/admin/login`, candidate governance, question sets, hosted room controls, and completed dossier review. |
| **[Local Operator Runbook](manuals/LOCAL_OPERATOR_RUNBOOK.md)** | Operators | Windows local setup, `.env` configuration, `run_dev.bat` startup, health checks, backups, and shutdown. |
| **[Troubleshooting Guide](manuals/TROUBLESHOOTING.md)** | Support & Devs | Symptom-cause-fix matrix across installation, auth/RBAC, resumes, interviews, AI models, and reports. |

---

## 2. Core Technical Reference (`docs/`)

| Document | Scope | Description |
|---|---|---|
| **[System Architecture](ARCHITECTURE.md)** | Full System | FastAPI gateway, React SPA, WebRTC signaling, MediaPipe CV, Faster-Whisper DSP, LLM fallback, and worker queue. |
| **[API Reference](API.md)** | REST & WebSocket | Route contracts across all API routers plus `/api/rooms/{id}/ws` signaling protocol. |
| **[Database Schema](DATABASE_SCHEMA.md)** | Persistence | Tables, constraints, indices, cascades, and Alembic migrations (`0001`–`0012`). |
| **[Algorithms Reference](ALGORITHMS.md)** | Algorithmic Core | Trie, Levenshtein, KMP, Rabin-Karp, TF-IDF, BM25, Knapsack, MMR, Interval Merge, MinHash, RAKE, Kalman, 1€ Filter, Laplace NB. |
| **[Scoring Methodology](SCORING.md)** | Scoring Engine | Technical Depth (35%), Communication (25%), Proctoring Integrity (25%), Resume Fit (15%), and `mm:ss` deductions. |
| **[Security Architecture](SECURITY.md)** | Security Model | Argon2id, HS256 JWT + HttpOnly refresh rotation, CSRF, memory-only tokens, CSP, magic bytes, rate limits, and audit trails. |

---

## 3. Deployment Runbooks (`docs/deployment/`)

| Document | Target | Description |
|---|---|---|
| **[Go-Live Checklist](deployment/GO_LIVE_CHECKLIST.md)** | Release Gate | Pre-deploy blockers, verified checks, deploy order, env vars, and rollback steps. |
| **[Production Deployment Guide](deployment/DEPLOYMENT.md)** | Docker / Cloud | Container topology, Postgres/SQLite compose setup, and runtime startup. |
| **[Configuration Reference](deployment/DEPLOYMENT_CONFIGURATION_REFERENCE.md)** | Env Vars | `Settings` variables, defaults, and safety validation rules. |
| **[PostgreSQL Runbook](deployment/POSTGRES_RUNBOOK.md)** | PostgreSQL 16 | Migrations, backup/restore, and SQLite-to-PG16 cutover steps. |
| **[Worker Runbook](deployment/WORKER_RUNBOOK.md)** | CPU Worker | `Dockerfile.worker`, baked models, concurrency sizing, and heartbeats. |
| **[Zoho Deployment Guide](deployment/ZOHO_DEPLOYMENT_GUIDE.md)** | Zoho Catalyst | AppSail + Web Client Hosting + Stratus deployment guide. |
| **[Zoho Cost Control](deployment/ZOHO_COST_CONTROL.md)** | Catalyst Ops | Budget controls and staging schedule guidance. |
| **[Deployment Checklist](deployment/DEPLOYMENT_CHECKLIST.md)** | Release Gate | Step-by-step pre-flight verification checklist. |
| **[Deployment Readiness](deployment/DEPLOYMENT_READINESS.md)** | Architecture | Cloud service mapping and readiness checks. |
| **[Deployment Package README](deployment/DEPLOYMENT_PACKAGE_README.md)** | Packaging | ZIP build and SPA packaging overview. |

---

## 4. Development Archive (`dev-docs/`)

All historical planning specs, audit reports, upgrade logs, load-test results, benchmark reports, and academic deliverables live in **[`dev-docs/`](../dev-docs/README.md)**.
