"""Unified Storage Service for PLUTO vProctor.

Supports three clean modes:
1. Zoho Catalyst Native SDK Stratus (Preferred on AppSail):
   Uses `zcatalyst_sdk` (`catalyst_app.stratus().bucket(STRATUS_BUCKET)`) with zero
   manual access keys or OAuth secrets required — just set `STRATUS_BUCKET`.
2. Direct Stratus REST / S3-compatible Mode:
   Uses `STRATUS_ENDPOINT` + `STRATUS_BUCKET` + `STRATUS_ACCESS_KEY` (supports both
   `Zoho-oauthtoken` and Basic auth) with graceful local fallback.
3. Local Workstation Mode (Default):
   Direct file persistence in `settings.STORAGE_DIR` (resumes, recordings, reports).
"""
from __future__ import annotations

import datetime
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from backend.app.config import settings
from backend.app.services.catalyst_context import get_catalyst_app

logger = logging.getLogger("pluto.storage")


def _patch_stratus_sdk_constants():
    """Ensure zcatalyst_sdk uses the correct Zoho Stratus domain suffix for India / region."""
    try:
        import zcatalyst_sdk._constants
        import zcatalyst_sdk.stratus.bucket
        suffix = os.environ.get("X_ZOHO_STRATUS_RESOURCE_SUFFIX", ".zohostratus.in").strip()
        if not suffix.startswith("."):
            suffix = f".{suffix}"
        zcatalyst_sdk._constants.STRATUS_SUFFIX = suffix
        zcatalyst_sdk.stratus.bucket.STRATUS_SUFFIX = suffix
    except Exception:
        pass


