# PostgreSQL 16 + `grafana/k6` Local Load-Test Results

Date: 2026-12-24 · Branch: `upgrade` · Stack: Uvicorn (`--host 0.0.0.0`, single worker, `PROCESSING_MODE=worker`) + live `postgres:16-alpine` (`PostgreSQL 16.16`, `200` seeded `job_postings`, `27` `role_market_stats` rows) · Client: `grafana/k6:latest` in Docker.

## `grafana/k6` Scenarios

| Scenario | VUs / Duration | Requests | Checks / Error Rate | `avg` | `p50` | `p90` | `p95` | `max` | Gate |
|---|---|---|---|---|---|---|---|---|---|
| `market_api_bench.js` | 50 VUs / 20s | 4,331 (`214.6 req/s`) | `100.00%` / `0.00%` | `31.07ms` | `16.60ms` | `67.84ms` | **`107.17ms`** | `195.51ms` | `p95 < 300ms`: **PASS** |
| `mixed_interview_start.js` | 10 VUs / 15s | 80 (`4.8 req/s`) | `100.00%` / `0.00%` | `54.70ms` | `45.46ms` | `125.69ms` | **`135.34ms`** | `231.71ms` | `p95 < 2500ms`: **PASS** |
| `browse.js` (unauthenticated) | 50 VUs / 15s | 1,236 (`76.6 req/s`) | `100.00%` / `0.00%` | `132.29ms` | `93.49ms` | `249.86ms` | **`397.23ms`** | `784.00ms` | `p95 < 2000ms`: **PASS** |

## Raw TCP `httpx` Burst Benchmark (while Docker worker build ran on CPU)
- `PG16 Market Cold (100c)`: `100/100` HTTP 200, `p50=444.25ms`, `p95=472.11ms`
- `PG16 Market Warm1 (100c)`: `100/100` HTTP 200, `p50=367.66ms`, `p95=667.34ms` *(single uvicorn worker under concurrent Docker build load)*
- `PG16 Browse (50c)`: `50/50` HTTP 200, `p50=310.27ms`, `p95=507.31ms`
- `PG16 Interview Start (10c)`: `10/10` HTTP 200, `p50=127.82ms`, `p95=153.71ms`

## PostgreSQL 16 `EXPLAIN ANALYZE` (`job_postings`, 200 rows)
- Postings (`WHERE is_active = true AND role_family_id = 'backend-developer' ORDER BY last_seen_at DESC LIMIT 20`): `Index Scan Backward using ix_job_postings_last_seen_at` — **Execution Time `0.178 ms`**.
- Trending skills 30d (`WHERE is_active = true AND last_seen_at >= NOW() - INTERVAL '30 days'`): `Seq Scan` (all 200 rows match, planner optimal at small table size) — **Execution Time `0.240 ms`**.

## Still Requires Staging / Auth Load Runs
- Authenticated `browse.js` (`/api/jobs/recommendations` with `TEST_EMAIL`/`TEST_PASSWORD`).
- `upload_chunked.js` with full 200 MB multi-part video uploads under disk pressure.
- `ws_rooms.js` with real WebSocket rooms + coturn TURN relay.
- Sustained 100 VU staging run on remote AppSail + managed PostgreSQL 16.
