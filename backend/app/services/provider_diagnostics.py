"""Keep provider credentials and payloads out of logs and persisted diagnostics."""
from __future__ import annotations

import logging

import httpx


def provider_error(exc: Exception) -> str:
    """Expose a failure category and HTTP status without the raw exception or URL."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return type(exc).__name__


def _safe_http_log(record: logging.LogRecord) -> bool:
    """HTTPX logs full URLs at INFO, including Adzuna query keys and Jooble paths."""
    message = record.getMessage().lower()
    return "app_key=" not in message and "jooble.org/api/" not in message


logging.getLogger("httpx").addFilter(_safe_http_log)
