#!/usr/bin/env python3
"""Opt-in live Deepgram Nova-2 smoke test (MAX 30 seconds of audio, skipped in CI).

Usage (only after placing benchmark_ref.webm or benchmark_ref.wav in storage/benchmarks/):
    backend\\.venv\\Scripts\\python.exe scripts\\smoke_deepgram_live.py --media storage/benchmarks/benchmark_ref.webm

Safety:
- Never prints or logs DEEPGRAM_API_KEY.
- Refuses to send more than 30.0 seconds of audio (trims to first 30 s into a temp WAV).
- Reports word timestamps, detected filler words, transcript excerpt, and estimated USD cost.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

import numpy as np
from scipy.io import wavfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.app.config import settings
from backend.app.pipelines.asr.deepgram_provider import DeepgramASRProvider
from backend.app.services.asr_budget import estimate_asr_cost_usd

MAX_SECONDS = 30.0
FILLER_TOKENS = {"um", "uh", "er", "erm", "ah", "hmm"}


def _prepare_wav_30s(media_path: Path, out_wav: Path) -> float:
    if media_path.suffix.lower() == ".wav":
        rate, samples = wavfile.read(str(media_path))
        max_samples = int(rate * MAX_SECONDS)
        if len(samples) > max_samples:
            samples = samples[:max_samples]
        wavfile.write(str(out_wav), rate, samples)
        return len(samples) / float(rate)

    import av

    with av.open(str(media_path)) as container:
        stream = next((s for s in container.streams if s.type == "audio"), None)
        if stream is None:
            raise ValueError("No audio stream found in media file.")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        chunks = []
        total = 0
        limit = int(16000 * MAX_SECONDS)
        for frame in container.decode(stream):
            for rf in resampler.resample(frame):
                arr = rf.to_ndarray().reshape(-1)
                remaining = limit - total
                if remaining <= 0:
                    break
                if len(arr) > remaining:
                    arr = arr[:remaining]
                chunks.append(arr)
                total += len(arr)
            if total >= limit:
                break
    if not chunks:
        raise ValueError("Empty audio stream.")
    pcm = np.concatenate(chunks)
    wavfile.write(str(out_wav), 16000, pcm)
    return len(pcm) / 16000.0


def main() -> int:
    parser = argparse.ArgumentParser(description="Opt-in Deepgram live smoke test (<= 30s audio).")
    parser.add_argument(
        "--media",
        type=Path,
        default=Path("storage/benchmarks/benchmark_ref.webm"),
        help="Path to .webm or .wav file (trimmed to 30s max).",
    )
    args = parser.parse_args()

    if not args.media.exists():
        print(f"MISSING_FILE: {args.media}")
        return 2

    provider = DeepgramASRProvider()
    if not provider.is_available():
        print("DEEPGRAM_API_KEY is not configured; refusing to call Deepgram.")
        return 1

    with tempfile.TemporaryDirectory(prefix="pluto-dg-smoke-") as tmp:
        out_wav = Path(tmp) / "clip_30s.wav"
        dur_sec = _prepare_wav_30s(args.media, out_wav)
        res = provider.transcribe(out_wav, language="en")

    fillers = [w for w in res.words if w.text in FILLER_TOKENS]
    est_cost = estimate_asr_cost_usd("deepgram", dur_sec)
    print(f"Provider: {res.provider_name} (model={getattr(settings, 'DEEPGRAM_MODEL', 'nova-2')})")
    print(f"Clip duration sent: {dur_sec:.2f}s (cap={MAX_SECONDS:.1f}s)")
    print(f"Estimated cost: ${est_cost:.6f} USD")
    print(f"Word count: {len(res.words)}")
    print(f"Fillers detected ({len(fillers)}): {[(w.text, w.start, w.end) for w in fillers]}")
    print(f"First 10 words with timestamps: {[(w.text, w.start, w.end) for w in res.words[:10]]}")
    print(f"Transcript: {res.full_text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
