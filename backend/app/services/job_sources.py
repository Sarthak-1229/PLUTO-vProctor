"""JobSource interface and official API adapters (Adzuna India, Jooble, Global public feeds).

Compliance rules:
- NO scraping of Naukri.com, LinkedIn, or Indeed.
- Official key-based APIs only (`AdzunaIndiaSource`, `JoobleIndiaSource`) plus existing
  open public JSON feeds (`arbeitnow`, `remotive`, `jobicy`, `themuse`).
- Each source has a 10 s timeout, up to 3 retries with backoff, and its own circuit breaker
  so one failing source never blocks the others.
"""
from __future__ import annotations

import datetime
import hashlib
import logging
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

import httpx

from backend.app.config import settings
from backend.app.services.external_jobs_service import (
    _fetch_arbeitnow,
    _fetch_jobicy,
    _fetch_remotive,
    _fetch_themuse,
    _infer_level,
    _infer_work_mode,
    _strip_html,
)
from backend.app.services.llm_client import CircuitBreaker
from backend.app.services.provider_diagnostics import provider_error
from backend.app.services.role_mapper import extract_vacancies_stated, normalize_city, normalize_title

logger = logging.getLogger("pluto.job_sources")

INDIA_TOP_CITIES = [
    "Bengaluru",
    "Hyderabad",
    "Pune",
    "Mumbai",
    "Delhi-NCR",
    "Chennai",
    "Kolkata",
    "Ahmedabad",
]


@dataclass
class RawJob:
    source: str
    external_id: str
    title: str
    company: str
    location_raw: str
    country: str
    work_mode: str
    level: Optional[str]
    apply_url: str
    description_excerpt: str
    salary_min: Optional[float] = None
    salary_max: Optional[float] = None
    salary_currency: Optional[str] = None
    tags: List[str] = field(default_factory=list)
    posted_at: Optional[datetime.datetime] = None
    vacancies_stated: Optional[int] = None
    api_reported_total: Optional[int] = None

    @property
    def location_city(self) -> Optional[str]:
        return normalize_city(self.location_raw)

    @property
    def normalized_title(self) -> str:
        return normalize_title(self.title)

    @property
    def content_hash(self) -> str:
        blob = f"{self.normalized_title}|{self.company.strip().lower()}|{(self.location_city or '').lower()}"
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:24]

    @property
    def canonical_id(self) -> str:
        ext_hash = hashlib.sha1(f"{self.source}:{self.external_id}".encode("utf-8")).hexdigest()[:20]
        return f"{self.source}_{ext_hash}"


def _parse_iso_dt(raw: Any) -> Optional[datetime.datetime]:
    if not raw:
        return None
    text = str(raw).strip()
    try:
        dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    except Exception:
        return None


class JobSource(ABC):
    """Abstract job source adapter with per-source circuit breaker and health reporting."""

    name: str
    rate_limit_rpm: int = 30

    def __init__(self) -> None:
        self.breaker = CircuitBreaker(failure_threshold=3, window_seconds=300, cooldown_seconds=300)
        self.last_reported_total: Optional[int] = None
        self.last_error: Optional[str] = None

    @abstractmethod
    def is_enabled(self) -> bool:
        """Return True if required credentials/config are present."""

    @abstractmethod
    def _fetch_impl(self, client: httpx.Client, queries: List[Dict[str, str]]) -> List[RawJob]:
        """Execute outbound API calls for the given query plan."""

    def health(self) -> Dict[str, Any]:
        return {
            "source": self.name,
            "enabled": self.is_enabled(),
            "circuit_breaker_state": self.breaker.state,
            "last_error": self.last_error,
        }

    def fetch(
        self,
        queries: List[Dict[str, str]],
        *,
        client_override: Optional[httpx.Client] = None,
        max_retries: int = 3,
        sleep_fn=time.sleep,
    ) -> List[RawJob]:
        if not self.is_enabled():
            return []
        if not self.breaker.allow_request():
            self.last_error = "circuit_breaker_open"
            logger.warning("Skipping job source '%s': circuit breaker open.", self.name)
            raise RuntimeError("Job source circuit is open.")

        timeout = float(getattr(settings, "MARKET_API_TIMEOUT_SEC", 10.0))
        own_client = client_override is None
        client = client_override or httpx.Client(timeout=timeout, follow_redirects=True)
        try:
            for attempt in range(max_retries):
                try:
                    results = self._fetch_impl(client, queries)
                    self.breaker.record_success()
                    self.last_error = None
                    return results
                except Exception as exc:
                    self.last_error = provider_error(exc)
                    if attempt + 1 < max_retries:
                        sleep_fn(min(4.0, 0.5 * (2 ** attempt)))
            self.breaker.record_failure()
            logger.warning("Job source '%s' failed after %d attempts: %s", self.name, max_retries, self.last_error)
            raise RuntimeError(f"Job source '{self.name}' failed.")
        finally:
            if own_client:
                client.close()


