"""Observability helpers: optional env-gated Sentry hook and Prometheus /metrics renderer (P7)."""
from __future__ import annotations

import logging
import threading
from typing import Dict, List

from sqlalchemy.orm import Session

from backend.app.config import settings

logger = logging.getLogger("pluto.observability")

_REQ_LOCK = threading.Lock()
_HTTP_REQUEST_COUNTS: Dict[str, int] = {}
_SENTRY_INITIALIZED = False


def record_http_metric(method: str, status_code: int) -> None:
    key = f"{str(method).upper()}:{int(status_code) // 100}xx"
    with _REQ_LOCK:
        _HTTP_REQUEST_COUNTS[key] = _HTTP_REQUEST_COUNTS.get(key, 0) + 1


def init_sentry_if_configured() -> bool:
    """Safely initialize Sentry ONLY when SENTRY_DSN is explicitly configured and sentry_sdk exists."""
    global _SENTRY_INITIALIZED
    if _SENTRY_INITIALIZED:
        return True
    dsn = (getattr(settings, "SENTRY_DSN", "") or "").strip()
    if not dsn:
        return False
    try:
        import sentry_sdk  # type: ignore

        sentry_sdk.init(
            dsn=dsn,
            environment=settings.ENVIRONMENT,
            traces_sample_rate=0.05,
            send_default_pii=False,
        )
        _SENTRY_INITIALIZED = True
        logger.info("Sentry error reporting initialized for environment=%s", settings.ENVIRONMENT)
        return True
    except ImportError:
        logger.info("SENTRY_DSN is set but sentry_sdk is not installed; skipping Sentry hook.")
        return False
    except Exception as exc:
        logger.warning("Sentry initialization skipped: %s", type(exc).__name__)
        return False


def render_prometheus_metrics(db: Session) -> str:
    """Render Prometheus text exposition metrics for queue, providers, quotas, and HTTP traffic."""
    from backend.app.services.asr_budget import get_deepgram_budget_snapshot
    from backend.app.services.durable_job_queue import get_queue_and_worker_health
    from backend.app.services.health_telemetry import health_telemetry
    from backend.app.services.llm_budget import get_llm_quota_snapshot, get_shared_metrics

    lines: List[str] = []
    snap = health_telemetry.snapshot()
    q = get_queue_and_worker_health(db)
    llm_q = get_llm_quota_snapshot(db, provider="groq")
    dg = get_deepgram_budget_snapshot(db)
    shared = get_shared_metrics(db)

    lines.extend([
        "# HELP pluto_worker_alive Whether at least one processing worker heartbeat is fresh.",
        "# TYPE pluto_worker_alive gauge",
        f"pluto_worker_alive {1 if q['worker_alive'] else 0}",
        "# HELP pluto_worker_queue_depth Queued or retrying jobs waiting for worker execution.",
        "# TYPE pluto_worker_queue_depth gauge",
        f"pluto_worker_queue_depth {int(q['queue_depth'])}",
        "# HELP pluto_worker_running Jobs currently running on workers.",
        "# TYPE pluto_worker_running gauge",
        f"pluto_worker_running {int(q['running'])}",
        "# HELP pluto_worker_failed_24h Failed jobs in the trailing 24 hours.",
        "# TYPE pluto_worker_failed_24h gauge",
        f"pluto_worker_failed_24h {int(q['failed_in_24h'])}",
        "# HELP pluto_llm_fallback_rate_1h Fraction of LLM calls using fallback over last 1h.",
        "# TYPE pluto_llm_fallback_rate_1h gauge",
        f"pluto_llm_fallback_rate_1h {float(snap.get('fallback_rate_last_1h') or 0.0)}",
        "# HELP pluto_llm_quota_used Org-wide LLM quota usage by window.",
        "# TYPE pluto_llm_quota_used gauge",
        f'pluto_llm_quota_used{{provider="groq",window="rpm"}} {int(llm_q["rpm_used"])}',
        f'pluto_llm_quota_used{{provider="groq",window="rpd"}} {int(llm_q["rpd_used"])}',
        f'pluto_llm_quota_used{{provider="groq",window="tpm"}} {int(llm_q["tpm_used"])}',
        f'pluto_llm_quota_used{{provider="groq",window="tpd"}} {int(llm_q["tpd_used"])}',
        "# HELP pluto_deepgram_spend_usd Cumulative estimated Deepgram spend in USD.",
        "# TYPE pluto_deepgram_spend_usd gauge",
        f"pluto_deepgram_spend_usd {float(dg['spend_usd'])}",
        f"pluto_deepgram_budget_usd {float(dg['budget_usd'])}",
    ])

    if shared:
        lines.append("# HELP pluto_shared_metric_total Cross-process persisted runtime counters.")
        lines.append("# TYPE pluto_shared_metric_total counter")
        for k, v in sorted(shared.items()):
            safe_k = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in k)
            lines.append(f'pluto_shared_metric_total{{name="{safe_k}"}} {int(v)}')

    with _REQ_LOCK:
        req_copy = dict(_HTTP_REQUEST_COUNTS)
    if req_copy:
        lines.append("# HELP pluto_http_requests_total HTTP requests observed by method and status class.")
        lines.append("# TYPE pluto_http_requests_total counter")
        for key, count in sorted(req_copy.items()):
            method, sclass = key.split(":", 1)
            lines.append(f'pluto_http_requests_total{{method="{method}",status_class="{sclass}"}} {int(count)}')

    return "\n".join(lines) + "\n"
