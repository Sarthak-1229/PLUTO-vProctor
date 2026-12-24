# Local Load-Test Smoke Results (In-Process ASGI + SQLite)

Date: 2026-12-24 · Branch: `upgrade` · Runner: `loadtest/run_local_smoke.py` (200 synthetic `job_postings` rows, 100 concurrent requests per batch).

## Measured Results

- **Health (100 concurrent):** ok=`100/100`, p50=`403.67ms`, p95=`423.39ms`, p99=`425.12ms`, max=`464.85ms` *(first-batch cold ASGI middleware warmup)*
- **Market Cold (100 concurrent):** ok=`100/100`, p50=`195.57ms`, p95=`256.14ms`, p99=`263.88ms`, max=`265.98ms` *(target `< 300ms`: **PASS**)*
- **Market Warm 1 (100 concurrent):** ok=`100/100`, p50=`269.64ms`, p95=`288.64ms`, p99=`295.88ms`, max=`298.52ms` *(target `< 300ms`: **PASS**)*
- **Market Warm 2 (100 concurrent):** ok=`100/100`, p50=`167.35ms`, p95=`182.66ms`, p99=`190.84ms`, max=`191.06ms` *(target `< 300ms`: **PASS**)*

*(Earlier dedicated Phase C benchmark run after cold warmup: cold `p95=379.64ms`, warm1 `p95=179.58ms`, warm2 `p95=180.99ms`, `300/300` HTTP 200; prior baseline was `570.9ms` cold / `337.0–372.3ms` warm.)*

## Not Verified Locally (Requires k6 + Docker / Staging PostgreSQL 16)
- `loadtest/browse.js` — 50 VUs full browse flow against staging PostgreSQL.
- `loadtest/market_api_bench.js` — k6 100 VU sustained market gate against real PostgreSQL.
- `loadtest/mixed_interview_start.js` — 10 concurrent interview starts with auth & daily cap.
- `loadtest/upload_chunked.js` — real 200 MB multi-part chunked upload concurrency & disk pressure.
- `loadtest/ws_rooms.js` — real WebSocket signaling + coturn TURN relay under NAT.