class AdzunaIndiaSource(JobSource):
    """Official Adzuna India API adapter (https://api.adzuna.com/v1/api/jobs/in/search/{page}).

    Attribution requirement: displayed listings must label 'Adzuna' linked to https://www.adzuna.in.
    """

    name = "adzuna"
    rate_limit_rpm = 25

    def is_enabled(self) -> bool:
        return bool(
            settings.ADZUNA_PUBLISHING_ENABLED
            and (getattr(settings, "ADZUNA_APP_ID", "") or "").strip()
            and (getattr(settings, "ADZUNA_APP_KEY", "") or "").strip()
        )

    def source_attribution_policy(self) -> Dict[str, Any]:
        return {
            "source": "adzuna",
            "label": "Adzuna",
            "url": "https://www.adzuna.in",
            "min_logo_width_px": 116,
            "min_logo_height_px": 23,
            "requires_written_permission_for_derived_stats": True,
            "publishing_enabled": bool(settings.ADZUNA_PUBLISHING_ENABLED),
        }

    def _fetch_impl(self, client: httpx.Client, queries: List[Dict[str, str]]) -> List[RawJob]:
        app_id = settings.ADZUNA_APP_ID.strip()
        app_key = settings.ADZUNA_APP_KEY.strip()
        base = settings.ADZUNA_BASE_URL.rstrip("/")
        country = (getattr(settings, "ADZUNA_COUNTRY", "in") or "in").strip().lower()
        max_q = max(1, int(getattr(settings, "ADZUNA_MAX_QUERIES_PER_RUN", 18)))
        out: List[RawJob] = []
        reported_totals: List[int] = []
        calls_made = 0

        results_per_page = max(1, min(50, int(getattr(settings, "ADZUNA_RESULTS_PER_PAGE", 50))))
        # Budget-safe cap: never exceed ADZUNA_MAX_QUERIES_PER_RUN per ingestion cycle
        for q in queries[:max_q]:
            what = q.get("what", "").strip()
            where = q.get("where", "").strip()
            params: Dict[str, Any] = {
                "app_id": app_id,
                "app_key": app_key,
                "results_per_page": results_per_page,
                "content-type": "application/json",
            }
            if what:
                params["what"] = what
            if where:
                params["where"] = where

            url = f"{base}/jobs/{country}/search/1"
            resp = client.get(url, params=params)
            calls_made += 1
            if resp.status_code == 429:
                self.last_calls_made = calls_made
                self.last_error = "Adzuna rate limit (HTTP 429)"
                raise RuntimeError("Adzuna rate limit (HTTP 429)")
            resp.raise_for_status()
            payload = resp.json()
            count_val = payload.get("count")
            if isinstance(count_val, int) and count_val >= 0:
                reported_totals.append(count_val)

            for raw in payload.get("results") or []:
                ext_id = str(raw.get("id") or "").strip()
                title = str(raw.get("title") or "").strip()
                apply_url = str(raw.get("redirect_url") or "").strip()
                if not ext_id or not title or not apply_url:
                    continue
                company = str((raw.get("company") or {}).get("display_name") or "Unknown").strip()
                loc_obj = raw.get("location") or {}
                loc_raw = str(loc_obj.get("display_name") or where or "India").strip()
                desc = _strip_html(str(raw.get("description") or ""), max_len=480)
                smin = raw.get("salary_min")
                smax = raw.get("salary_max")
                cat_label = str((raw.get("category") or {}).get("label") or "").strip()
                tags = [cat_label] if cat_label else []
                out.append(
                    RawJob(
                        source=self.name,
                        external_id=ext_id,
                        title=title,
                        company=company,
                        location_raw=loc_raw,
                        country=country.upper(),
                        work_mode=_infer_work_mode(loc_raw, is_remote="remote" in (title + " " + loc_raw).lower()),
                        level=_infer_level(title, ""),
                        apply_url=apply_url,
                        description_excerpt=desc,
                        salary_min=float(smin) if isinstance(smin, (int, float)) else None,
                        salary_max=float(smax) if isinstance(smax, (int, float)) else None,
                        salary_currency="INR" if country == "in" else "USD",
                        tags=tags,
                        posted_at=_parse_iso_dt(raw.get("created")),
                        vacancies_stated=extract_vacancies_stated(f"{title} {desc}"),
                        api_reported_total=int(count_val) if isinstance(count_val, int) else None,
                    )
                )

        self.last_reported_total = sum(reported_totals) if reported_totals else None
        return out


