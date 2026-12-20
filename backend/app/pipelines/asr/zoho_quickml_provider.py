"""Zoho Catalyst QuickML Zia Speech-to-Text ASR provider for PLUTO vProctor.

Calls the verified QuickML Zia pre-trained synchronous STT endpoint:
`POST https://api.catalyst.zoho.in/quickml/api/v1/project/{project_id}/models/zia/speech/transcribe/sync?languageCode={code}`

Authentication requires an OAuth token with scope `QuickML.deployment.READ`,
provided either directly via `QML_STT_ACCESS_TOKEN` or refreshed automatically
via `QML_OAUTH_REFRESH_TOKEN` + `QML_OAUTH_CLIENT_ID` + `QML_OAUTH_CLIENT_SECRET`.
"""
from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from backend.app.config import settings
from backend.app.pipelines.asr import (
    ASRProvider,
    Segment,
    TranscriptionResult,
    Word,
    WordSource,
)
from backend.app.pipelines.asr.groq_whisper_provider import is_whisper_hallucination

_TOKEN_LOCK = threading.Lock()
_CACHED_TOKEN: Dict[str, Any] = {"access_token": "", "expires_at": 0.0}

_SUPPORTED_LANGS = {"en", "hi", "es", "de", "fr", "it", "nl", "pt", "ru"}


class ZohoQuickMLASRProvider(ASRProvider):
    """Hosted ASR provider backed by Zoho Catalyst QuickML Zia Speech-to-Text."""

    def __init__(
        self,
        *,
        project_id: Optional[str] = None,
        org_id: Optional[str] = None,
        base_url: Optional[str] = None,
        access_token: Optional[str] = None,
        refresh_token: Optional[str] = None,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        accounts_url: Optional[str] = None,
    ):
        self.project_id = (project_id or settings.QML_PROJECT_ID or os.environ.get("QML_PROJECT_ID", "")).strip()
        self.org_id = (org_id or settings.QML_ORG_ID or os.environ.get("QML_ORG_ID", "")).strip()
        self.base_url = (base_url or settings.QML_STT_BASE_URL or "https://api.catalyst.zoho.in").rstrip("/")
        self.static_access_token = (
            access_token or settings.QML_STT_ACCESS_TOKEN or os.environ.get("QML_STT_ACCESS_TOKEN", "")
        ).strip()
        self.refresh_token = (
            refresh_token or settings.QML_OAUTH_REFRESH_TOKEN or os.environ.get("QML_OAUTH_REFRESH_TOKEN", "")
        ).strip()
        self.client_id = (client_id or settings.QML_OAUTH_CLIENT_ID or os.environ.get("QML_OAUTH_CLIENT_ID", "")).strip()
        self.client_secret = (
            client_secret or settings.QML_OAUTH_CLIENT_SECRET or os.environ.get("QML_OAUTH_CLIENT_SECRET", "")
        ).strip()
        self.accounts_url = (accounts_url or settings.QML_ACCOUNTS_URL or "https://accounts.zoho.in").rstrip("/")

    @property
    def name(self) -> str:
        return "zoho_quickml"

    def is_available(self) -> bool:
        has_project = bool(self.project_id and self.org_id)
        has_static = bool(self.static_access_token)
        has_oauth = bool(self.refresh_token and self.client_id and self.client_secret)
        return has_project and (has_static or has_oauth)

    def _get_access_token(self) -> str:
        if self.static_access_token:
            return self.static_access_token

        now = time.time()
        with _TOKEN_LOCK:
            if _CACHED_TOKEN["access_token"] and now < float(_CACHED_TOKEN["expires_at"]) - 60.0:
                return str(_CACHED_TOKEN["access_token"])

            with httpx.Client(timeout=20.0) as client:
                resp = client.post(
                    f"{self.accounts_url}/oauth/v2/token",
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": self.refresh_token,
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                    },
                )
                resp.raise_for_status()
                data = resp.json()

            token = str(data.get("access_token") or "").strip()
            if not token:
                raise RuntimeError("Zoho OAuth refresh failed to return an access_token.")
            expires_in = float(data.get("expires_in", 3600) or 3600)
            _CACHED_TOKEN["access_token"] = token
            _CACHED_TOKEN["expires_at"] = now + expires_in
            return token

    def transcribe(
        self,
        audio_path: Path,
        *,
        language: str = "en",
        keywords: Optional[List[str]] = None,
        initial_prompt: Optional[str] = None,
    ) -> TranscriptionResult:
        """Transcribe audio file via Zoho Catalyst QuickML Zia synchronous STT API."""
        if not self.is_available():
            raise RuntimeError("Zoho QuickML STT credentials (QML_PROJECT_ID, QML_ORG_ID, and OAuth token) are not set.")

        lang_code = (language or "en").split("-")[0].strip().lower()
        if lang_code not in _SUPPORTED_LANGS:
            lang_code = "en"

        token = self._get_access_token()
        url = f"{self.base_url}/quickml/api/v1/project/{self.project_id}/models/zia/speech/transcribe/sync"
        headers = {
            "CATALYST-ORG": self.org_id,
            "Authorization": f"Zoho-oauthtoken {token}",
        }
        ext = audio_path.suffix.lower()
        mime_map = {
            ".wav": "audio/wav",
            ".mp3": "audio/mpeg",
            ".opus": "audio/opus",
            ".m4a": "audio/mp4",
            ".flac": "audio/flac",
        }
        mime = mime_map.get(ext, "audio/wav")

        with open(audio_path, "rb") as f:
            files = {"file": (audio_path.name, f.read(), mime)}

        with httpx.Client(timeout=60.0) as client:
            resp = client.post(url, params={"languageCode": lang_code}, headers=headers, files=files)
            resp.raise_for_status()
            payload: Dict[str, Any] = resp.json()

        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        raw_transcript = str(data.get("transcription_result") or data.get("transcript") or "").strip()
        full_text = "" if is_whisper_hallucination(raw_transcript) else raw_transcript

        raw_words = data.get("words") or []
        words: List[Word] = []
        for w in raw_words:
            raw_token = str(w.get("word") or "").strip()
            clean_text = re.sub(r"[^\w']", "", raw_token.lower())
            if not clean_text:
                continue
            words.append(
                Word(
                    text=clean_text,
                    start=round(float(w.get("start_time", w.get("start", 0.0)) or 0.0), 3),
                    end=round(float(w.get("end_time", w.get("end", 0.0)) or 0.0), 3),
                    confidence=round(float(w.get("confidence", 1.0) or 1.0), 3),
                    source=WordSource.ASR,
                )
            )

        duration = words[-1].end if words else 0.0
        segments = [
            Segment(
                text=full_text,
                start=words[0].start if words else 0.0,
                end=duration,
                words=words,
                avg_logprob=0.0,
                no_speech_prob=0.0,
                language=lang_code,
            )
        ] if full_text else []

        return TranscriptionResult(
            segments=segments,
            full_text=full_text,
            words=words,
            duration_sec=round(duration, 2),
            provider_name=self.name,
            metadata={"language": lang_code, "endpoint": "zia/speech/transcribe/sync"},
        )
