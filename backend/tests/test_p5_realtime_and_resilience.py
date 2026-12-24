"""Tests for P5 realtime resilience: R-1 threadpool offloading, R-2 ephemeral TURN, and token storage flag."""
from __future__ import annotations

import ast
import base64
import hashlib
import hmac
import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.main import app
from backend.app.services.realtime.transport_adapter import (
    P2PMediaTransportAdapter,
    generate_ephemeral_turn_credentials,
)


def test_r1_admin_rooms_async_handlers_offload_db_to_threadpool():
    """R-1: async handlers in admin_rooms.py must NOT hold request-scoped sync DB Sessions."""
    src = Path("backend/app/routers/admin_rooms.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    async_handlers = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name.endswith("_endpoint")]
    assert len(async_handlers) >= 8
    for fn in async_handlers:
        arg_names = [a.arg for a in fn.args.args]
        assert "db" not in arg_names, f"async handler {fn.name} must not inject sync db Session directly"
        calls_thread = any(
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_run_db_action"
            for node in ast.walk(fn)
        )
        assert calls_thread, f"async handler {fn.name} must offload sync DB work via _run_db_action"


def test_r2_ephemeral_turn_credentials_hmac_and_secret_isolation(monkeypatch):
    master = "super-secret-turn-key-never-expose"
    now = 1_760_000_000
    creds = generate_ephemeral_turn_credentials(master, user_id="usr:42", ttl_seconds=600, now_epoch=now)
    assert creds["username"] == f"{now + 600}:usr_42"
    expected = base64.b64encode(
        hmac.new(master.encode("utf-8"), creds["username"].encode("utf-8"), hashlib.sha1).digest()
    ).decode("ascii")
    assert creds["credential"] == expected
    assert master not in str(creds)

    monkeypatch.setattr(settings, "TURN_SERVER_URLS", ["turn:turn.example.com:3478?transport=udp"])
    monkeypatch.setattr(settings, "TURN_SHARED_SECRET", master)
    monkeypatch.setattr(settings, "TURN_CREDENTIAL_TTL_SECONDS", 900)
    ice = P2PMediaTransportAdapter().get_ice_servers(user_id="cand_99")
    turn_entries = [e for e in ice if "turn:" in e.get("urls", "")]
    assert len(turn_entries) == 1
    assert ":cand_99" in turn_entries[0]["username"]
    assert master not in str(ice)


def test_r2_static_turn_fallback_when_shared_secret_unset(monkeypatch):
    monkeypatch.setattr(settings, "TURN_SERVER_URLS", ["turn:legacy.example.com:3478"])
    monkeypatch.setattr(settings, "TURN_SHARED_SECRET", "")
    monkeypatch.setattr(settings, "TURN_USERNAME", "static_user")
    monkeypatch.setattr(settings, "TURN_CREDENTIAL", "static_pass")
    ice = P2PMediaTransportAdapter().get_ice_servers(user_id="cand_1")
    turn_entries = [e for e in ice if "turn:" in e.get("urls", "")]
    assert turn_entries[0]["username"] == "static_user"
    assert turn_entries[0]["credential"] == "static_pass"


def test_auth_config_exposes_token_storage_mode(monkeypatch):
    client = TestClient(app)
    monkeypatch.setattr(settings, "AUTH_TOKEN_STORAGE", "memory")
    r1 = client.get("/api/auth/config")
    assert r1.status_code == 200
    assert r1.json()["auth_token_storage"] == "memory"

    monkeypatch.setattr(settings, "AUTH_TOKEN_STORAGE", "local")
    r2 = client.get("/api/auth/config")
    assert r2.status_code == 200
    assert r2.json()["auth_token_storage"] == "local"
