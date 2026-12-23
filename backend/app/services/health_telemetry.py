"""Thread-safe runtime telemetry for LLM, ASR, embeddings, and startup /models checks."""
from __future__ import annotations

from collections import deque
import datetime
import logging
import os
import threading
import time
from typing import Any, Deque, Dict, Optional, Tuple

import httpx

from backend.app.config import settings
from backend.app.services.provider_diagnostics import provider_error

logger = logging.getLogger("pluto.health_telemetry")


def _utcnow_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


class HealthTelemetry:
    """Tracks provider availability and fallback counters in-process (feeds Prometheus in P7)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.llm_calls_total = 0
        self.llm_fallbacks_total = 0
        self.asr_calls_total = 0
        self.asr_fallbacks_total = 0
        self.retrieval_fallbacks_total = 0
        self._llm_events_1h: Deque[Tuple[float, bool]] = deque()
        self._asr_events_1h: Deque[Tuple[float, bool]] = deque()
        self.circuit_breaker_state: str = "closed"
        self.embedding_backend = "unknown"
        self.llm_ok: Optional[bool] = None
        self.llm_check_error: Optional[str] = None
        self.llm_available_models_count: int = 0
        self.asr_ok: Optional[bool] = None
        self.asr_check_error: Optional[str] = None
        self.startup_check_at: Optional[str] = None

    @staticmethod
    def _prune_window(events: Deque[Tuple[float, bool]], now: float, window_sec: float = 3600.0) -> None:
        cutoff = now - window_sec
        while events and events[0][0] < cutoff:
            events.popleft()

    def _bump_shared(self, metric_key: str, delta: int = 1) -> None:
        """Persist counter increment to shared provider_runtime_metrics table (best-effort)."""
        try:
            from backend.app.db.database import SessionLocal
            from backend.app.services.llm_budget import increment_shared_metric
            with SessionLocal() as db:
                increment_shared_metric(db, metric_key, delta)
        except Exception:
            pass

    def record_retrieval_fallback(self) -> None:
        with self._lock:
            self.retrieval_fallbacks_total += 1
        self._bump_shared("retrieval_fallbacks_total")

    def record_llm_call(self, *, used_fallback: bool = False) -> None:
        now = time.monotonic()
        with self._lock:
            self.llm_calls_total += 1
            if used_fallback:
                self.llm_fallbacks_total += 1
            self._llm_events_1h.append((now, bool(used_fallback)))
            self._prune_window(self._llm_events_1h, now)
        self._bump_shared("llm_calls_total")
        if used_fallback:
            self._bump_shared("llm_fallbacks_total")

    def record_asr_call(self, *, used_fallback: bool = False) -> None:
        now = time.monotonic()
        with self._lock:
            self.asr_calls_total += 1
            if used_fallback:
                self.asr_fallbacks_total += 1
            self._asr_events_1h.append((now, bool(used_fallback)))
            self._prune_window(self._asr_events_1h, now)
        self._bump_shared("asr_calls_total")
        if used_fallback:
            self._bump_shared("asr_fallbacks_total")

    def set_circuit_breaker_state(self, state: str) -> None:
        with self._lock:
            self.circuit_breaker_state = state

    def set_embedding_backend(self, backend: str) -> None:
        with self._lock:
            self.embedding_backend = backend

    def check_llm_models_sync(self, timeout_seconds: float = 8.0) -> Dict[str, Any]:
        """Query provider /models endpoint and verify configured LLM_MODEL exists (never logs keys)."""
        from backend.app.services.llm_client import LLMClient
        endpoint, api_key, model_name = LLMClient._resolve_cloud_llm_config()
        checked_at = _utcnow_iso()

        if endpoint and api_key:
            models_url = endpoint.replace("/chat/completions", "").rstrip("/") + "/models"
            try:
                with httpx.Client(timeout=timeout_seconds) as client:
                    resp = client.get(models_url, headers={"Authorization": f"Bearer {api_key}"})
                if resp.status_code != 200:
                    err = f"HTTP {resp.status_code} from provider /models"
                    with self._lock:
                        self.llm_ok = False
                        self.llm_check_error = err
                        self.llm_available_models_count = 0
                        self.startup_check_at = checked_at
                    logger.warning("LLM startup /models check failed: %s", err)
                    return {"llm_ok": False, "error": err, "checked_at": checked_at}

                data = resp.json().get("data") or []
                model_ids = [str(item.get("id", "")) for item in data if isinstance(item, dict)]
                found = model_name in model_ids
                err = None if found else f"Configured model '{model_name}' not listed by provider"
                with self._lock:
                    self.llm_ok = found
                    self.llm_check_error = err
                    self.llm_available_models_count = len(model_ids)
                    self.startup_check_at = checked_at
                if not found:
                    logger.error("LLM startup check: %s (available=%d)", err, len(model_ids))
                else:
                    logger.info("LLM startup check OK: model='%s' present (%d models)", model_name, len(model_ids))
                return {
                    "llm_ok": found,
                    "configured_model": model_name,
                    "available_models_count": len(model_ids),
                    "error": err,
                    "checked_at": checked_at,
                }
            except Exception as exc:
                err = provider_error(exc)
                with self._lock:
                    self.llm_ok = False
                    self.llm_check_error = err
                    self.startup_check_at = checked_at
                logger.warning("LLM startup /models check error: %s", err)
                return {"llm_ok": False, "error": err, "checked_at": checked_at}

        # Local Ollama fallback check (no cloud endpoint/key configured)
        try:
            ollama_url = settings.OLLAMA_BASE_URL.rstrip("/") + "/api/tags"
            with httpx.Client(timeout=min(timeout_seconds, 3.0)) as client:
                resp = client.get(ollama_url)
            if resp.status_code == 200:
                models = [m.get("name", "") for m in (resp.json().get("models") or [])]
                ok = len(models) > 0
                with self._lock:
                    self.llm_ok = ok
                    self.llm_check_error = None if ok else "No local Ollama models installed"
                    self.llm_available_models_count = len(models)
                    self.startup_check_at = checked_at
                return {"llm_ok": ok, "configured_model": model_name, "available_models_count": len(models), "checked_at": checked_at}
        except Exception as exc:
            err = f"No cloud LLM key configured and local Ollama unreachable ({type(exc).__name__})"
            with self._lock:
                self.llm_ok = False
                self.llm_check_error = err
                self.startup_check_at = checked_at
            return {"llm_ok": False, "error": err, "checked_at": checked_at}

        with self._lock:
            self.llm_ok = False
            self.llm_check_error = "No LLM provider configured"
            self.startup_check_at = checked_at
        return {"llm_ok": False, "error": "No LLM provider configured", "checked_at": checked_at}

    def _infer_asr_status(self) -> tuple[bool, str, Optional[str]]:
        provider = (getattr(settings, "ASR_PROVIDER", "auto") or "auto").strip().lower()
        has_deepgram = bool(getattr(settings, "DEEPGRAM_API_KEY", "") or os.environ.get("DEEPGRAM_API_KEY", ""))
        has_groq = settings.GROQ_WHISPER_ENABLED and bool(getattr(settings, "GROQ_API_KEY", "") or os.environ.get("GROQ_API_KEY", "") or settings.LLM_API_KEY)
        has_assembly = bool(getattr(settings, "ASSEMBLYAI_API_KEY", "") or os.environ.get("ASSEMBLYAI_API_KEY", ""))
        has_faster_whisper = False
        try:
            import importlib.util
            has_faster_whisper = importlib.util.find_spec("faster_whisper") is not None
        except Exception:
            has_faster_whisper = False

        if provider == "deepgram":
            return has_deepgram, provider, None if has_deepgram else "DEEPGRAM_API_KEY not configured"
        if provider == "groq":
            return has_groq, provider, None if has_groq else "GROQ_API_KEY not configured"
        if provider == "assemblyai":
            return has_assembly, provider, None if has_assembly else "ASSEMBLYAI_API_KEY not configured"
        if provider in ("faster_whisper", "local"):
            return has_faster_whisper, provider, None if has_faster_whisper else "faster_whisper not installed"

        # auto
        ok = has_deepgram or has_groq or has_assembly or has_faster_whisper
        err = None if ok else "No ASR provider key or faster_whisper available"
        return ok, provider, err

    def snapshot(self) -> Dict[str, Any]:
        asr_ok, asr_provider, asr_err = self._infer_asr_status()
        from backend.app.services.llm_client import LLMClient
        endpoint, key, llm_model = LLMClient._resolve_cloud_llm_config()
        llm_provider = "cloud_openai_compat" if endpoint and key else "ollama_local"
        now = time.monotonic()
        with self._lock:
            self._prune_window(self._llm_events_1h, now)
            self._prune_window(self._asr_events_1h, now)
            llm_calls = self.llm_calls_total
            llm_fb = self.llm_fallbacks_total
            asr_calls = self.asr_calls_total
            asr_fb = self.asr_fallbacks_total
            llm_1h_total = len(self._llm_events_1h)
            llm_1h_fb = sum(1 for _t, fb in self._llm_events_1h if fb)
            asr_1h_total = len(self._asr_events_1h)
            asr_1h_fb = sum(1 for _t, fb in self._asr_events_1h if fb)
            cb_state = self.circuit_breaker_state
            emb_backend = self.embedding_backend
            retrieval_fb = self.retrieval_fallbacks_total
            llm_ok = self.llm_ok
            llm_err = self.llm_check_error
            llm_models_count = self.llm_available_models_count
            checked_at = self.startup_check_at

        llm_1h_rate = round(llm_1h_fb / llm_1h_total, 4) if llm_1h_total > 0 else 0.0
        asr_1h_rate = round(asr_1h_fb / asr_1h_total, 4) if asr_1h_total > 0 else 0.0

        return {
            "environment": settings.ENVIRONMENT,
            "llm_ok": llm_ok,
            "llm_provider": llm_provider,
            "llm_model": llm_model,
            "llm_available_models_count": llm_models_count,
            "llm_error": llm_err,
            "circuit_breaker_state": cb_state,
            "asr_ok": asr_ok,
            "asr_provider": asr_provider,
            "asr_error": asr_err,
            "embedding_backend": emb_backend,
            "fallback_rate_last_1h": llm_1h_rate,
            "asr_fallback_rate_last_1h": asr_1h_rate,
            "rate_limit_backend": getattr(settings, "RATE_LIMIT_BACKEND", "memory"),
            "fallback_counts": {
                "retrieval_fallbacks_total": retrieval_fb,
                "llm_calls_total": llm_calls,
                "llm_fallbacks_total": llm_fb,
                "llm_fallback_rate": round(llm_fb / llm_calls, 4) if llm_calls > 0 else 0.0,
                "llm_calls_last_1h": llm_1h_total,
                "llm_fallbacks_last_1h": llm_1h_fb,
                "llm_fallback_rate_last_1h": llm_1h_rate,
                "asr_calls_total": asr_calls,
                "asr_fallbacks_total": asr_fb,
                "asr_fallback_rate": round(asr_fb / asr_calls, 4) if asr_calls > 0 else 0.0,
                "asr_calls_last_1h": asr_1h_total,
                "asr_fallbacks_last_1h": asr_1h_fb,
                "asr_fallback_rate_last_1h": asr_1h_rate,
            },
            "startup_check_at": checked_at,
        }


health_telemetry = HealthTelemetry()
