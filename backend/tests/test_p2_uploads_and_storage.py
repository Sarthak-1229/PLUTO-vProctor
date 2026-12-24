"""Tests for P2 streaming uploads, chunked uploads, D-2 temp cleanup, low-disk guard, and retention."""
from __future__ import annotations

import asyncio
import datetime
import shutil
import tempfile
import tracemalloc
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.db.database import SessionLocal
from backend.app.db.models import InterviewSession, Job
from backend.app.main import app
from backend.app.services.storage_service import StorageService, stream_upload_to_tempfile
from scripts.cleanup_expired_recordings import cleanup_expired_recordings

WEBM_MAGIC = b"\x1a\x45\xdf\xa3\x01\x00\x00\x00"


def _create_session(db) -> str:
    job = db.query(Job).first()
    assert job is not None
    sid = f"sess_p2_{uuid.uuid4().hex[:10]}"
    sess = InterviewSession(
        id=sid,
        job_id=job.id,
        candidate_name="P2 Tester",
        interview_status="IN_PROGRESS",
    )
    db.add(sess)
    db.commit()
    return sid


def _cleanup_session(db, sid: str) -> None:
    sess = db.query(InterviewSession).filter(InterviewSession.id == sid).first()
    if sess:
        db.delete(sess)
        db.commit()


def test_save_upload_part_strict_503_in_production_when_stratus_fails(monkeypatch, tmp_path):
    """In staging/production, failed Stratus part upload MUST raise 503 (never silent local fallback)."""
    from backend.app.core.errors import AppError

    svc = StorageService()
    svc.local_root = tmp_path
    part_file = tmp_path / "p0.part"
    part_file.write_bytes(WEBM_MAGIC + b"abc")
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")

    with patch.object(svc, "is_stratus_enabled", return_value=True), patch.object(
        svc, "upload_file_path", return_value=False
    ):
        with pytest.raises(AppError) as exc_info:
            svc.save_upload_part("sess_strict", 0, part_file)
        assert exc_info.value.status_code == 503
        assert not (tmp_path / "upload_parts" / "sess_strict" / "00000").exists()


def test_list_part_indices_merges_local_and_stratus(tmp_path):
    svc = StorageService()
    svc.local_root = tmp_path
    d = tmp_path / "upload_parts" / "sess_mix"
    d.mkdir(parents=True)
    (d / "00000").write_bytes(b"a")

    class _FakeRes:
        contents = [{"key": "upload_parts/sess_mix/00001"}, {"key": "upload_parts/sess_mix/00002"}]
        truncated = False
        next_continuation_token = None

    class _FakeBucket:
        def list_paged_objects(self, **_kw):
            return _FakeRes()

    with patch.object(svc, "_get_sdk_bucket", return_value=_FakeBucket()):
        assert svc.list_part_indices("sess_mix") == [0, 1, 2]
        assert svc.list_local_part_indices("sess_mix") == [0, 1, 2]


def test_save_file_removes_local_copy_when_stratus_succeeds(tmp_path):
    """D-2: Stratus-backed save_file must leave NO local copy behind."""
    svc = StorageService()
    svc.local_root = tmp_path
    stale = tmp_path / "recordings" / "d2_test.webm"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_bytes(b"stale")

    with patch.object(svc, "is_stratus_enabled", return_value=True), patch.object(
        svc, "upload_raw_bytes", return_value=True
    ):
        ref = svc.save_file("recordings", "d2_test.webm", b"fresh-data")
        assert ref == "recordings/d2_test.webm"
        assert not stale.exists()


def test_upload_oversize_rejected_midstream_and_cleans_temp(monkeypatch):
    monkeypatch.setattr(settings, "MAX_VIDEO_UPLOAD_BYTES", 2 * 1024 * 1024)
    monkeypatch.setattr(settings, "UPLOAD_CHUNK_BYTES", 512 * 1024)
    db = SessionLocal()
    sid = _create_session(db)
    tmp_before = set(Path(tempfile.gettempdir()).glob("pluto_up_*"))
    try:
        client = TestClient(app)
        big_payload = WEBM_MAGIC + (b"x" * (3 * 1024 * 1024))
        res = client.post(
            f"/api/interview/{sid}/recording",
            files={"file": ("big.webm", big_payload, "video/webm")},
        )
        assert res.status_code == 413
        tmp_after = set(Path(tempfile.gettempdir()).glob("pluto_up_*"))
        assert tmp_after == tmp_before
    finally:
        _cleanup_session(db, sid)
        db.close()


