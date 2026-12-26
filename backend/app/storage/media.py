from __future__ import annotations

import tempfile
import shutil
import os
from typing import BinaryIO
from pathlib import Path

import httpx
from starlette.concurrency import run_in_threadpool

from app.config import (
    MEDIA_DIR,
    NHOST_ADMIN_SECRET,
    NHOST_STORAGE_BUCKET,
    STORAGE_BACKEND,
    ensure_data_dirs,
    nhost_storage_base_url,
)

from app.storage import supabase

NHOST_PREFIX = "nhost://"
REMOTE_PREFIXES = (NHOST_PREFIX, supabase.PREFIX)


def attempt_dir(session_id: str, attempt_id: str) -> Path:
    ensure_data_dirs()
    path = MEDIA_DIR / session_id / attempt_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _nhost_headers() -> dict[str, str]:
    # hasura-storage accepts admin secret for server-side ops
    return {"x-hasura-admin-secret": NHOST_ADMIN_SECRET}


async def _save_local(session_id: str, attempt_id: str, field: str, filename: str, data: bytes | BinaryIO) -> str:
    directory = attempt_dir(session_id, attempt_id)
    suffix = Path(filename).suffix or (".webm" if field == "audio" else ".mp4")
    dest = directory / f"{field}{suffix}"
    with dest.open("wb") as output:
        if isinstance(data, bytes):
            output.write(data)
        else:
            shutil.copyfileobj(data, output, 64 * 1024)
    return str(dest)


async def _save_nhost(session_id: str, attempt_id: str, field: str, filename: str, data: bytes | BinaryIO) -> str:
    base = nhost_storage_base_url()
    if not base or not NHOST_ADMIN_SECRET:
        raise RuntimeError("Nhost storage is not configured (NHOST_SUBDOMAIN/REGION/ADMIN_SECRET).")

    suffix = Path(filename).suffix or (".webm" if field == "audio" else ".mp4")
    object_name = f"{session_id}/{attempt_id}/{field}{suffix}"
    content_type = "audio/webm" if field == "audio" else "video/webm"
    if suffix == ".wav":
        content_type = "audio/wav"

    files = {"file[]": (object_name, data, content_type)}
    form = {"bucket-id": NHOST_STORAGE_BUCKET}
    async with httpx.AsyncClient(timeout=60) as client:
        res = await client.post(f"{base}/files", headers=_nhost_headers(), data=form, files=files)
    if res.status_code >= 400:
        raise RuntimeError(f"Nhost upload failed ({res.status_code}): {res.text[:300]}")

    payload = res.json()
    processed = payload.get("processedFiles") or payload.get("processed_files") or []
    if not processed:
        raise RuntimeError(f"Nhost upload returned no file id: {payload}")
    file_id = processed[0].get("id")
    if not file_id:
        raise RuntimeError(f"Nhost upload missing id: {processed[0]}")
    return f"{NHOST_PREFIX}{file_id}"


import logging

logger = logging.getLogger(__name__)


async def save_upload(session_id: str, attempt_id: str, field: str, filename: str, data: bytes | BinaryIO) -> str:
    if STORAGE_BACKEND == "supabase":
        return await run_in_threadpool(supabase.upload, session_id, attempt_id, field, filename, data)
    if STORAGE_BACKEND == "nhost":
        return await _save_nhost(session_id, attempt_id, field, filename, data)
    if STORAGE_BACKEND == "local":
        return await _save_local(session_id, attempt_id, field, filename, data)
    raise RuntimeError("Unknown media storage backend.")


def resolve_local_path(ref: str) -> str:
    """Return a local path, downloading private cloud objects to temporary files."""
    if not ref:
        return ""
    if ref.startswith(supabase.PREFIX):
        return supabase.download(ref[len(supabase.PREFIX):])
    if not ref.startswith(NHOST_PREFIX):
        return ref

    file_id = ref[len(NHOST_PREFIX) :]
    base = nhost_storage_base_url()
    if not base or not NHOST_ADMIN_SECRET:
        raise RuntimeError("Nhost media storage is not configured")

    url = f"{base}/files/{file_id}"
    maximum = int(os.getenv("MAX_VIDEO_UPLOAD_MB", "64")) * 1024**2
    path = None
    try:
        with httpx.Client(timeout=60) as client, client.stream("GET", url, headers=_nhost_headers()) as response:
            response.raise_for_status()
            suffix = ".wav" if ".wav" in response.headers.get("content-disposition", "") else ".webm"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as output:
                path = output.name
                size = 0
                for chunk in response.iter_bytes(64 * 1024):
                    size += len(chunk)
                    if size > maximum:
                        raise RuntimeError("Stored recording exceeds the media size limit")
                    output.write(chunk)
        return path
    except Exception as exc:
        if path:
            Path(path).unlink(missing_ok=True)
        raise RuntimeError("Could not download the stored recording. Retry analysis.") from exc