class StorageService:
    """Manages file storage across local disk and Zoho Catalyst Stratus."""

    def __init__(self):
        self._local_root_override: Optional[Path] = None
        self.stratus_endpoint = settings.STRATUS_ENDPOINT.rstrip("/")
        self.stratus_bucket = settings.STRATUS_BUCKET.strip()
        self.stratus_access_key = settings.STRATUS_ACCESS_KEY.strip()
        self.stratus_secret_key = settings.STRATUS_SECRET_KEY.strip()
        self.stratus_region = settings.STRATUS_REGION.strip()

        self._cached_bucket_domain: Optional[str] = None
        self._cached_discovered_buckets: List[str] = []
        self._bucket_discovery_checked_at: float = 0.0
        self._bucket_discovery_ttl_sec: float = 300.0
        self._resolved_bucket_name: Optional[str] = None
        self._last_error: Optional[str] = None
        self._last_upload_key: Optional[str] = None
        self._last_upload_bytes: int = 0
        self._last_upload_at: Optional[str] = None
        self._last_download_key: Optional[str] = None
        self._last_download_bytes: int = 0
        self._last_download_at: Optional[str] = None

    @property
    def local_root(self) -> Path:
        return self._local_root_override if self._local_root_override is not None else settings.STORAGE_DIR

    @local_root.setter
    def local_root(self, value: Optional[Path]) -> None:
        self._local_root_override = value

    def _bucket_name(self) -> str:
        return (self.stratus_bucket or settings.STRATUS_BUCKET or "pluto-storage").strip()

    def _endpoint(self) -> str:
        return (self.stratus_endpoint or settings.STRATUS_ENDPOINT or "").rstrip("/")

    def _access_key(self) -> str:
        return (self.stratus_access_key or settings.STRATUS_ACCESS_KEY or "").strip()

    def _secret_key(self) -> str:
        return (self.stratus_secret_key or settings.STRATUS_SECRET_KEY or "").strip()

    def _get_sdk_bucket(self):
        """Return native Zoho Catalyst SDK Stratus Bucket instance if available."""
        catalyst_app = get_catalyst_app(scope="admin")
        if catalyst_app is None:
            return None

        _patch_stratus_sdk_constants()

        # Discover all existing buckets in project (cached with TTL to avoid hitting Zoho API on every file op)
        now_mono = time.monotonic()
        discovered_names: List[str] = list(self._cached_discovered_buckets)
        cache_stale = (
            self._bucket_discovery_checked_at == 0.0
            or (now_mono - self._bucket_discovery_checked_at) >= self._bucket_discovery_ttl_sec
        )
        if cache_stale:
            try:
                buckets = catalyst_app.stratus().list_buckets() or []
                discovered_names = []
                for b in buckets:
                    name = getattr(b, "_bucket_name", None) or (b.get_name() if hasattr(b, "get_name") else None)
                    if name:
                        discovered_names.append(str(name).strip())
                self._cached_discovered_buckets = list(discovered_names)
                self._bucket_discovery_checked_at = now_mono
            except Exception as exc:
                self._bucket_discovery_checked_at = now_mono - (self._bucket_discovery_ttl_sec - 60.0)
                self._last_error = f"Stratus list_buckets failed: {exc}"
                logger.debug("Stratus list_buckets skipped/failed: %s", exc)

        bucket_name = self._resolved_bucket_name or self._bucket_name()
        # Prefer configured bucket if present, or first existing bucket
        if bucket_name and bucket_name in discovered_names:
            pass
        elif discovered_names:
            bucket_name = discovered_names[0]
            self.stratus_bucket = bucket_name
            logger.info("Using discovered Zoho Stratus bucket: %s", bucket_name)
        elif not bucket_name:
            bucket_name = "pluto-storage"
            self.stratus_bucket = bucket_name
        self._resolved_bucket_name = bucket_name

        # Attempt to auto-create bucket if none exists (skip if Stratus requires first-time Console session)
        if cache_stale and bucket_name not in discovered_names and not getattr(self, "_stratus_first_session_blocked", False):
            try:
                from zcatalyst_sdk._constants import CredentialUser, RequestMethod
                catalyst_app.stratus()._requester.request(
                    method=RequestMethod.POST,
                    path="/bucket",
                    json={"bucket_name": bucket_name},
                    user=CredentialUser.ADMIN,
                )
                logger.info("Auto-created Zoho Catalyst Stratus bucket: %s", bucket_name)
                if bucket_name not in self._cached_discovered_buckets:
                    self._cached_discovered_buckets.append(bucket_name)
            except Exception as exc:
                msg = str(exc)
                if "405" in msg or "OPERATION_NOT_ALLOWED" in msg or "first time" in msg.lower():
                    self._stratus_first_session_blocked = True
                    self._last_error = f"Stratus Console activation/bucket needed: {msg}"
                logger.debug("Auto-creating Stratus bucket skipped/existing: %s", exc)

        try:
            bucket_obj = catalyst_app.stratus().bucket(bucket_name)
            if bucket_obj is not None:
                suffix = os.environ.get("X_ZOHO_STRATUS_RESOURCE_SUFFIX", ".zohostratus.in").strip()
                if not suffix.startswith("."):
                    suffix = f".{suffix}"
                domain = getattr(bucket_obj, "bucket_domain", "")
                if ".zohostratus.com" in domain:
                    domain = domain.replace(".zohostratus.com", suffix)
                # In Catalyst Development environment, buckets resolve to {bucket}-development{suffix}
                env_val = str(catalyst_app.config.get("environment") or os.environ.get("ENVIRONMENT", "development")).lower()
                if ("dev" in env_val) and f"{bucket_name}-development" not in domain:
                    domain = domain.replace(f"https://{bucket_name}", f"https://{bucket_name}-development", 1)
                bucket_obj.bucket_domain = domain
                self._cached_bucket_domain = domain
            return bucket_obj
        except Exception as exc:
            self._last_error = f"Catalyst SDK Stratus bucket init failed for '{bucket_name}': {exc}"
            logger.debug("Catalyst SDK Stratus bucket init failed for '%s': %s", bucket_name, exc)
            return None

    def is_rest_stratus_enabled(self) -> bool:
        """Return True if direct REST Stratus endpoint + bucket + key are configured."""
        return bool(self._endpoint() and self._bucket_name() and self._access_key())

    def reset_stratus_probe(self) -> None:
        """Reset cached 405 block state and bucket discovery cache so an admin check can re-probe Stratus."""
        self._stratus_first_session_blocked = False
        self._bucket_discovery_checked_at = 0.0
        self._resolved_bucket_name = None

    def is_sdk_stratus_enabled(self) -> bool:
        """Return True if native Catalyst SDK Stratus bucket is configured and reachable."""
        if getattr(self, "_stratus_first_session_blocked", False):
            return False
        return bool(self._bucket_name() and self._get_sdk_bucket() is not None)

    def is_stratus_enabled(self) -> bool:
        """Return True if either native Catalyst SDK Stratus or REST Stratus is enabled."""
        return self.is_sdk_stratus_enabled() or self.is_rest_stratus_enabled()

    def get_stratus_telemetry(self) -> Dict[str, Any]:
        """Return telemetry on Stratus connection, domain, discovered buckets, and last sync."""
        return {
            "bucket": self._bucket_name(),
            "bucket_domain": self._cached_bucket_domain,
            "discovered_buckets": self._cached_discovered_buckets,
            "last_error": self._last_error,
            "last_upload_key": self._last_upload_key,
            "last_upload_bytes": self._last_upload_bytes,
            "last_upload_at": self._last_upload_at,
            "last_download_key": self._last_download_key,
            "last_download_bytes": self._last_download_bytes,
            "last_download_at": self._last_download_at,
            "is_sdk_enabled": self.is_sdk_stratus_enabled(),
        }

    def _get_local_path(self, subfolder: str, filename: str) -> Path:
        """Resolve and ensure local directory exists."""
        root = self.local_root or settings.STORAGE_DIR
        target_dir = root / subfolder
        target_dir.mkdir(parents=True, exist_ok=True)
        return target_dir / filename

    def upload_raw_bytes(self, key: str, content: bytes, content_type: str = "application/octet-stream") -> bool:
        """Upload raw bytes directly to Zoho Stratus (SDK first, then REST fallback)."""
        sdk_bucket = self._get_sdk_bucket()
        if sdk_bucket is not None:
            try:
                res = sdk_bucket.put_object(
                    key,
                    content,
                    options={"overwrite": "true", "content_type": content_type},
                )
                self._last_error = None
                self._last_upload_key = key
                self._last_upload_bytes = len(content)
                self._last_upload_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
                logger.info("Successfully uploaded %d bytes to Stratus key '%s'", len(content), key)
                return True
            except Exception as exc:
                msg = str(exc)
                if "405" in msg or "OPERATION_NOT_ALLOWED" in msg or "first time" in msg.lower():
                    self._stratus_first_session_blocked = True
                self._last_error = f"put_object failed for {key}: {msg}"
                logger.warning("Catalyst SDK Stratus put_object failed for %s: %s", key, msg)

        if self.is_rest_stratus_enabled():
            return self._upload_to_stratus(key, content)

        return False

    def download_raw_bytes(self, key: str) -> Optional[bytes]:
        """Download raw bytes directly from Zoho Stratus (SDK first, then REST fallback)."""
        sdk_bucket = self._get_sdk_bucket()
        if sdk_bucket is not None:
            try:
                data = sdk_bucket.get_object(key)
                if isinstance(data, (bytes, bytearray)) and len(data) > 0:
                    raw = bytes(data)
                    self._last_download_key = key
                    self._last_download_bytes = len(raw)
                    self._last_download_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    return raw
            except Exception as exc:
                logger.debug("Catalyst SDK Stratus get_object miss/error for %s: %s", key, exc)

        if self.is_rest_stratus_enabled():
            try:
                url = f"{self._endpoint()}/{self._bucket_name()}/{key}"
                headers = {}
                auth = None
                if self._secret_key():
                    auth = (self._access_key(), self._secret_key())
                elif self._access_key():
                    headers["Authorization"] = f"Zoho-oauthtoken {self._access_key()}"
                with httpx.Client(timeout=30.0) as client:
                    resp = client.get(url, headers=headers, auth=auth)
                    if resp.status_code == 200:
                        return resp.content
            except Exception as exc:
                logger.warning("Stratus REST download error for %s: %s", key, exc)

        return None

    def delete_remote_object(self, key: str) -> bool:
        """Delete an object from Zoho Stratus (SDK first, then REST fallback)."""
        sdk_bucket = self._get_sdk_bucket()
        if sdk_bucket is not None:
            try:
                sdk_bucket.delete_object(key)
                return True
            except Exception as exc:
                logger.warning("Catalyst SDK Stratus delete_object failed for %s: %s", key, exc)

        if self.is_rest_stratus_enabled():
            try:
                url = f"{self._endpoint()}/{self._bucket_name()}/{key}"
                headers = {}
                auth = None
                if self._secret_key():
                    auth = (self._access_key(), self._secret_key())
                elif self._access_key():
                    headers["Authorization"] = f"Zoho-oauthtoken {self._access_key()}"
                with httpx.Client(timeout=10.0) as client:
                    client.delete(url, headers=headers, auth=auth)
                return True
            except Exception as exc:
                logger.warning("Stratus REST delete error for %s: %s", key, exc)

        return False

    def save_file(self, subfolder: str, filename: str, content: bytes) -> str:
        """Persist a file to Zoho Stratus (removing local temp copy) or local disk when offline.

        Fixes D-2: when Stratus is enabled and upload succeeds, NO local copy is left on /tmp disk.
        """
        if self.is_stratus_enabled():
            key = f"{subfolder}/{filename}"
            if self.upload_raw_bytes(key, content):
                # Clean up any stale local copy if present
                stale = (self.local_root or settings.STORAGE_DIR) / subfolder / filename
                try:
                    stale.unlink(missing_ok=True)
                except Exception:
                    pass
                return key

        local_path = self._get_local_path(subfolder, filename)
        local_path.write_bytes(content)
        return str(local_path)

    def check_free_disk_for_upload(self, required_bytes: int, target_dir: Optional[Path] = None) -> None:
        """Guard against filling ephemeral disk; raises HTTP 503 if free < ratio * required_bytes."""
        from backend.app.core.errors import AppError

        check_dir = target_dir or Path(tempfile.gettempdir())
        check_dir.mkdir(parents=True, exist_ok=True)
        free_bytes = shutil.disk_usage(str(check_dir)).free
        min_required = int(max(1, required_bytes) * float(getattr(settings, "UPLOAD_MIN_FREE_DISK_RATIO", 2.0)))
        if free_bytes < min_required:
            raise AppError(
                status_code=503,
                code="insufficient_disk_space",
                message="Server storage is temporarily low. Please retry upload shortly.",
                details={"free_bytes": free_bytes, "min_required_bytes": min_required},
            )

    def upload_file_path(
        self,
        key: str,
        local_path: Path,
        content_type: str = "application/octet-stream",
    ) -> bool:
        """Stream a file from disk directly to Zoho Stratus using a BufferedReader (no full RAM copy)."""
        sdk_bucket = self._get_sdk_bucket()
        size_bytes = local_path.stat().st_size if local_path.exists() else 0
        if sdk_bucket is not None:
            try:
                with open(local_path, "rb") as fh:
                    sdk_bucket.put_object(
                        key,
                        fh,
                        options={"overwrite": "true", "content_type": content_type},
                    )
                self._last_error = None
                self._last_upload_key = key
                self._last_upload_bytes = size_bytes
                self._last_upload_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
                return True
            except Exception as exc:
                self._last_error = f"stream put_object failed for {key}: {exc}"
                logger.warning("Catalyst SDK Stratus streaming put_object failed for %s: %s", key, exc)

        if self.is_rest_stratus_enabled():
            try:
                url = f"{self._endpoint()}/{self._bucket_name()}/{key}"
                headers = {"Content-Type": content_type, "x-amz-acl": "private"}
                auth = None
                if self._secret_key():
                    auth = (self._access_key(), self._secret_key())
                elif self._access_key():
                    headers["Authorization"] = f"Zoho-oauthtoken {self._access_key()}"

                def _file_iter():
                    with open(local_path, "rb") as fh:
                        while True:
                            chunk = fh.read(1024 * 1024)
                            if not chunk:
                                break
                            yield chunk

                with httpx.Client(timeout=120.0) as client:
                    resp = client.put(url, content=_file_iter(), headers=headers, auth=auth)
                    return resp.status_code in {200, 201, 204}
            except Exception as exc:
                logger.warning("Stratus REST streaming upload failed for %s: %s", key, exc)

        return False

    def save_file_from_path(
        self,
        subfolder: str,
        filename: str,
        temp_path: Path,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Store an uploaded temp file to Stratus (deleting temp) or move to local storage dir."""
        if self.is_stratus_enabled():
            key = f"{subfolder}/{filename}"
            if self.upload_file_path(key, temp_path, content_type=content_type):
                try:
                    temp_path.unlink(missing_ok=True)
                except Exception:
                    pass
                return key

        dest = self._get_local_path(subfolder, filename)
        shutil.move(str(temp_path), str(dest))
        return str(dest)

    def delete_prefix(self, prefix: str) -> int:
        """Delete all local and Stratus objects matching a prefix (GDPR erasure / retention / part cleanup)."""
        clean_prefix = prefix.strip("/")
        if not clean_prefix:
            return 0
        deleted = 0

        # 1. Local disk cleanup
        root = self.local_root or settings.STORAGE_DIR
        parts = clean_prefix.split("/", 1)
        if parts:
            base_dir = root / parts[0]
            if base_dir.exists():
                sub_prefix = parts[1] if len(parts) > 1 else ""
                for candidate in list(base_dir.rglob("*")):
                    if candidate.is_file():
                        rel = candidate.relative_to(base_dir).as_posix()
                        if not sub_prefix or rel.startswith(sub_prefix):
                            try:
                                candidate.unlink()
                                deleted += 1
                            except Exception as exc:
                                logger.warning("Local prefix delete failed for %s: %s", candidate, exc)
                # Remove empty subdirs inside upload_parts
                for d in sorted(base_dir.rglob("*"), reverse=True):
                    if d.is_dir():
                        try:
                            d.rmdir()
                        except OSError:
                            pass

        # 2. Stratus cleanup
        sdk_bucket = self._get_sdk_bucket()
        if sdk_bucket is not None:
            try:
                next_token = None
                while True:
                    res = sdk_bucket.list_paged_objects(prefix=clean_prefix, max_keys=100, next_token=next_token)
                    contents = getattr(res, "contents", None) or (res.get("contents") if isinstance(res, dict) else []) or []
                    keys = []
                    for item in contents:
                        k = getattr(item, "key", None) or (item.get("key") if isinstance(item, dict) else None)
                        if k:
                            keys.append(k)
                    for k in keys:
                        try:
                            sdk_bucket.delete_object(k)
                            deleted += 1
                        except Exception as exc:
                            logger.warning("Stratus prefix delete failed for %s: %s", k, exc)
                    truncated = getattr(res, "truncated", False) or (res.get("truncated") if isinstance(res, dict) else False)
                    next_token = getattr(res, "next_continuation_token", None) or (res.get("next_continuation_token") if isinstance(res, dict) else None)
                    if not truncated or not next_token:
                        break
            except Exception as exc:
                logger.warning("Stratus list_paged_objects failed for prefix %s: %s", clean_prefix, exc)

        return deleted

    def list_part_indices(self, session_id: str) -> List[int]:
        """Return sorted uploaded part indices across Stratus AND local staging dir."""
        indices: set[int] = set()
        part_dir = (self.local_root or settings.STORAGE_DIR) / "upload_parts" / session_id
        if part_dir.exists():
            for f in part_dir.iterdir():
                if f.is_file() and f.name.isdigit():
                    indices.add(int(f.name))

        sdk_bucket = self._get_sdk_bucket()
        if sdk_bucket is not None:
            prefix = f"upload_parts/{session_id}/"
            try:
                next_token = None
                while True:
                    res = sdk_bucket.list_paged_objects(prefix=prefix, max_keys=100, next_token=next_token)
                    contents = getattr(res, "contents", None) or (res.get("contents") if isinstance(res, dict) else []) or []
                    for item in contents:
                        k = getattr(item, "key", None) or (item.get("key") if isinstance(item, dict) else None)
                        if k and k.startswith(prefix):
                            tail = k[len(prefix):]
                            if tail.isdigit():
                                indices.add(int(tail))
                    truncated = getattr(res, "truncated", False) or (res.get("truncated") if isinstance(res, dict) else False)
                    next_token = getattr(res, "next_continuation_token", None) or (res.get("next_continuation_token") if isinstance(res, dict) else None)
                    if not truncated or not next_token:
                        break
            except Exception as exc:
                logger.warning("Stratus list_part_indices failed for %s: %s", session_id, exc)

        return sorted(indices)

    def list_local_part_indices(self, session_id: str) -> List[int]:
        """Backwards-compatible alias that checks both local staging and Stratus."""
        return self.list_part_indices(session_id)

    def save_upload_part(self, session_id: str, part_index: int, temp_path: Path) -> Tuple[str, int]:
        """Persist a single chunked recording part.

        In staging/production when Stratus is configured, a Stratus upload failure MUST raise
        HTTP 503 instead of silently falling back to ephemeral local disk.
        """
        from backend.app.core.errors import AppError

        size_bytes = temp_path.stat().st_size
        part_name = f"{part_index:05d}"
        env_name = (getattr(settings, "ENVIRONMENT", "") or "").strip().lower()
        strict_stratus = env_name in ("staging", "production")

        if self.is_stratus_enabled():
            key = f"upload_parts/{session_id}/{part_name}"
            if self.upload_file_path(key, temp_path, content_type="application/octet-stream"):
                try:
                    temp_path.unlink(missing_ok=True)
                except Exception:
                    pass
                return key, size_bytes
            if strict_stratus:
                raise AppError(
                    status_code=503,
                    code="storage_upload_failed",
                    message="Object storage temporarily unavailable while saving upload part. Please retry.",
                )
        elif strict_stratus:
            raise AppError(
                status_code=503,
                code="storage_unavailable",
                message="Object storage is required in staging/production for chunked uploads.",
            )

        dest_dir = (self.local_root or settings.STORAGE_DIR) / "upload_parts" / session_id
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / part_name
        shutil.move(str(temp_path), str(dest))
        return str(dest), size_bytes

    def assemble_upload_parts(
        self,
        session_id: str,
        total_parts: int,
        final_filename: str,
        content_type: str = "video/webm",
    ) -> Tuple[str, int]:
        """Verify contiguous parts 0..total_parts-1, assemble to final recording, and clean up parts.

        Disk-space requirement: `/tmp` (or system temp dir) temporarily holds the assembled file
        during finalize, so free space must be >= final recording size (checked up to 200 MB cap).
        """
        from backend.app.core.errors import AppError

        if total_parts <= 0 or total_parts > int(getattr(settings, "MAX_UPLOAD_PARTS", 64)):
            raise AppError(status_code=400, code="invalid_part_count", message="Invalid total part count.")

        # Require enough /tmp headroom for the assembled output before starting finalize
        est_bytes = min(
            int(getattr(settings, "MAX_VIDEO_UPLOAD_BYTES", 200 * 1024 * 1024)),
            total_parts * int(getattr(settings, "CHUNKED_PART_SIZE_BYTES", 5 * 1024 * 1024)),
        )
        self.check_free_disk_for_upload(max(1024 * 1024, est_bytes // 2))

        tmp_fd, tmp_name = tempfile.mkstemp(prefix=f"pluto_asm_{session_id}_", suffix=".webm")
        os.close(tmp_fd)
        assembled_path = Path(tmp_name)
        total_bytes = 0
        max_bytes = int(getattr(settings, "MAX_VIDEO_UPLOAD_BYTES", 200 * 1024 * 1024))

        try:
            with open(assembled_path, "wb") as out_fh:
                for idx in range(total_parts):
                    part_name = f"{idx:05d}"
                    local_part = (self.local_root or settings.STORAGE_DIR) / "upload_parts" / session_id / part_name
                    if local_part.exists():
                        with open(local_part, "rb") as in_fh:
                            while True:
                                buf = in_fh.read(1024 * 1024)
                                if not buf:
                                    break
                                total_bytes += len(buf)
                                if total_bytes > max_bytes:
                                    raise AppError(
                                        status_code=413,
                                        code="recording_too_large",
                                        message=f"Recording exceeds maximum permitted size of {max_bytes // (1024 * 1024)} MB.",
                                    )
                                out_fh.write(buf)
                    elif self.is_stratus_enabled():
                        data = self.download_raw_bytes(f"upload_parts/{session_id}/{part_name}")
                        if data is None:
                            raise AppError(
                                status_code=400,
                                code="missing_upload_part",
                                message=f"Missing upload part {idx}. Please retry uploading that part.",
                            )
                        total_bytes += len(data)
                        if total_bytes > max_bytes:
                            raise AppError(
                                status_code=413,
                                code="recording_too_large",
                                message=f"Recording exceeds maximum permitted size of {max_bytes // (1024 * 1024)} MB.",
                            )
                        out_fh.write(data)
                    else:
                        raise AppError(
                            status_code=400,
                            code="missing_upload_part",
                            message=f"Missing upload part {idx}. Please retry uploading that part.",
                        )

            stored_ref = self.save_file_from_path("recordings", final_filename, assembled_path, content_type=content_type)
            self.delete_prefix(f"upload_parts/{session_id}")
            return stored_ref, total_bytes
        finally:
            assembled_path.unlink(missing_ok=True)

    def _upload_to_stratus(self, key: str, content: bytes) -> bool:
        """Upload byte buffer to Zoho Catalyst Stratus REST endpoint."""
        try:
            url = f"{self._endpoint()}/{self._bucket_name()}/{key}"
            headers = {
                "Content-Type": "application/octet-stream",
                "x-amz-acl": "private",
            }
            auth = None
            if self._secret_key():
                auth = (self._access_key(), self._secret_key())
            elif self._access_key():
                headers["Authorization"] = f"Zoho-oauthtoken {self._access_key()}"
            with httpx.Client(timeout=30.0) as client:
                resp = client.put(url, content=content, headers=headers, auth=auth)
                return resp.status_code in {200, 201, 204}
        except Exception as exc:
            logger.warning("[StorageService] Stratus REST upload error for %s (local copy intact): %s", key, exc)
            return False

    def get_file_bytes(self, subfolder: str, filename: str) -> Optional[bytes]:
        """Read file bytes from local disk, falling back to Zoho Stratus."""
        local_path = (self.local_root or settings.STORAGE_DIR) / subfolder / filename
        if local_path.exists() and local_path.is_file():
            return local_path.read_bytes()

        if self.is_stratus_enabled():
            key = f"{subfolder}/{filename}"
            return self.download_raw_bytes(key)

        return None

    def get_file_path(self, subfolder: str, filename: str) -> Optional[Path]:
        """Return local file Path if present on disk (hydrating from Stratus if missing locally)."""
        local_path = (self.local_root or settings.STORAGE_DIR) / subfolder / filename
        if local_path.exists() and local_path.is_file():
            return local_path
        if self.is_stratus_enabled():
            remote = self.download_raw_bytes(f"{subfolder}/{filename}")
            if remote:
                local_path.parent.mkdir(parents=True, exist_ok=True)
                local_path.write_bytes(remote)
                return local_path
        return None

    def get_presigned_url(self, subfolder: str, filename: str, expires_in_seconds: int = 3600) -> Optional[str]:
        """Generate or return a download URL for a file in Stratus object storage.

        Returns None in local workstation mode (where media is served directly via REST endpoints).
        """
        if not self.is_stratus_enabled():
            return None
        key = f"{subfolder}/{filename}"
        if self._endpoint():
            return f"{self._endpoint()}/{self._bucket_name()}/{key}"
        sdk_bucket = self._get_sdk_bucket()
        if sdk_bucket is not None:
            return f"{sdk_bucket.bucket_domain}/{key}"
        return None

    def delete_file(self, subfolder: str, filename: str) -> bool:
        """Delete file from both local storage and Zoho Stratus."""
        success = True
        local_path = (self.local_root or settings.STORAGE_DIR) / subfolder / filename
        if local_path.exists():
            try:
                local_path.unlink()
            except Exception as exc:
                logger.warning("[StorageService] Error deleting local file %s: %s", local_path, exc)
                success = False

        if self.is_stratus_enabled():
            self.delete_remote_object(f"{subfolder}/{filename}")

        return success

    def delete_candidate_data(self, video_filenames: list[str], resume_keys: list[str]) -> bool:
        """GDPR Right to Erasure: Purge all candidate recordings and resumes."""
        all_deleted = True
        for vf in video_filenames:
            if vf:
                if not self.delete_file("recordings", vf):
                    all_deleted = False

        for rk in resume_keys:
            if rk:
                if not self.delete_file("resumes", rk):
                    all_deleted = False

        return all_deleted

    def migrate_filestore_to_stratus(self) -> bool:
        """Migrate legacy Zoho Catalyst File Store database snapshot to Zoho Stratus (pre-Oct 2026 EOL)."""
        if not self.is_stratus_enabled():
            return False
        try:
            from backend.app.services.catalyst_cloud_db import download_db_snapshot_from_filestore

            existing_stratus = self.download_raw_bytes("db_snapshots/pluto.db")
            if existing_stratus and isinstance(existing_stratus, (bytes, bytearray)) and bytes(existing_stratus).startswith(b"SQLite format 3"):
                return True

            raw = download_db_snapshot_from_filestore()
            if raw and isinstance(raw, (bytes, bytearray)) and bytes(raw).startswith(b"SQLite format 3"):
                ok = self.upload_raw_bytes("db_snapshots/pluto.db", bytes(raw), content_type="application/x-sqlite3")
                if ok:
                    logger.info("Successfully migrated SQLite DB snapshot from deprecated File Store to Zoho Stratus (%d bytes).", len(raw))
                    return True
            return False
        except Exception as exc:
            logger.debug("File Store to Stratus migration skipped: %s", exc)
            return False


storage_service = StorageService()


async def stream_upload_to_tempfile(
    upload_file,
    *,
    max_bytes: int,
    chunk_bytes: int = 1024 * 1024,
    magic_validator: Optional[Callable[[bytes], None]] = None,
    suffix: str = ".bin",
) -> Tuple[Path, int]:
    """Stream an UploadFile in fixed chunks to a temp file, validating size and magic bytes mid-stream.

    Guarantees temp file deletion if empty, oversized, invalid magic bytes, or client aborts.
    """
    from fastapi import HTTPException

    tmp_fd, tmp_name = tempfile.mkstemp(prefix="pluto_up_", suffix=suffix)
    os.close(tmp_fd)
    temp_path = Path(tmp_name)
    total_bytes = 0
    first_chunk_checked = False

    try:
        with open(temp_path, "wb") as out_fh:
            while True:
                chunk = await upload_file.read(chunk_bytes)
                if not chunk:
                    break
                if not first_chunk_checked:
                    if magic_validator is not None:
                        magic_validator(chunk[:64])
                    first_chunk_checked = True
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds maximum permitted size of {max_bytes // (1024 * 1024)} MB.",
                    )
                out_fh.write(chunk)

        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        return temp_path, total_bytes
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
