"""Tests for P7 observability: /metrics endpoint gating, Prometheus format, and safe Sentry hook."""
from __future__ import annotations

from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.core.observability import init_sentry_if_configured
from backend.app.main import app


def test_metrics_endpoint_requires_token_when_configured(monkeypatch):
    monkeypatch.setattr(settings, "METRICS_TOKEN", "secret-scrape-token-xyz")
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)
    client = TestClient(app)

    r_denied = client.get("/metrics")
    assert r_denied.status_code == 403

    r_wrong = client.get("/metrics", headers={"Authorization": "Bearer wrong"})
    assert r_wrong.status_code == 403

    r_ok = client.get("/metrics", headers={"Authorization": "Bearer secret-scrape-token-xyz"})
    assert r_ok.status_code == 200
    body = r_ok.text
    assert "pluto_worker_queue_depth" in body
    assert "pluto_llm_quota_used" in body
    assert "pluto_deepgram_spend_usd" in body


def test_sentry_hook_is_safe_noop_without_dsn(monkeypatch):
    monkeypatch.setattr(settings, "SENTRY_DSN", "")
    assert init_sentry_if_configured() is False
