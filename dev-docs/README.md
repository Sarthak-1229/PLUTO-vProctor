# Development Archive (`dev-docs/`)

This folder consolidates **development-only, historical, audit, planning, and benchmark artifacts** that are **not required at runtime or for deploying PLUTO vProctor**.

> **Looking for active runtime, API, user, or deployment docs?** See [`../docs/INDEX.md`](../docs/INDEX.md).

## Contents

| Subfolder | Purpose |
|---|---|
| [`planning/`](planning/) | Original upgrade master prompt, audit findings, hardening task specs, and real-jobs market spec (moved from `files/`). |
| [`logs/`](logs/) | `UPGRADE_LOG.md`, `DECISIONS.md`, and `KNOWN_LIMITATIONS.md`. |
| [`spec/`](spec/) | Foundational engineering specification contracts (`01-product.md` through `5c-scoring-report.md`, `2B-dataset.md`). |
| [`reports/`](reports/) | `DATASET_REPORT.md`, `EVALUATION_SUMMARY.md`, `FIXTURE_EVALUATION.json`, and the academic project report `.docx`. |
| [`benchmarks/`](benchmarks/) | Historical gaze, ASR, fairness, and privacy studies. |
| [`loadtest/`](loadtest/) | Local smoke and live PostgreSQL 16 `grafana/k6` benchmark reports. |

Both `.dockerignore` and `.catalystignore` exclude `dev-docs/` so container images and Zoho Catalyst AppSail deployments stay lightweight.
