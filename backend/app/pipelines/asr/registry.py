"""ASR provider registry and factory for PLUTO vProctor.

Selects the best available provider from centralized settings and environment.
"""
from __future__ import annotations

import os
from typing import Optional

from backend.app.config import settings
from backend.app.pipelines.asr import ASRProvider
from backend.app.pipelines.asr.faster_whisper_provider import FasterWhisperASRProvider

# Lazy-loaded singleton instances
_provider_cache: dict[str, ASRProvider] = {}


def clear_asr_provider_cache() -> None:
    """Clear cached ASR provider singletons (useful in tests or config reload)."""
    _provider_cache.clear()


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


def get_asr_provider(preferred: Optional[str] = None) -> ASRProvider:
    """Return the best available ASR provider.

    Selection priority:
    1. Explicit `preferred` argument.
    2. `settings.ASR_PROVIDER` (loaded from `.env` / environment).
    3. Auto-detect: Deepgram -> Groq Whisper -> Zoho QuickML Zia STT -> AssemblyAI -> local Faster-Whisper.
    """
    provider_name = (preferred or settings.ASR_PROVIDER or os.environ.get("ASR_PROVIDER", "auto")).strip().lower()

    if provider_name in _provider_cache:
        return _provider_cache[provider_name]

    if provider_name == "auto":
        if (settings.DEEPGRAM_API_KEY or os.environ.get("DEEPGRAM_API_KEY", "")).strip():
            provider_name = "deepgram"
        elif _has_groq_key():
            provider_name = "groq"
        elif _has_zoho_quickml_stt():
            provider_name = "zoho_quickml"
        elif (settings.ASSEMBLYAI_API_KEY or os.environ.get("ASSEMBLYAI_API_KEY", "")).strip():
            provider_name = "assemblyai"
        else:
            provider_name = "faster_whisper"

    if provider_name == "deepgram":
        try:
            from backend.app.pipelines.asr.deepgram_provider import DeepgramASRProvider
            provider = DeepgramASRProvider()
            if provider.is_available():
                _provider_cache[provider_name] = provider
                return provider
        except ImportError:
            pass
        provider_name = "faster_whisper"

    if provider_name == "groq":
        try:
            from backend.app.pipelines.asr.groq_whisper_provider import GroqWhisperASRProvider
            provider = GroqWhisperASRProvider()
            if provider.is_available():
                _provider_cache[provider_name] = provider
                return provider
        except ImportError:
            pass
        provider_name = "faster_whisper"

    if provider_name == "zoho_quickml":
        try:
            from backend.app.pipelines.asr.zoho_quickml_provider import ZohoQuickMLASRProvider
            provider = ZohoQuickMLASRProvider()
            if provider.is_available():
                _provider_cache[provider_name] = provider
                return provider
        except ImportError:
            pass
        provider_name = "faster_whisper"

    if provider_name == "assemblyai":
        try:
            from backend.app.pipelines.asr.assemblyai_provider import AssemblyAIASRProvider
            provider = AssemblyAIASRProvider()
            if provider.is_available():
                _provider_cache[provider_name] = provider
                return provider
        except ImportError:
            pass
        provider_name = "faster_whisper"

    if "faster_whisper" not in _provider_cache:
        _provider_cache["faster_whisper"] = FasterWhisperASRProvider()
    return _provider_cache["faster_whisper"]
