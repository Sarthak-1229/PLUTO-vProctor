"""The AppSail ZIP and Docker contexts must exclude local runtime state."""
from pathlib import Path
from zipfile import ZipFile


def test_backend_zip_uses_only_runtime_files(tmp_path, monkeypatch):
    from scripts import build_deployment_zips as packaging

    monkeypatch.setattr(packaging, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(packaging, "DEPLOY_DIR", tmp_path / "deploy")
    packaging.DEPLOY_DIR.mkdir()
    keep = {"run.py", "app/model.joblib", "alembic/versions/example.py", "catalyst_libs/required.py"}
    exclude = {".env.appsail", "app/.env", "app/local.sqlite-wal", "app/pluto.db-shm",
               "app/model.candidate.joblib", "app/model.joblib.bak", "storage/resume.pdf",
               "recordings/example.webm", "resumes/sample.docx", "tests/fixture.py"}
    for name in keep | exclude:
        path = tmp_path / "backend" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")
    with ZipFile(packaging.build_backend()) as archive:
        assert set(archive.namelist()) == keep


def test_deployment_ignore_lists_cover_local_state():
    root = Path(__file__).resolve().parents[2]
    for path in [root / ".dockerignore", root / "backend" / ".catalystignore"]:
        patterns = set(path.read_text().splitlines())
        assert {"**/.env*", "**/*.db*", "**/*.sqlite*", "**/*.candidate.joblib", "**/*.joblib.bak"} <= patterns
