"""Benchmark faster-whisper models (base.en vs small.en vs distil-large-v3) on CPU int8.

Reports WER (when reference transcript available), filler-word detection counts,
processing seconds per audio minute, and process RSS (MB) when psutil is installed.
Does NOT modify WHISPER_MODEL_SIZE default in config.py.
"""
from __future__ import annotations

import argparse
import tempfile
import re
import time
from pathlib import Path
from typing import List

import numpy as np
from scipy.io import wavfile

def extract_wav_16k(media_path: Path, out_wav: Path) -> float:
    import av

    with av.open(str(media_path)) as container:
        stream = next((s for s in container.streams if s.type == "audio"), None)
        if stream is None:
            raise ValueError("No audio stream")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        chunks = [rf.to_ndarray() for frame in container.decode(stream) for rf in resampler.resample(frame)]
        chunks.extend(rf.to_ndarray() for rf in resampler.resample(None))
    if not chunks:
        raise ValueError("Empty audio stream")
    pcm = np.concatenate(chunks, axis=1).reshape(-1)
    wavfile.write(str(out_wav), 16000, pcm)
    return len(pcm) / 16000.0


def compute_wer(ref: str, hyp: str) -> float:
    r = re.findall(r"[a-z0-9']+", ref.lower())
    h = re.findall(r"[a-z0-9']+", hyp.lower())
    if not r:
        return 0.0
    dp = [[0] * (len(h) + 1) for _ in range(len(r) + 1)]
    for i in range(len(r) + 1):
        dp[i][0] = i
    for j in range(len(h) + 1):
        dp[0][j] = j
    for i in range(1, len(r) + 1):
        for j in range(1, len(h) + 1):
            cost = 0 if r[i - 1] == h[j - 1] else 1
            dp[i][j] = min(dp[i - 1][j] + 1, dp[i][j - 1] + 1, dp[i - 1][j - 1] + cost)
    return round(dp[len(r)][len(h)] / float(len(r)) * 100.0, 2)


def benchmark_model(model_name: str, wav_path: Path, dur_sec: float, ref_text: str = "") -> dict:
    from faster_whisper import WhisperModel

    try:
        import psutil
    except ImportError:
        proc = None
    else:
        proc = psutil.Process()
    rss_before = proc.memory_info().rss / (1024 * 1024) if proc else None
    t0 = time.perf_counter()
    model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=4)
    load_sec = time.perf_counter() - t0

    t1 = time.perf_counter()
    sr, audio_data = wavfile.read(str(wav_path))
    if audio_data.dtype == np.int16:
        samples = audio_data.astype(np.float32) / 32768.0
    else:
        samples = audio_data.astype(np.float32)
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    if sr != 16000:
        raise ValueError(f"Expected 16kHz mono wav, got {sr}Hz")
    segments, _info = model.transcribe(
        samples,
        language="en",
        word_timestamps=True,
        vad_filter=True,
        condition_on_previous_text=False,
        beam_size=2,
    )
    words: List[str] = []
    texts: List[str] = []
    for seg in segments:
        texts.append(seg.text.strip())
        if seg.words:
            for w in seg.words:
                clean = re.sub(r"[^\w']", "", w.word.strip().lower())
                if clean:
                    words.append(clean)
    transcribe_sec = time.perf_counter() - t1
    rss_after = proc.memory_info().rss / (1024 * 1024) if proc else None
    full_text = " ".join(texts).strip()
    fillers = sum(1 for w in words if w in {"um", "uh", "erm", "hmm"})
    sec_per_min = (transcribe_sec / max(dur_sec / 60.0, 1e-6))
    return {
        "model": model_name,
        "load_sec": round(load_sec, 2),
        "transcribe_sec": round(transcribe_sec, 2),
        "sec_per_audio_min": round(sec_per_min, 2),
        "est_10min_sec": round(sec_per_min * 10.0, 1),
        "rss_delta_mb": round(rss_after - rss_before, 1) if proc else None,
        "rss_total_mb": round(rss_after, 1) if proc else None,
        "word_count": len(words),
        "hard_fillers": fillers,
        "wer_pct": compute_wer(ref_text, full_text) if ref_text else None,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--media", type=Path, required=True, help="Path to .webm or .wav file")
    parser.add_argument("--models", nargs="+", default=["base.en", "small.en", "distil-large-v3"])
    parser.add_argument("--ref-text", type=str, default="")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="pluto-benchmark-") as work:
        if args.media.suffix.lower() == ".wav":
            rate, samples = wavfile.read(str(args.media))
            if rate == 16000 and samples.ndim == 1:
                dur_sec = len(samples) / float(rate)
                target_wav = args.media
            else:
                target_wav = Path(work) / "audio.wav"
                dur_sec = extract_wav_16k(args.media, target_wav)
        else:
            target_wav = Path(work) / "audio.wav"
            dur_sec = extract_wav_16k(args.media, target_wav)
        if dur_sec <= 0:
            raise ValueError("Empty audio stream")
        print(f"Benchmarking {dur_sec:.2f}s on CPU int8 (4 threads)...")
        for m in args.models:
            print(benchmark_model(m, target_wav, dur_sec, args.ref_text))


if __name__ == "__main__":
    main()
