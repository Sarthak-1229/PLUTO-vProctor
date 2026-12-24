"""Safety checks for offline tools, with synthetic input and no model downloads."""
import sys
from types import SimpleNamespace

import numpy as np
from scipy.io import wavfile


def test_benchmark_keeps_neighbor_files_and_uses_source_sample_rate(tmp_path, monkeypatch):
    from scripts import benchmark_whisper_models as bench

    audio = tmp_path / "sample.wav"
    wavfile.write(audio, 8000, np.zeros(8000, dtype=np.int16))
    neighbor = audio.with_suffix(".bench16k.wav")
    neighbor.write_text("existing")
    durations = []
    monkeypatch.setattr(bench, "benchmark_model", lambda model, path, duration, ref: durations.append(duration))
    monkeypatch.setattr(sys, "argv", ["bench", "--media", str(audio), "--models", "fixture"])
    bench.main()
    assert neighbor.read_text() == "existing"
    assert durations == [1.0]
    assert bench.compute_wer("one two", "one three") == 50.0


def test_evaluation_only_writes_explicit_candidate(tmp_path, monkeypatch):
    from scripts import evaluate_answer_relevance as evaluation
    import json

    rows = [
        dict(split=split, question="How does " + topic + " work?", expected_keywords=[topic],
             answer=topic + " is an example with more than ten words in this explanation.")
        for split in ("train", "val", "test") for topic in ("queues", "databases")
    ]
    source = tmp_path / "synthetic.json"
    source.write_text(json.dumps(rows))
    legacy = tmp_path / "legacy"
    candidate = tmp_path / "candidate"
    monkeypatch.setattr(evaluation, "QUESTIONS_JSON", source)
    monkeypatch.setattr(evaluation, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(evaluation, "MODEL_OUT", legacy)
    monkeypatch.setattr(evaluation, "CANDIDATE_OUT", candidate)
    encoder = SimpleNamespace(encode=lambda texts, **kw: np.array([[1., float("queues" in t)] for t in texts]))
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=lambda *a, **kw: encoder))
    writes = []
    monkeypatch.setattr(evaluation.joblib, "dump", lambda obj, path: writes.append(path))
    monkeypatch.setattr(sys, "argv", ["evaluate"])
    evaluation.main()
    assert writes == []
    monkeypatch.setattr(sys, "argv", ["evaluate", "--save-candidate"])
    evaluation.main()
    assert writes == [candidate]
    assert evaluation.score_bm25_against_reference("queues", "queues are useful") > 0