class JoobleIndiaSource(JobSource):
    """Optional secondary India API adapter (https://jooble.org/api/{key})."""

    name = "jooble"
    rate_limit_rpm = 15

    def is_enabled(self) -> bool:
        return bool((getattr(settings, "JOOBLE_KEY", "") or "").strip())

    def _fetch_impl(self, client: httpx.Client, queries: List[Dict[str, str]]) -> List[RawJob]:
        key = settings.JOOBLE_KEY.strip()
        url = f"https://jooble.org/api/{key}"
        out: List[RawJob] = []
        reported_totals: List[int] = []

        for q in queries[:10]:
            body = {"keywords": q.get("what", "software engineer"), "location": q.get("where", "India"), "page": "1"}
            resp = client.post(url, json=body)
            resp.raise_for_status()
            payload = resp.json()
            total_val = payload.get("totalCount")
            if isinstance(total_val, int) and total_val >= 0:
                reported_totals.append(total_val)
            for raw in payload.get("jobs") or []:
                ext_id = str(raw.get("id") or raw.get("link") or "").strip()
                title = str(raw.get("title") or "").strip()
                apply_url = str(raw.get("link") or "").strip()
                if not ext_id or not title or not apply_url:
                    continue
                loc_raw = str(raw.get("location") or "India").strip()
                desc = _strip_html(str(raw.get("snippet") or ""), max_len=480)
                out.append(
                    RawJob(
                        source=self.name,
                        external_id=ext_id[:120],
                        title=title,
                        company=str(raw.get("company") or "Unknown").strip(),
                        location_raw=loc_raw,
                        country="IN",
                        work_mode=_infer_work_mode(loc_raw, is_remote="remote" in (title + " " + loc_raw).lower()),
                        level=_infer_level(title, ""),
                        apply_url=apply_url,
                        description_excerpt=desc,
                        salary_currency="INR",
                        posted_at=_parse_iso_dt(raw.get("updated")),
                        vacancies_stated=extract_vacancies_stated(f"{title} {desc}"),
                        api_reported_total=int(total_val) if isinstance(total_val, int) else None,
                    )
                )

        self.last_reported_total = sum(reported_totals) if reported_totals else None
        return out


class GlobalPublicFeedSource(JobSource):
    """Secondary Global/Remote public feed wrapping existing Arbeitnow/Remotive/Jobicy/TheMuse fetchers."""

    rate_limit_rpm = 10

    def __init__(self, feed_name: str, fetcher_fn) -> None:
        super().__init__()
        self.name = feed_name
        self._fetcher_fn = fetcher_fn

    def is_enabled(self) -> bool:
        return True

    def _fetch_impl(self, client: httpx.Client, queries: List[Dict[str, str]]) -> List[RawJob]:
        raw_items = self._fetcher_fn(client)
        out: List[RawJob] = []
        for item in raw_items:
            title = str(item.get("title") or "").strip()
            url = str(item.get("apply_url") or "").strip()
            ext_id = str(item.get("external_id") or "").strip()
            if not title or not url or not ext_id:
                continue
            loc = str(item.get("location") or "Remote").strip()
            excerpt = str(item.get("description_excerpt") or "").strip()
            out.append(
                RawJob(
                    source=self.name,
                    external_id=ext_id[:120],
                    title=title,
                    company=str(item.get("company") or "Unknown").strip(),
                    location_raw=loc,
                    country="GLOBAL",
                    work_mode=str(item.get("work_mode") or "Remote"),
                    level=str(item.get("level") or _infer_level(title, "")),
                    apply_url=url,
                    description_excerpt=excerpt,
                    tags=[str(t) for t in (item.get("tags") or []) if t],
                    posted_at=_parse_iso_dt(item.get("published_at")),
                    vacancies_stated=extract_vacancies_stated(f"{title} {excerpt}"),
                )
            )
        return out


def get_default_job_sources() -> List[JobSource]:
    """Return all registered job sources in priority order (India official APIs first)."""
    return [
        AdzunaIndiaSource(),
        JoobleIndiaSource(),
        GlobalPublicFeedSource("arbeitnow", _fetch_arbeitnow),
        GlobalPublicFeedSource("remotive", _fetch_remotive),
        GlobalPublicFeedSource("jobicy", _fetch_jobicy),
        GlobalPublicFeedSource("themuse", _fetch_themuse),
    ]
