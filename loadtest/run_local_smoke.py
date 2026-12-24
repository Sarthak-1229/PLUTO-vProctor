#!/usr/bin/env python3
"""In-process local load-test smoke runner (no k6 / Docker required).

Measures latency percentiles for /health, /metrics, and /api/market/* endpoints.
Does NOT replace real staging/PostgreSQL k6 runs.
"""
from __future__ import annotations

import asyncio
import datetime
import math
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.app.db.database import Base
from backend.app.db.models import JobPosting
from backend.app.main import app
from backend.app.routers.market import market_sessions
from backend.app.services.market_service import clear_market_cache, rebuild_role_market_stats, sync_role_families_from_disk


def pct(vals, p):
    s = sorted(vals)
    return round(s[min(len(s) - 1, max(0, int(math.ceil(p * len(s))) - 1))], 2)


async def run_batch(client: httpx.AsyncClient, urls: list[str], n: int, label: str):
    async def hit(i: int):
        t0 = time.perf_counter()
        r = await client.get(urls[i % len(urls)])
        return r.status_code, (time.perf_counter() - t0) * 1000.0

    results = await asyncio.gather(*(hit(i) for i in range(n)))
    ok = sum(1 for sc, _ in results if sc in (200, 304))
    lats = [ms for _, ms in results]
    line = f"- **{label}:** ok=`{ok}/{n}`, p50=`{pct(lats, 0.50)}ms`, p95=`{pct(lats, 0.95)}ms`, p99=`{pct(lats, 0.99)}ms`, max=`{round(max(lats), 2)}ms`"
    print(line)
    return line


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        db_file = Path(tmp) / "smoke_load.db"
        engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False}, pool_size=20, max_overflow=10)
        Base.metadata.create_all(engine)
        SL = sessionmaker(bind=engine)
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        with SL() as db:
            sync_role_families_from_disk(db, mark_legacy_jobs=False)
            for i in range(200):
                db.add(JobPosting(
                    id=f"lt_{i}", source="remotive", external_id=f"lt_{i}",
                    title=f"Software Engineer {i}", normalized_title=f"software engineer {i}",
                    company=f"Co{i % 10}", location_city="Bengaluru" if i % 2 == 0 else "Pune",
                    country="IN", work_mode="Hybrid", level="Mid",
                    apply_url=f"https://example.invalid/{i}", description_excerpt="Python SQL FastAPI",
                    skills_json=["Python", "SQL", "FastAPI"], content_hash=uuid.uuid4().hex[:24],
                    role_family_id="backend-developer" if i % 2 == 0 else "frontend-developer",
                    is_active=True, first_seen_at=now, last_seen_at=now - datetime.timedelta(minutes=i),
                ))
            db.commit()
            rebuild_role_market_stats(db)
        clear_market_cache()
        app.dependency_overrides[market_sessions] = lambda: SL
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                market_urls = [
                    "/api/market/roles",
                    "/api/market/roles/backend-developer",
                    "/api/market/roles/backend-developer/postings?page=1&page_size=20",
                    "/api/market/skills/trending?limit=25",
                ]
                await run_batch(client, ["/health"], 100, "Health (100 concurrent)")
                await run_batch(client, market_urls, 100, "Market Cold (100 concurrent)")
                await run_batch(client, market_urls, 100, "Market Warm 1 (100 concurrent)")
                await run_batch(client, market_urls, 100, "Market Warm 2 (100 concurrent)")
        finally:
            app.dependency_overrides.pop(market_sessions, None)
            clear_market_cache()
            engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
