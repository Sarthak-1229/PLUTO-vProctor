#!/usr/bin/env python3
"""One-off, dry-run-safe SQLite -> PostgreSQL migration script preserving all IDs.

Usage:
  # Dry run (prints table row counts without writing):
  python scripts/migrate_sqlite_to_postgres.py --sqlite-path backend/app/pluto.db --dry-run

  # Live copy (reads DATABASE_URL env if --target-url omitted; never prints credentials):
  python scripts/migrate_sqlite_to_postgres.py --sqlite-path backend/app/pluto.db
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Dict, List

from sqlalchemy import create_engine, func, insert, select, text
from sqlalchemy.engine import Engine

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app.db.database import Base, build_engine_kwargs, normalize_database_url  # noqa: E402
from backend.app.db import models as _models  # noqa: F401, E402


def _redacted_url(url: str) -> str:
    if "@" not in url:
        return url
    scheme, rest = url.split("://", 1) if "://" in url else ("", url)
    _creds, host_part = rest.rsplit("@", 1)
    return f"{scheme}://***@{host_part}" if scheme else f"***@{host_part}"


def _sync_postgres_sequences(target_engine: Engine, tables: List) -> None:
    if not target_engine.dialect.name.startswith("postgres"):
        return
    with target_engine.begin() as conn:
        for table in tables:
            pk_cols = list(table.primary_key.columns)
            if len(pk_cols) == 1 and str(pk_cols[0].type).upper().startswith("INT"):
                col_name = pk_cols[0].name
                seq_name = conn.execute(
                    text("SELECT pg_get_serial_sequence(:t, :c)"),
                    {"t": table.name, "c": col_name},
                ).scalar()
                if seq_name:
                    max_id = conn.execute(select(func.max(pk_cols[0]))).scalar()
                    if max_id is not None:
                        conn.execute(text("SELECT setval(:seq, :val, true)"), {"seq": seq_name, "val": int(max_id)})


def migrate_database(
    sqlite_path: Path,
    target_url: str,
    *,
    dry_run: bool = False,
    truncate: bool = False,
    batch_size: int = 500,
) -> Dict[str, Dict[str, int]]:
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"Source SQLite file not found: {sqlite_path}")

    src_url = f"sqlite:///{sqlite_path.resolve().as_posix()}"
    dst_url = normalize_database_url(target_url)

    src_engine = create_engine(src_url, connect_args={"check_same_thread": False})
    dst_engine = create_engine(dst_url, **build_engine_kwargs(dst_url))
    report: Dict[str, Dict[str, int]] = {}

    try:
        tables = list(Base.metadata.sorted_tables)
        src_conn = src_engine.connect()
        try:
            src_counts: Dict[str, int] = {}
            for tbl in tables:
                # Source may be missing newer tables if older snapshot
                exists = src_conn.execute(
                    text("SELECT 1 FROM sqlite_master WHERE type='table' AND name=:n"),
                    {"n": tbl.name},
                ).scalar()
                if not exists:
                    src_counts[tbl.name] = 0
                    continue
                src_counts[tbl.name] = int(src_conn.execute(select(func.count()).select_from(tbl)).scalar() or 0)

            if dry_run:
                for tbl in tables:
                    report[tbl.name] = {"source": src_counts[tbl.name], "target": -1}
                return report

            # Verify target tables exist (schema must be created by `alembic upgrade head` first)
            with dst_engine.connect() as dst_check:
                for tbl in tables:
                    existing_cnt = int(dst_check.execute(select(func.count()).select_from(tbl)).scalar() or 0)
                    if existing_cnt > 0 and not truncate and src_counts[tbl.name] > 0:
                        raise RuntimeError(
                            f"Target table '{tbl.name}' is non-empty ({existing_cnt} rows). "
                            "Refusing to overwrite without explicit --truncate."
                        )

            with dst_engine.begin() as dst_conn:
                if truncate:
                    for tbl in reversed(tables):
                        dst_conn.execute(tbl.delete())

                for tbl in tables:
                    if src_counts[tbl.name] == 0:
                        report[tbl.name] = {"source": 0, "target": 0}
                        continue

                    col_names = [c.name for c in tbl.columns]
                    src_cols_info = src_conn.execute(text(f"PRAGMA table_info([{tbl.name}])")).fetchall()
                    present_cols = {row[1] for row in src_cols_info}
                    select_cols = [c for c in tbl.columns if c.name in present_cols]

                    result = src_conn.execute(select(*select_cols))
                    while True:
                        chunk = result.fetchmany(batch_size)
                        if not chunk:
                            break
                        rows = []
                        for r in chunk:
                            row_map = dict(zip([c.name for c in select_cols], r))
                            # Ensure missing newer columns with defaults remain absent so server/ORM default applies
                            filtered = {k: v for k, v in row_map.items() if k in col_names}
                            rows.append(filtered)
                        dst_conn.execute(insert(tbl), rows)

                    dst_count = int(dst_conn.execute(select(func.count()).select_from(tbl)).scalar() or 0)
                    report[tbl.name] = {"source": src_counts[tbl.name], "target": dst_count}

            _sync_postgres_sequences(dst_engine, tables)
            return report
        finally:
            src_conn.close()
    finally:
        src_engine.dispose()
        dst_engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate SQLite data into PostgreSQL preserving IDs.")
    parser.add_argument("--sqlite-path", default="backend/app/pluto.db", help="Path to source SQLite DB")
    parser.add_argument("--target-url", default=os.environ.get("DATABASE_URL", ""), help="Target Postgres URL")
    parser.add_argument("--dry-run", action="store_true", help="Inspect source counts without writing")
    parser.add_argument("--truncate", action="store_true", help="Clear target tables before copying")
    parser.add_argument("--batch-size", type=int, default=500)
    args = parser.parse_args(argv)

    if not args.dry_run and not args.target_url:
        print("ERROR: --target-url or DATABASE_URL is required unless --dry-run is set.", file=sys.stderr)
        return 2

    target = args.target_url or "sqlite:///:memory:"
    print(f"Source: {args.sqlite_path}")
    print(f"Target: {_redacted_url(target)} (dry_run={args.dry_run}, truncate={args.truncate})")

    report = migrate_database(
        Path(args.sqlite_path),
        target,
        dry_run=args.dry_run,
        truncate=args.truncate,
        batch_size=args.batch_size,
    )

    mismatches = 0
    for name, counts in report.items():
        if args.dry_run:
            print(f"  {name}: source={counts['source']}")
        else:
            status = "OK" if counts["source"] == counts["target"] else "MISMATCH"
            if status != "OK":
                mismatches += 1
            print(f"  {name}: source={counts['source']} target={counts['target']} [{status}]")

    if mismatches:
        print(f"ERROR: {mismatches} table count mismatch(es) detected!", file=sys.stderr)
        return 1
    print("DONE: All table counts verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
