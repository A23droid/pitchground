"""Private media via short-lived URLs issued by the pitchground-media function."""
from __future__ import annotations

import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import BinaryIO

import httpx

PREFIX = "supabase://"
_OBJECT = re.compile(
    r"[a-zA-Z0-9_-]{1,80}/[a-zA-Z0-9_-]{1,80}/(audio|video)-[0-9a-f]{32}"
    r"\.(webm|wav|mp4|m4a|mp3|ogg|mov|flac)"
)


def _validate(path: str) -> tuple[str, str, int]:
    match = _OBJECT.fullmatch(path)
    if not match:
        raise RuntimeError("Invalid recording path or file type.")
    kind, extension = match.groups()
    default = "16" if kind == "audio" else "64"
    limit = int(os.getenv(f"MAX_{kind.upper()}_UPLOAD_MB", default)) * 1024**2
    return kind, extension, limit


def _sign(client: httpx.Client, action: str, path: str) -> str:
    origin = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    token = os.getenv("PITCHGROUND_MEDIA_TOKEN", "").strip()
    if not re.fullmatch(r"https://[a-z0-9-]+\.supabase\.co", origin) or not token:
        raise RuntimeError("Supabase media storage is not configured.")
    response = client.post(
        f"{origin}/functions/v1/pitchground-media",
        headers={"Authorization": f"Bearer {token}"},
        json={"action": action, "path": path},
    )
    response.raise_for_status()
    url = response.json()["url"]
    if not isinstance(url, str) or not url.startswith(origin + "/"):
        raise RuntimeError("Invalid media storage URL.")
    return url


def upload(session_id: str, attempt_id: str, field: str, filename: str, data: bytes | BinaryIO) -> str:
    suffix = Path(filename).suffix.lower()
    path = f"{session_id}/{attempt_id}/{field}-{uuid.uuid4().hex}{suffix}"
    kind, extension, limit = _validate(path)
    subtype = {"m4a": "mp4", "mp3": "mpeg", "mov": "quicktime"}.get(extension, extension)
    try:
        if isinstance(data, bytes):
            size = len(data)
        else:
            size = data.seek(0, os.SEEK_END)
            data.seek(0)
        if not 0 < size <= limit:
            raise RuntimeError("Invalid recording size.")
        with httpx.Client(timeout=60, follow_redirects=False) as client:
            url = _sign(client, "upload", path)
            # HTTPX streams file objects in bounded chunks. Never send the signer token here.
            response = client.put(url, headers={"Content-Type": f"{kind}/{subtype}"}, content=data)
            response.raise_for_status()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError, KeyError, OSError):
        raise RuntimeError("Could not upload the recording. Please retry.") from None
    return PREFIX + path


def download(path: str) -> str:
    _, extension, limit = _validate(path)
    temporary = None
    try:
        with httpx.Client(timeout=60, follow_redirects=False) as client:
            url = _sign(client, "download", path)
            with client.stream("GET", url) as response:
                response.raise_for_status()
                with tempfile.NamedTemporaryFile(delete=False, suffix=f".{extension}") as output:
                    temporary = output.name
                    size = 0
                    for chunk in response.iter_bytes(64 * 1024):
                        size += len(chunk)
                        if size > limit:
                            raise ValueError("Oversized recording")
                        output.write(chunk)
                    if not size:
                        raise ValueError("Empty recording")
        return temporary
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError, KeyError, OSError):
        if temporary:
            Path(temporary).unlink(missing_ok=True)
        raise RuntimeError("Could not download the stored recording. Retry analysis.") from None
