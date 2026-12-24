#!/usr/bin/env python3
"""Create a compressed pg_dump backup of PostgreSQL (optional upload to Zoho Stratus).

Never prints database passwords or URLs containing credentials.
"""
from __future__ import annotations

import argparse
import datetime
import gzip
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse


def _safe_url_label(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.hostname or "unknown-host"
    db = (parsed.path or "").lstrip("/") or "unknown-db"
    return f"{host}/{db}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Back up PostgreSQL via pg_dump (gzip compressed).")
    parser.add_argument("--out-dir", default="backups", help="Local directory for .sql.gz output")
    parser.add_argument("--upload-stratus", action="store_true", help="Upload backup archive to Zoho Stratus")
    args = parser.parse_args(argv)

    db_url = (os.environ.get("DATABASE_URL") or "").strip()
    if not db_url or db_url.startswith("sqlite"):
        print("ERROR: DATABASE_URL must be set to a PostgreSQL connection URI.", file=sys.stderr)
        return 2

    if shutil.which("pg_dump") is None:
        print("ERROR: pg_dump not found on PATH. Install PostgreSQL client tools.", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_file = out_dir / f"pluto_pg_backup_{ts}.sql.gz"

    pg_url = db_url.replace("postgresql+psycopg://", "postgresql://", 1)
    print(f"Starting pg_dump for {_safe_url_label(pg_url)} -> {out_file}")

    proc = subprocess.Popen(
        ["pg_dump", "--no-owner", "--no-privileges", pg_url],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdout is not None
    with gzip.open(out_file, "wb") as gz:
        shutil.copyfileobj(proc.stdout, gz)
    proc.wait()

    if proc.returncode != 0:
        err = (proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else "").strip()
        out_file.unlink(missing_ok=True)
        print(f"ERROR: pg_dump failed (exit {proc.returncode}): {err}", file=sys.stderr)
        return 1

    size_bytes = out_file.stat().st_size
    print(f"Backup written: {out_file} ({size_bytes} bytes)")

    if args.upload_stratus:
        root_dir = Path(__file__).resolve().parent.parent
        if str(root_dir) not in sys.path:
            sys.path.insert(0, str(root_dir))
        from backend.app.services.storage_service import storage_service

        key = f"db_backups/{out_file.name}"
        ok = storage_service.upload_raw_bytes(key, out_file.read_bytes(), content_type="application/gzip")
        if not ok:
            print(f"ERROR: Stratus upload failed for {key}", file=sys.stderr)
            return 1
        print(f"Uploaded backup to Stratus key: {key}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
