#!/usr/bin/env python3
"""Fetch official pre-exported ONNX model for sentence-transformers/all-MiniLM-L6-v2 (lightweight CPU worker)."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app.config import settings  # noqa: E402


def fetch_official_minilm_onnx(out_dir: Path) -> Path:
    from huggingface_hub import hf_hub_download

    out_dir.mkdir(parents=True, exist_ok=True)
    model_src = hf_hub_download(repo_id="sentence-transformers/all-MiniLM-L6-v2", filename="onnx/model.onnx")
    tok_src = hf_hub_download(repo_id="sentence-transformers/all-MiniLM-L6-v2", filename="tokenizer.json")
    model_dest = out_dir / "model.onnx"
    tok_dest = out_dir / "tokenizer.json"
    shutil.copy2(model_src, model_dest)
    shutil.copy2(tok_src, tok_dest)
    return model_dest


if __name__ == "__main__":
    dest = settings.PROCESSED_DATA_DIR / "minilm_onnx"
    p = fetch_official_minilm_onnx(dest)
    print(f"Downloaded official ONNX MiniLM to {p} ({p.stat().st_size / (1024*1024):.1f} MB)")
