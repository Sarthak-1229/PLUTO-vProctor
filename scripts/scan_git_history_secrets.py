#!/usr/bin/env python3
"""Full git-history secret scanner fallback (never prints matched secret values).

Used when gitleaks is not installed. Scans `git log -p --all` for common API key
and private-key patterns and reports only commit SHA, file path, and rule name.
"""
from __future__ import annotations

import re
import subprocess
import sys
from typing import List, Tuple

RULES: List[Tuple[str, re.Pattern[str]]] = [
    ("groq_api_key", re.compile(r"gsk_[A-Za-z0-9]{20,}")),
    ("openai_like_key", re.compile(r"\bsk-[A-Za-z0-9]{24,}\b")),
    ("google_api_key", re.compile(r"AIza[A-Za-z0-9_-]{32,}")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_pat", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
]

IGNORE_PATH_SUBSTRINGS = (
    "node_modules/",
    "catalyst_libs/",
    ".venv/",
    ".example",
    "scan_git_history_secrets.py",
    "scan_secrets.py",
)


def main() -> int:
    proc = subprocess.Popen(
        ["git", "log", "--all", "-p", "--no-color", "--pretty=format:COMMIT:%H"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None

    commit = "unknown"
    current_file = "unknown"
    findings: List[Tuple[str, str, str]] = []
    seen = set()

    for line in proc.stdout:
        if line.startswith("COMMIT:"):
            commit = line.strip().split(":", 1)[1][:10]
            current_file = "unknown"
            continue
        if line.startswith("+++ b/"):
            current_file = line[6:].strip()
            continue
        if not line.startswith("+") or line.startswith("+++"):
            continue
        if any(p in current_file for p in IGNORE_PATH_SUBSTRINGS):
            continue
        for rule_name, pattern in RULES:
            if pattern.search(line):
                key = (commit, current_file, rule_name)
                if key not in seen:
                    seen.add(key)
                    findings.append(key)

    proc.wait()
    if proc.returncode != 0:
        err = proc.stderr.read() if proc.stderr else ""
        print(f"git log failed (exit {proc.returncode}): {err}", file=sys.stderr)
        return 2

    if not findings:
        print("CLEAN: 0 secret pattern matches across full git history.")
        return 0

    print(f"FOUND {len(findings)} secret pattern hit(s) (values redacted):")
    for c, f, r in findings:
        print(f"  commit={c} file={f} rule={r}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
