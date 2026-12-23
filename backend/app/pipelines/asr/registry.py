"""ASR provider registry, ordered failover chain, and budget-aware transcription for PLUTO vProctor.

Policy (No-Paid-Spend Pivot):
- `ASR_PROVIDER_ORDER` env controls the failover order (default: `"deepgram,faster_whisper"`).
- Groq Whisper is OFF unless `GROQ_WHISPER_ENABLED=true` AND `GROQ_API_KEY` is configured.
- Zoho QuickML Zia STT is optional and restricted to non-English audio unless explicitly requested
  (public QuickML docs do not guarantee native word timestamps or filler-word detection).
- Deepgram budget guard skips Deepgram automatically at 100% of `DEEPGRAM_BUDGET_USD`, and any
  HTTP 401/402/429/5xx or outage fails over cleanly to the next provider (typically `faster_whisper`).
"""
from __future__ import annotations

import logging
import os
import wave
from pathlib import Path
from typing import Any, List, Optional

import httpx

from backend.app.config import settings
from backend.app.services.provider_diagnostics import provider_error
from backend.app.pipelines.asr import ASRProvider, TranscriptionResult
from backend.app.pipelines.asr.faster_whisper_provider import FasterWhisperASRProvider

logger = logging.getLogger("pluto.asr_registry")

# Lazy-loaded singleton instances
_provider_cache: dict[str, ASRProvider] = {}

_FAILOVER_STATUS_CODES = {401, 402, 403, 429, 500, 502, 503, 504}


def clear_asr_provider_cache() -> None:
    """Clear cached ASR provider singletons (useful in tests or config reload)."""
    _provider_cache.clear()


def _has_deepgram_key() -> bool:
    return bool((settings.DEEPGRAM_API_KEY or os.environ.get("DEEPGRAM_API_KEY", "")).strip())


def _has_groq_key() -> bool:
    if (settings.GROQ_API_KEY or os.environ.get("GROQ_API_KEY", "")).strip():
        return True
    if "groq.com" in (settings.LLM_ENDPOINT or "").lower() and (settings.LLM_API_KEY or "").strip():
        return True
    return False


def _has_zoho_quickml_stt() -> bool:
    has_proj = bool((settings.QML_PROJECT_ID or os.environ.get("QML_PROJECT_ID", "")).strip())
    has_org = bool((settings.QML_ORG_ID or os.environ.get("QML_ORG_ID", "")).strip())
    has_tok = bool((settings.QML_STT_ACCESS_TOKEN or os.environ.get("QML_STT_ACCESS_TOKEN", "")).strip())
    has_oauth = bool(
        (settings.QML_OAUTH_REFRESH_TOKEN or os.environ.get("QML_OAUTH_REFRESH_TOKEN", "")).strip()
        and (settings.QML_OAUTH_CLIENT_ID or os.environ.get("QML_OAUTH_CLIENT_ID", "")).strip()
        and (settings.QML_OAUTH_CLIENT_SECRET or os.environ.get("QML_OAUTH_CLIENT_SECRET", "")).strip()
    )
    return has_proj and has_org and (has_tok or has_oauth)


def _instantiate_provider(name: str) -> Optional[ASRProvider]:
    key = name.strip().lower()
    if key == "local":
        key = "faster_whisper"

    if key in _provider_cache:
        return _provider_cache[key]

    try:
        if key == "deepgram":
            if not _has_deepgram_key():
                return None
            from backend.app.pipelines.asr.deepgram_provider import DeepgramASRProvider
            p = DeepgramASRProvider()
            if p.is_available():
                _provider_cache[key] = p
                return p
            return None

        if key == "groq":
            if not bool(getattr(settings, "GROQ_WHISPER_ENABLED", False)) or not _has_groq_key():
                return None
            from backend.app.pipelines.asr.groq_whisper_provider import GroqWhisperASRProvider
            p = GroqWhisperASRProvider()
            if p.is_available():
                _provider_cache[key] = p
                return p
            return None

        if key == "zoho_quickml":
            if not _has_zoho_quickml_stt():
                return None
            from backend.app.pipelines.asr.zoho_quickml_provider import ZohoQuickMLASRProvider
            p = ZohoQuickMLASRProvider()
            if p.is_available():
                _provider_cache[key] = p
                return p
            return None

        if key == "assemblyai":
            if not (settings.ASSEMBLYAI_API_KEY or os.environ.get("ASSEMBLYAI_API_KEY", "")).strip():
                return None
            from backend.app.pipelines.asr.assemblyai_provider import AssemblyAIASRProvider
            p = AssemblyAIASRProvider()
            if p.is_available():
                _provider_cache[key] = p
                return p
            return None

        if key == "faster_whisper":
            p = FasterWhisperASRProvider()
            _provider_cache[key] = p
            return p
    except ImportError:
        return None
    return None


def parse_asr_provider_order(raw: Optional[str] = None) -> List[str]:
    """Parse comma-separated ASR_PROVIDER_ORDER cleanly, deduplicating while preserving order."""
    value = raw if raw is not None else getattr(settings, "ASR_PROVIDER_ORDER", "deepgram,faster_whisper")
    seen = set()
    ordered: List[str] = []
    for part in str(value or "").split(","):
        norm = part.strip().lower()
        if norm == "local":
            norm = "faster_whisper"
        if norm and norm not in seen:
            seen.add(norm)
            ordered.append(norm)
    if not ordered:
        ordered = ["faster_whisper"]
    return ordered