def test_upload_wrong_magic_bytes_rejected_for_recording_and_resume():
    db = SessionLocal()
    sid = _create_session(db)
    try:
        client = TestClient(app)
        r_vid = client.post(
            f"/api/interview/{sid}/recording",
            files={"file": ("bad.webm", b"NOT_A_VIDEO_FILE_AT_ALL", "video/webm")},
        )
        assert r_vid.status_code == 400

        job = db.query(Job).first()
        r_res = client.post(
            "/api/resume/upload",
            data={"job_id": "cybersecurity-analyst"},
            files={"file": ("fake.pdf", b"NOT_A_PDF_HEADER", "application/pdf")},
        )
        assert r_res.status_code == 400
    finally:
        _cleanup_session(db, sid)
        db.close()


def test_aborted_upload_cleans_temp_file():
    class _FailingUpload:
        def __init__(self):
            self.calls = 0

        async def read(self, _n: int) -> bytes:
            self.calls += 1
            if self.calls == 1:
                return WEBM_MAGIC + b"partial"
            raise ConnectionResetError("client disconnected")

    before = set(Path(tempfile.gettempdir()).glob("pluto_up_*"))
    with pytest.raises(ConnectionResetError):
        asyncio.run(stream_upload_to_tempfile(_FailingUpload(), max_bytes=10 * 1024 * 1024))
    after = set(Path(tempfile.gettempdir()).glob("pluto_up_*"))
    assert after == before


def test_low_disk_guard_refuses_with_503():
    db = SessionLocal()
    sid = _create_session(db)
    try:
        client = TestClient(app)
        fake_usage = shutil._ntuple_diskusage(total=100, used=99, free=1)
        with patch("backend.app.services.storage_service.shutil.disk_usage", return_value=fake_usage):
            res = client.post(
                f"/api/interview/{sid}/recording",
                files={"file": ("ok.webm", WEBM_MAGIC + b"0" * 1024, "video/webm")},
            )
            assert res.status_code == 503
            assert res.json()["error"]["code"] == "insufficient_disk_space"
    finally:
        _cleanup_session(db, sid)
        db.close()


def test_chunked_upload_finalize_and_delete_prefix_purge():
    db = SessionLocal()
    sid = _create_session(db)
    try:
        client = TestClient(app)
        part0 = WEBM_MAGIC + b"A" * 1024
        part1 = b"B" * 2048

        r0 = client.put(
            f"/api/interview/{sid}/recording/parts/0",
            files={"file": ("p0.part", part0, "application/octet-stream")},
        )
        assert r0.status_code == 200, r0.text
        r1 = client.put(
            f"/api/interview/{sid}/recording/parts/1",
            files={"file": ("p1.part", part1, "application/octet-stream")},
        )
        assert r1.status_code == 200, r1.text

        fin = client.post(f"/api/interview/{sid}/recording/finalize", json={"total_parts": 2})
        assert fin.status_code == 200, fin.text
        assert fin.json()["size_bytes"] == len(part0) + len(part1)

        # Parts folder must be cleaned up after finalize
        part_dir = settings.STORAGE_DIR / "upload_parts" / sid
        assert not part_dir.exists() or not any(part_dir.iterdir())

        # DELETE removes recordings & DB row
        d_res = client.delete(f"/api/interview/{sid}")
        assert d_res.status_code == 200
        rec_path = settings.STORAGE_DIR / "recordings" / f"{sid}_interview.webm"
        assert not rec_path.exists()
    finally:
        _cleanup_session(db, sid)
        db.close()


