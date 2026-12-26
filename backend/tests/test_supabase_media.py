"""Exercise private-media transfers without network access or provider credentials."""
import asyncio
import io
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.storage import media, supabase


ORIGIN = "https://project.supabase.co"
SIGNED = ORIGIN + "/storage/v1/object/sign/recording?token=private-test-signature"
OBJECT = f"session/attempt/audio-{'a' * 32}.wav"


@pytest.fixture
def storage(monkeypatch, tmp_path):
    monkeypatch.setattr(media, "STORAGE_BACKEND", "supabase")
    monkeypatch.setenv("SUPABASE_URL", ORIGIN)
    monkeypatch.setenv("PITCHGROUND_MEDIA_TOKEN", "test-signer-token")
    monkeypatch.setattr(supabase.tempfile, "tempdir", str(tmp_path))
    client = httpx.Client
    handler = Mock()
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handler), **kw))
    return handler


def save(data, field="audio", filename="sample.wav"):
    return asyncio.run(media.save_upload("session", "attempt", field, filename, data))


@pytest.mark.parametrize(("kind", "ext", "mime"), [
    ("audio", "wav", "audio/wav"), ("audio", "m4a", "audio/mp4"), ("video", "webm", "video/webm"),
])
def test_round_trip(storage, tmp_path, kind, ext, mime):
    content = b"media" * 40000
    actions = []

    def respond(request):
        if request.method == "POST":
            assert str(request.url) == ORIGIN + "/functions/v1/pitchground-media"
            assert request.headers["Authorization"] == "Bearer test-signer-token"
            actions.append(json.loads(request.content))
            return httpx.Response(200, json={"url": SIGNED})
        assert "Authorization" not in request.headers
        assert str(request.url) == SIGNED
        if request.method == "PUT":
            assert request.headers["Content-Type"] == mime
            assert request.content == content
            return httpx.Response(200)
        assert request.method == "GET"
        return httpx.Response(200, content=content)

    storage.side_effect = respond
    ref = save(io.BytesIO(content), kind, f"Recording.{ext.upper()}")
    assert re.fullmatch(rf"supabase://session/attempt/{kind}-[a-f0-9]{{32}}\.{ext}", ref)
    local = Path(media.resolve_local_path(ref))
    assert local.parent == tmp_path and local.suffix == "." + ext and local.read_bytes() == content
    local.unlink()
    assert actions == [{"action": action, "path": ref.removeprefix("supabase://")}
                       for action in ("upload", "download")]


def test_fail_closed(storage, monkeypatch):
    with pytest.raises(RuntimeError):
        save(b"data", filename="unsupported.txt")
    with pytest.raises(RuntimeError):
        media.resolve_local_path("supabase://../" + OBJECT)
    monkeypatch.delenv("PITCHGROUND_MEDIA_TOKEN")
    with pytest.raises(RuntimeError):
        save(b"data")
    monkeypatch.setattr(media, "STORAGE_BACKEND", "unknown")
    with pytest.raises(RuntimeError):
        save(b"data")
    storage.assert_not_called()


@pytest.mark.parametrize("url", [ORIGIN + ".other.test/object", ORIGIN + ":8443/object", "http://project.supabase.co/object"])
def test_reject_other_origins(storage, url):
    storage.return_value = httpx.Response(200, json={"url": url})
    with pytest.raises(RuntimeError):
        save(b"data")
    assert storage.call_count == 1


def test_do_not_leak_signed_url_or_provider_errors(storage):
    storage.side_effect = [httpx.Response(200, json={"url": SIGNED}),
                           httpx.Response(403, text="private-provider-error")]
    with pytest.raises(RuntimeError) as error:
        save(b"data")
    assert "private" not in str(error.value) and "https://" not in str(error.value)
    assert error.value.__suppress_context__


def test_limits_remove_partial_downloads(storage, tmp_path, monkeypatch):
    monkeypatch.setenv("MAX_AUDIO_UPLOAD_MB", "1")
    content = b"x" * (1024**2 + 1)
    with pytest.raises(RuntimeError):
        save(content)
    storage.assert_not_called()
    storage.side_effect = [httpx.Response(200, json={"url": SIGNED}), httpx.Response(200, content=content)]
    with pytest.raises(RuntimeError):
        media.resolve_local_path("supabase://" + OBJECT)
    assert not list(tmp_path.iterdir())


def test_clean_download_after_failed_submission(storage, tmp_path, monkeypatch):
    from app.orchestration import sagemaker_jobs

    storage.side_effect = [httpx.Response(200, json={"url": SIGNED}), httpx.Response(200, content=b"data")]
    attempt = SimpleNamespace(id="attempt", role="baseline", prompt="Practice topic",
                              audio_path="supabase://" + OBJECT, video_path=None,
                              analysis_status="pending", pressure_spec_json="{}")
    session = SimpleNamespace(learner_id="learner", mode="impromptu", language="Hindi")
    monkeypatch.setattr(sagemaker_jobs.sagemaker, "submit", Mock(side_effect=RuntimeError("submission failed")))
    with pytest.raises(RuntimeError, match="submission failed"):
        sagemaker_jobs.submit_attempt(Mock(), session, attempt)
    assert not list(tmp_path.iterdir())