def get_asr_provider_chain(
    preferred: Optional[str] = None,
    *,
    language: str = "en",
    db: Optional[Any] = None,
) -> List[ASRProvider]:
    """Build ordered list of eligible ASR providers honoring env order, gates, and Deepgram budget."""
    explicit = (preferred or "").strip().lower()
    if not explicit:
        cfg_pref = (settings.ASR_PROVIDER or os.environ.get("ASR_PROVIDER", "auto")).strip().lower()
        explicit = "" if cfg_pref in ("", "auto") else cfg_pref

    lang_norm = (language or "en").split("-")[0].strip().lower()
    candidates = parse_asr_provider_order()
    if explicit:
        if explicit == "local":
            explicit = "faster_whisper"
        candidates = [explicit] + [c for c in candidates if c != explicit]
    elif "faster_whisper" not in candidates:
        candidates.append("faster_whisper")

    from backend.app.services.asr_budget import is_deepgram_budget_exhausted

    chain: List[ASRProvider] = []
    for name in candidates:
        if name == "zoho_quickml" and lang_norm == "en" and explicit != "zoho_quickml":
            logger.info("Skipping zoho_quickml for English audio (no guaranteed word timestamps/fillers).")
            continue
        if name == "deepgram" and db is not None and is_deepgram_budget_exhausted(db):
            logger.warning("Deepgram budget exhausted (100%%); skipping Deepgram in favor of fallback ASR.")
            continue
        provider = _instantiate_provider(name)
        if provider is not None:
            chain.append(provider)

    if not chain:
        chain.append(_instantiate_provider("faster_whisper") or FasterWhisperASRProvider())
    return chain


def get_asr_provider(preferred: Optional[str] = None, *, language: str = "en", db: Optional[Any] = None) -> ASRProvider:
    """Return the highest-priority eligible ASR provider."""
    chain = get_asr_provider_chain(preferred=preferred, language=language, db=db)
    return chain[0]


def _should_failover(exc: Exception) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in _FAILOVER_STATUS_CODES
    if isinstance(exc, (httpx.RequestError, TimeoutError, ConnectionError, RuntimeError, ImportError, OSError)):
        return True
    return False


def transcribe_with_fallback(
    audio_path: Path,
    *,
    language: str = "en",
    keywords: Optional[List[str]] = None,
    initial_prompt: Optional[str] = None,
    preferred: Optional[str] = None,
    session_id: Optional[str] = None,
    db: Optional[Any] = None,
) -> TranscriptionResult:
    """Transcribe audio across ordered ASR chain with budget check, 401/402/429 failover, and usage logging."""
    from backend.app.services.asr_budget import finish_reservation, record_asr_usage, reserve_deepgram
    from backend.app.services.health_telemetry import health_telemetry

    chain = get_asr_provider_chain(preferred=preferred, language=language, db=db)
    last_exc: Optional[Exception] = None

    for idx, provider in enumerate(chain):
        reservation = None
        if provider.name == "deepgram":
            try:
                with wave.open(str(audio_path), "rb") as wav:
                    seconds = wav.getnframes() / wav.getframerate()
                reservation = reserve_deepgram(db, seconds, session_id)
            except (OSError, EOFError, wave.Error, ZeroDivisionError):
                logger.warning("Cannot measure audio duration for Deepgram credit check.")
            if not reservation:
                last_exc = RuntimeError("Deepgram credit could not be reserved.")
                logger.warning("Skipping Deepgram because credit could not be reserved.")
                continue
        try:
            result = provider.transcribe(
                audio_path,
                language=language,
                keywords=keywords,
                initial_prompt=initial_prompt,
            )
            used_fallback = idx > 0 or (provider.name == "faster_whisper" and "deepgram" in parse_asr_provider_order() and parse_asr_provider_order()[0] == "deepgram" and _has_deepgram_key())
            health_telemetry.record_asr_call(used_fallback=used_fallback)
            if reservation:
                finish_reservation(db, reservation)
            elif db is not None:
                model_used = (
                    getattr(settings, "DEEPGRAM_MODEL", "nova-2")
                    if provider.name == "deepgram"
                    else getattr(settings, "WHISPER_MODEL_SIZE", "base.en")
                    if provider.name == "faster_whisper"
                    else None
                )
                record_asr_usage(
                    db,
                    provider=provider.name,
                    audio_seconds=result.duration_sec,
                    session_id=session_id,
                    model=model_used,
                    status="ok",
                )
            return result
        except Exception as exc:
            last_exc = exc
            logger.warning("ASR provider '%s' failed: %s", provider.name, provider_error(exc))
            if reservation:
                # Outages and timeouts may still be billable. Keep uncertain usage reserved.
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in {401, 402, 403, 429}:
                    finish_reservation(db, reservation, rejected=True)
            elif db is not None:
                record_asr_usage(
                    db,
                    provider=provider.name,
                    audio_seconds=0.0,
                    session_id=session_id,
                    status="fallback" if idx + 1 < len(chain) else "error",
                )
            if idx + 1 < len(chain) and _should_failover(exc):
                logger.info("Failing over ASR from '%s' to '%s'.", provider.name, chain[idx + 1].name)
                continue
            raise

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("No ASR providers available.")
