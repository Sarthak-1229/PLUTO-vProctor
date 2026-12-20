"""Groq Whisper hosted ASR provider for PLUTO vProctor.

Uses Groq's OpenAI-compatible `/audio/transcriptions` endpoint (`whisper-large-v3-turbo`
by default) with word-level timestamps (`verbose_json`), technical keyword prompting,
and hallucination suppression.
"""
from __future__ import annotations

import os
import re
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

_HALLUCINATION_PHRASES = (
    "thank you for watching",
    "thanks for watching",
    "please subscribe",
    "like and subscribe",
    "subtitles by",
    "amara.org",
    "transcribed by",
)


def is_whisper_hallucination(text: str) -> bool:
    """Return True when a segment matches common Whisper silence hallucinations."""
    low = (text or "").strip().lower()
    if not low:
        return True
    if any(p in low for p in _HALLUCINATION_PHRASES):
        return True
    tokens = re.findall(r"[a-z0-9']+", low)
    if len(tokens) >= 6 and len(set(tokens)) == 1:
        return True
    return False


class GroqWhisperASRProvider(ASRProvider):
    """Hosted ASR provider using Groq Whisper (OpenAI-compatible REST API)."""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None, base_url: Optional[str] = None):
        env_groq = (settings.GROQ_API_KEY or os.environ.get("GROQ_API_KEY", "")).strip()
        llm_endpoint = (settings.LLM_ENDPOINT or "").strip().lower()
        llm_key = (settings.LLM_API_KEY or "").strip() if "groq.com" in llm_endpoint else ""
        self.api_key = (api_key or env_groq or llm_key).strip()
        self.model = (model or settings.GROQ_WHISPER_MODEL or "whisper-large-v3-turbo").strip()
        default_base = (settings.LLM_ENDPOINT if "groq.com" in llm_endpoint else "https://api.groq.com/openai/v1").rstrip("/")
        self.api_url = f"{(base_url or default_base).rstrip('/')}/audio/transcriptions"

    @property
    def name(self) -> str:
        return "groq"

    def is_available(self) -> bool:
        return bool(self.api_key)

    def transcribe(
        self,
        audio_path: Path,
        *,
        language: str = "en",
        keywords: Optional[List[str]] = None,
        initial_prompt: Optional[str] = None,
    ) -> TranscriptionResult:
        """Transcribe audio via Groq Whisper API with word-level timestamps."""
        if not self.is_available():
            raise RuntimeError("GROQ_API_KEY (or Groq LLM_API_KEY) is not set.")

        prompt_parts: List[str] = []
        if initial_prompt and initial_prompt.strip():
            prompt_parts.append(initial_prompt.strip())
        if keywords:
            clean_kw = [str(k).strip() for k in keywords[:25] if str(k).strip()]
            if clean_kw:
                prompt_parts.append("Technical terms: " + ", ".join(clean_kw) + ".")
        prompt_str = " ".join(prompt_parts)[:800]

        form_data: List[tuple[str, str]] = [
            ("model", self.model),
            ("language", language),
            ("response_format", "verbose_json"),
            ("temperature", "0"),
            ("timestamp_granularities[]", "word"),
            ("timestamp_granularities[]", "segment"),
        ]
        if prompt_str:
            form_data.append(("prompt", prompt_str))

        headers = {"Authorization": f"Bearer {self.api_key}"}
        mime = "audio/wav" if audio_path.suffix.lower() == ".wav" else "application/octet-stream"

        with open(audio_path, "rb") as f:
            files = {"file": (audio_path.name, f.read(), mime)}

        with httpx.Client(timeout=60.0) as client:
            resp = client.post(self.api_url, headers=headers, data=form_data, files=files)
            resp.raise_for_status()
            data: Dict[str, Any] = resp.json()

        raw_segments = data.get("segments") or []
        valid_text_parts: List[str] = []
        segments: List[Segment] = []
        raw_words = data.get("words") or []

        for seg in raw_segments:
            seg_text = str(seg.get("text") or "").strip()
            if float(seg.get("no_speech_prob", 0.0) or 0.0) > 0.75:
                continue
            if is_whisper_hallucination(seg_text):
                continue
            seg_start = round(float(seg.get("start", 0.0)), 3)
            seg_end = round(float(seg.get("end", 0.0)), 3)
            segments.append(
                Segment(
                    text=seg_text,
                    start=seg_start,
                    end=seg_end,
                    words=[],
                    avg_logprob=round(float(seg.get("avg_logprob", 0.0) or 0.0), 3),
                    no_speech_prob=round(float(seg.get("no_speech_prob", 0.0) or 0.0), 3),
                    language=language,
                )
            )
            valid_text_parts.append(seg_text)

        words: List[Word] = []
        for w in raw_words:
            raw_token = str(w.get("word") or "").strip()
            clean_text = re.sub(r"[^\w']", "", raw_token.lower())
            if not clean_text:
                continue
            words.append(
                Word(
                    text=clean_text,
                    start=round(float(w.get("start", 0.0)), 3),
                    end=round(float(w.get("end", 0.0)), 3),
                    confidence=round(float(w.get("probability", 1.0) or 1.0), 3),
                    source=WordSource.ASR,
                )
            )

        # Attach words to matching segments
        if segments and words:
            for seg in segments:
                seg.words = [w for w in words if seg.start - 0.1 <= w.start <= seg.end + 0.1]

        full_text = " ".join(valid_text_parts).strip()
        if not full_text:
            candidate_full = str(data.get("text") or "").strip()
            full_text = "" if is_whisper_hallucination(candidate_full) else candidate_full

        if not segments and full_text:
            segments.append(
                Segment(
                    text=full_text,
                    start=words[0].start if words else 0.0,
                    end=words[-1].end if words else 0.0,
                    words=words,
                    avg_logprob=0.0,
                    no_speech_prob=0.0,
                    language=language,
                )
            )

        duration = float(data.get("duration", 0.0) or 0.0)
        if duration <= 0.0 and words:
            duration = words[-1].end

        return TranscriptionResult(
            segments=segments,
            full_text=full_text,
            words=words,
            duration_sec=round(duration, 2),
            provider_name=self.name,
            metadata={"model": self.model},
        )