def test_chunked_upload_missing_middle_part_and_duplicate_part():
    """Verify finalize rejects missing middle part and duplicate part upload is idempotent."""
    db = SessionLocal()
    sid = _create_session(db)
    try:
        client = TestClient(app)
        part0_a = WEBM_MAGIC + b"1" * 512
        part0_b = WEBM_MAGIC + b"2" * 512
        part2 = b"3" * 512

        # Duplicate part 0 overwrites cleanly (idempotent retry)
        assert client.put(
            f"/api/interview/{sid}/recording/parts/0",
            files={"file": ("p0a.part", part0_a, "application/octet-stream")},
        ).status_code == 200
        assert client.put(
            f"/api/interview/{sid}/recording/parts/0",
            files={"file": ("p0b.part", part0_b, "application/octet-stream")},
        ).status_code == 200

        # Skip part 1, upload part 2 -> finalize MUST reject with 400 missing_upload_part
        assert client.put(
            f"/api/interview/{sid}/recording/parts/2",
            files={"file": ("p2.part", part2, "application/octet-stream")},
        ).status_code == 200
        bad_fin = client.post(f"/api/interview/{sid}/recording/finalize", json={"total_parts": 3})
        assert bad_fin.status_code == 400
        assert bad_fin.json()["error"]["code"] == "missing_upload_part"

        # Upload missing middle part 1 -> finalize succeeds with overwritten part 0 bytes
        part1 = b"M" * 256
        assert client.put(
            f"/api/interview/{sid}/recording/parts/1",
            files={"file": ("p1.part", part1, "application/octet-stream")},
        ).status_code == 200
        good_fin = client.post(f"/api/interview/{sid}/recording/finalize", json={"total_parts": 3})
        assert good_fin.status_code == 200, good_fin.text
        assert good_fin.json()["size_bytes"] == len(part0_b) + len(part1) + len(part2)
        rec_path = settings.STORAGE_DIR / "recordings" / f"{sid}_interview.webm"
        assert rec_path.read_bytes() == part0_b + part1 + part2
    finally:
        client = TestClient(app)
        client.delete(f"/api/interview/{sid}")
        _cleanup_session(db, sid)
        db.close()


def test_ten_concurrent_uploads_bounded_memory_no_5xx():
    db = SessionLocal()
    sids = [_create_session(db) for _ in range(10)]
    payload = WEBM_MAGIC + (b"Z" * (2 * 1024 * 1024))  # 2 MB each x 10 concurrent = 20 MB total

    def _upload_one(sid: str) -> int:
        client = TestClient(app)
        res = client.post(
            f"/api/interview/{sid}/recording",
            files={"file": ("c.webm", payload, "video/webm")},
        )
        return res.status_code

    try:
        tracemalloc.start()
        with ThreadPoolExecutor(max_workers=10) as pool:
            codes = list(pool.map(_upload_one, sids))
        _curr, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        assert all(c == 200 for c in codes), f"Unexpected codes: {codes}"
        assert peak < 512 * 1024 * 1024, f"Peak memory too high: {peak / (1024*1024):.1f} MB"
    finally:
        client = TestClient(app)
        for sid in sids:
            client.delete(f"/api/interview/{sid}")
            _cleanup_session(db, sid)
        db.close()


def test_retention_cleanup_dry_run_and_purge():
    db = SessionLocal()
    sid = _create_session(db)
    try:
        sess = db.query(InterviewSession).filter(InterviewSession.id == sid).first()
        sess.video_filename = f"{sid}_interview.webm"
        sess.created_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(days=45)
        db.commit()

        rec_path = settings.STORAGE_DIR / "recordings" / sess.video_filename
        rec_path.parent.mkdir(parents=True, exist_ok=True)
        rec_path.write_bytes(WEBM_MAGIC + b"old")

        dry = cleanup_expired_recordings(retention_days=30, dry_run=True)
        assert dry["count"] >= 1
        assert rec_path.exists()

        live = cleanup_expired_recordings(retention_days=30, dry_run=False)
        assert live["count"] >= 1
        assert not rec_path.exists()
        db.refresh(sess)
        assert sess.video_filename is None
    finally:
        _cleanup_session(db, sid)
        db.close()
