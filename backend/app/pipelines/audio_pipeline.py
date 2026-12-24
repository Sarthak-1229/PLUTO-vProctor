"""Audio speech-to-text, filler-word detection, pause analysis, and pace evaluation pipeline.

Integrates ASRProvider (FasterWhisper, Deepgram, AssemblyAI), acoustic filled-pause detector,
TTS window exclusion, and DisfluencyEngine.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import av
import numpy as np
from scipy.io import wavfile

# PyAV 14+ compatibility patch for faster-whisper / audio decoding
_orig_av_open = av.open
def _safe_av_open(*args, **kwargs):
    kwargs.pop("metadata_errors", None)
    return _orig_av_open(*args, **kwargs)
av.open = _safe_av_open

from backend.app.config import settings
from backend.app.pipelines.acoustic_filler import detect_acoustic_fillers
from backend.app.pipelines.asr import TranscriptionResult, Word, WordSource
from backend.app.pipelines.asr.registry import get_asr_provider, transcribe_with_fallback
from backend.app.pipelines.disfluency_engine import DisfluencyEngine


class AudioAnalysisPipeline:
    """Audio pipeline extracting 16kHz speech, transcribing via ASR provider,

    detecting acoustic + lexical fillers, pauses, and pacing.
    """

    def __init__(self):
        self.disfluency_engine = DisfluencyEngine()

    @property
    def single_fillers(self) -> Set[str]:
        return self.disfluency_engine.hard_fillers | self.disfluency_engine.soft_fillers

    @property
    def phrase_fillers(self) -> List[str]:
        return self.disfluency_engine.phrase_fillers

    def extract_wav_16k_mono(self, input_path: Path, output_wav_path: Path) -> Path:
        """Demux and resample input media (webm/mp4) to 16 kHz mono PCM WAV using PyAV."""
        container = av.open(str(input_path))
        audio_stream = next((s for s in container.streams if s.type == "audio"), None)
        if not audio_stream:
            container.close()
            raise ValueError(f"No audio stream found in {input_path}")

        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        pcm_chunks = []

        for frame in container.decode(audio_stream):
            resampled_frames = resampler.resample(frame)
            for rf in resampled_frames:
                pcm_chunks.append(rf.to_ndarray())

        container.close()

        if not pcm_chunks:
            data = np.zeros(16000, dtype=np.int16)
        else:
            data = np.concatenate(pcm_chunks, axis=1).squeeze()

        output_wav_path.parent.mkdir(parents=True, exist_ok=True)
        wavfile.write(str(output_wav_path), 16000, data)
        return output_wav_path

    @staticmethod
    def filter_tts_windows(
        words: List[Word],
        tts_windows: Optional[List[Tuple[float, float]]] = None,
    ) -> List[Word]:
        """Exclude words that fall within TTS output playback windows (interviewer voice pickup)."""
        if not tts_windows:
            return words

        filtered: List[Word] = []
        for w in words:
            in_tts = False
            for tts_start, tts_end in tts_windows:
                # If word overlaps significantly (>50% of word duration) with TTS window
                inter_s = max(w.start, tts_start)
                inter_e = min(w.end, tts_end)
                if inter_e > inter_s:
                    overlap_dur = inter_e - inter_s
                    w_dur = max(0.001, w.end - w.start)
                    if (overlap_dur / w_dur) > 0.5:
                        in_tts = True
                        break
            if not in_tts:
                filtered.append(w)
        return filtered

    @staticmethod
    def trim_wav_for_asr(
        wav_path: Path,
        output_wav_path: Path,
        *,
        tts_windows: Optional[List[Tuple[float, float]]] = None,
        silence_rms_threshold: float = 0.008,
        min_silence_sec: float = 0.8,
        frame_ms: int = 50,
    ) -> Tuple[Path, List[Tuple[float, float, float]]]:
        """Drop masked TTS windows & long silent spans before calling paid ASR.

        Returns (trimmed_wav_path, time_map) where each tuple is
        (orig_start_sec, orig_end_sec, trimmed_start_sec).
        """
        sr, data = wavfile.read(str(wav_path))
        if data.ndim > 1:
            mono = data.mean(axis=1)
        else:
            mono = data
        if mono.dtype == np.int16:
            samples_f = mono.astype(np.float32) / 32768.0
            is_i16 = True
        else:
            samples_f = mono.astype(np.float32)
            is_i16 = False

        total_samples = len(samples_f)
        if total_samples == 0:
            wavfile.write(str(output_wav_path), sr, np.zeros(sr // 2, dtype=np.int16))
            return output_wav_path, [(0.0, 0.5, 0.0)]

        frame_len = max(1, int(sr * frame_ms / 1000))
        n_frames = (total_samples + frame_len - 1) // frame_len
        keep_mask = np.ones(n_frames, dtype=bool)

        # Mask TTS windows (interviewer speech)
        if tts_windows:
            for fi in range(n_frames):
                fs = (fi * frame_len) / float(sr)
                fe = min(total_samples, (fi + 1) * frame_len) / float(sr)
                for ts, te in tts_windows:
                    if fe > ts and fs < te:
                        keep_mask[fi] = False
                        break

        # Mark quiet frames and drop only runs >= min_silence_sec
        min_silent_frames = max(1, int(round((min_silence_sec * 1000.0) / frame_ms)))
        silent_flags = np.zeros(n_frames, dtype=bool)
        for fi in range(n_frames):
            if not keep_mask[fi]:
                continue
            s = fi * frame_len
            e = min(total_samples, s + frame_len)
            chunk = samples_f[s:e]
            rms = float(np.sqrt(np.mean(chunk * chunk))) if len(chunk) else 0.0
            if rms < silence_rms_threshold:
                silent_flags[fi] = True

        run_start: Optional[int] = None
        for fi in range(n_frames + 1):
            is_sil = fi < n_frames and silent_flags[fi]
            if is_sil and run_start is None:
                run_start = fi
            elif not is_sil and run_start is not None:
                run_len = fi - run_start
                if run_len >= min_silent_frames:
                    # Keep 1 small pad frame at each edge for natural word onsets
                    drop_s = run_start + 1
                    drop_e = fi - 1
                    if drop_e > drop_s:
                        keep_mask[drop_s:drop_e] = False
                run_start = None

        # Coalesce kept frames into contiguous original spans & build time_map
        kept_chunks: List[np.ndarray] = []
        time_map: List[Tuple[float, float, float]] = []
        trimmed_cursor = 0.0
        span_start: Optional[int] = None

        for fi in range(n_frames + 1):
            kept = fi < n_frames and keep_mask[fi]
            if kept and span_start is None:
                span_start = fi
            elif not kept and span_start is not None:
                s_idx = span_start * frame_len
                e_idx = min(total_samples, fi * frame_len)
                chunk = mono[s_idx:e_idx]
                orig_s = s_idx / float(sr)
                orig_e = e_idx / float(sr)
                time_map.append((orig_s, orig_e, trimmed_cursor))
                kept_chunks.append(chunk)
                trimmed_cursor += (e_idx - s_idx) / float(sr)
                span_start = None

        if not kept_chunks:
            wavfile.write(str(output_wav_path), sr, np.zeros(sr // 2, dtype=np.int16))
            return output_wav_path, []

        combined = np.concatenate(kept_chunks, axis=0)
        if is_i16:
            combined = np.clip(combined, -32768, 32767).astype(np.int16)
        wavfile.write(str(output_wav_path), sr, combined)
        return output_wav_path, time_map

    @staticmethod
    def remap_trimmed_time(t: float, time_map: List[Tuple[float, float, float]]) -> float:
        """Map a timestamp from trimmed audio back to original recording seconds."""
        if not time_map:
            return t
        for orig_s, orig_e, trim_s in time_map:
            trim_dur = orig_e - orig_s
            if t <= trim_s + trim_dur + 1e-6:
                offset = max(0.0, min(trim_dur, t - trim_s))
                return round(orig_s + offset, 3)
        last_orig_s, last_orig_e, last_trim_s = time_map[-1]
        return round(last_orig_e + max(0.0, t - (last_trim_s + (last_orig_e - last_orig_s))), 3)

    def analyze_audio(
        self,
        media_path: Path,
        *,
        tts_windows: Optional[List[Tuple[float, float]]] = None,
        keywords: Optional[List[str]] = None,
        question_segments: Optional[List[Dict[str, Any]]] = None,
        progress_callback: Optional[Callable[[float], None]] = None,
        session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Run complete audio transcription, filler word detection, pause analysis, and pace scoring.

        Args:
            media_path: Path to WebM/MP4 recording or WAV.
            tts_windows: List of (start_sec, end_sec) when AI interviewer was speaking.
            keywords: Technical domain keywords for ASR boosting.
            question_segments: Optional list of {'id': ..., 'start': ..., 'end': ...} question time windows.
            progress_callback: Progress indicator callback.
            session_id: Optional session ID for ASR budget usage accounting.

        Returns:
            Structured dictionary matching scoring engine and report requirements.
        """
        wav_path = media_path.with_suffix(".16k.wav")
        trimmed_wav_path = media_path.with_suffix(".16k.trimmed.wav")
        try:
            self.extract_wav_16k_mono(media_path, wav_path)
        except Exception as e:
            print(f"Warning: Audio extraction fallback: {e}")
            wavfile.write(str(wav_path), 16000, np.zeros(16000, dtype=np.int16))

        if progress_callback:
            progress_callback(0.2)

        # 1. Trim TTS windows & long silence spans to minimize paid ASR minutes while keeping timestamp map
        asr_input_path = wav_path
        time_map: List[Tuple[float, float, float]] = []
        used_trimmed = False
        try:
            _sr, _orig_data = wavfile.read(str(wav_path))
            orig_dur_sec = len(_orig_data) / float(_sr) if _sr else 0.0
            if orig_dur_sec >= 2.0:
                _, time_map = self.trim_wav_for_asr(wav_path, trimmed_wav_path, tts_windows=tts_windows)
                if time_map:
                    asr_input_path = trimmed_wav_path
                    used_trimmed = True
        except Exception:
            asr_input_path = wav_path
            used_trimmed = False

        # 2. Transcribe with budget-aware ordered ASR failover chain
        from backend.app.db.database import SessionLocal
        db_asr = None
        try:
            db_asr = SessionLocal()
            asr_result: TranscriptionResult = transcribe_with_fallback(
                asr_input_path,
                language="en",
                keywords=keywords,
                session_id=session_id,
                db=db_asr,
            )
        finally:
            if db_asr is not None:
                db_asr.close()

        # Remap word & segment timestamps back to original session timeline if audio was trimmed
        if used_trimmed and time_map:
            remapped_words: List[Word] = []
            for w in asr_result.words:
                remapped_words.append(
                    Word(
                        text=w.text,
                        start=self.remap_trimmed_time(w.start, time_map),
                        end=self.remap_trimmed_time(w.end, time_map),
                        confidence=w.confidence,
                        source=w.source,
                        is_filler=w.is_filler,
                        filler_type=w.filler_type,
                    )
                )
            asr_result.words = remapped_words
            for seg in asr_result.segments:
                seg.start = self.remap_trimmed_time(seg.start, time_map)
                seg.end = self.remap_trimmed_time(seg.end, time_map)

        if trimmed_wav_path.exists():
            try:
                trimmed_wav_path.unlink()
            except Exception:
                pass

        if progress_callback:
            progress_callback(0.5)

        # 3. Filter out words spoken during interviewer TTS playback
        clean_asr_words = self.filter_tts_windows(asr_result.words, tts_windows)

        # 3. Acoustic filled-pause detection (catches nasal 'um', 'uh' normalized by ASR)
        acoustic_fillers: List[Word] = []
        try:
            acoustic_fillers = detect_acoustic_fillers(wav_path, clean_asr_words)
            # Filter acoustic fillers against TTS windows as well
            acoustic_fillers = self.filter_tts_windows(acoustic_fillers, tts_windows)
        except Exception as e:
            print(f"Warning: Acoustic filler detection failed: {e}")

        if progress_callback:
            progress_callback(0.7)

        # 4. Disfluency & fluency analysis
        disfluency_res = self.disfluency_engine.analyze(
            clean_asr_words,
            acoustic_fillers,
        )

        # Map disfluency events to proctoring / report event format
        events: List[Dict[str, Any]] = []
        for ev in disfluency_res.events:
            sev = "LOW"
            if ev.event_type == "late_start" or ev.sub_type == "long_pause":
                sev = "MEDIUM"
            elif ev.deduction >= 1.5:
                sev = "HIGH"

            # Use standard event types compatible with both scoring engine and fixtures
            if ev.event_type == "filler":
                ev_type = "FILLER_PHRASE" if ev.sub_type == "phrase" else "FILLER_WORD"
            elif ev.event_type == "pause":
                ev_type = "LONG_PAUSE" if ev.sub_type == "long_pause" else "HESITATION"
            elif ev.event_type == "late_start":
                ev_type = "LATE_START"
            elif ev.event_type == "pace":
                ev_type = f"PACE_{ev.sub_type.upper()}"
            else:
                ev_type = f"{ev.event_type.upper()}_{ev.sub_type.upper()}"

            ev_dict = {
                "id": f"evt_{ev.event_type}_{uuid.uuid4().hex[:8]}",
                "t_start": ev.start,
                "t_end": ev.end,
                "category": "Confidence (fluency)",
                "type": ev_type,
                "sub_type": ev.sub_type,
                "severity": sev,
                "points_deducted": ev.deduction,
                "reason": ev.reason,
                "question_id": ev.question_id,
            }
            events.append(ev_dict)

        # Build word dicts for downstream consumers
        word_dicts = [
            {
                "word": w.text,
                "raw_word": w.text,
                "start": w.start,
                "end": w.end,
                "prob": w.confidence,
                "is_filler": w.is_filler,
                "filler_type": w.filler_type,
                "source": w.source.value,
            }
            for w in disfluency_res.words
        ]

        # Reconstruct authoritative transcript from non-acoustic words
        full_transcript = " ".join(
            w.text for w in disfluency_res.words if w.source != WordSource.ACOUSTIC
        ).strip()
        if not full_transcript and asr_result.full_text:
            full_transcript = asr_result.full_text

        # Fluency score (starts at 100, deducted by disfluency_res.total_deduction)
        fluency_score = round(max(0.0, 100.0 - disfluency_res.total_deduction), 1)

        # Clean up temporary WAV file
        if wav_path.exists():
            try:
                wav_path.unlink()
            except Exception:
                pass

        if progress_callback:
            progress_callback(1.0)

        total_duration = asr_result.duration_sec
        if total_duration <= 0.0 and disfluency_res.words:
            total_duration = disfluency_res.words[-1].end

        return {
            "transcript": full_transcript,
            "duration_sec": round(total_duration, 2),
            "word_count": disfluency_res.word_count,
            "provider_name": asr_result.provider_name,
            "metrics": {
                "filler_count": (
                    disfluency_res.hard_filler_count
                    + disfluency_res.soft_filler_count
                    + disfluency_res.phrase_filler_count
                    + disfluency_res.acoustic_filler_count
                ),
                "hard_filler_count": disfluency_res.hard_filler_count,
                "soft_filler_count": disfluency_res.soft_filler_count,
                "phrase_filler_count": disfluency_res.phrase_filler_count,
                "acoustic_filler_count": disfluency_res.acoustic_filler_count,
                "pause_count": disfluency_res.hesitation_count + disfluency_res.long_pause_count,
                "hesitation_count": disfluency_res.hesitation_count,
                "long_pause_count": disfluency_res.long_pause_count,
                "total_pause_duration": disfluency_res.total_pause_duration,
                "words_per_minute": disfluency_res.pace_wpm,
                "pace_band": disfluency_res.pace_band,
                "fluency_score": fluency_score,
                "fillers_per_minute": disfluency_res.fillers_per_minute,
            },
            "events": events,
            "words": word_dicts,
            "disfluency_summary": disfluency_res.to_dict(),
        }


audio_pipeline = AudioAnalysisPipeline()
