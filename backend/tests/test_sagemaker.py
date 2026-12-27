"""AWS transport and orchestration contracts; all provider/model outputs are explicit test doubles."""
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.ml import sagemaker as sm


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **kwargs):
        self.objects[Key] = Body

    def upload_file(self, source, bucket, key, **kwargs):
        assert kwargs["Config"].use_threads is False
        self.objects[key] = Path(source).read_bytes()

    def list_objects_v2(self, Bucket, Prefix, MaxKeys):
        return {"Contents": [{"Key": k} for k in sorted(self.objects) if k.startswith(Prefix)][:MaxKeys]}

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_object(self, Bucket, Key):
        return {"ContentLength": len(self.objects[Key])}

    def download_file(self, bucket, key, path, **kwargs):
        Path(path).write_bytes(self.objects[key])


@pytest.fixture
def aws(monkeypatch, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    for key, value in {"ML_EXECUTION_MODE": "sagemaker", "AWS_REGION": "us-east-1",
        "SAGEMAKER_ENDPOINT_NAME": "test-ml", "SAGEMAKER_BUCKET": "test-pitchground",
        "SAGEMAKER_JOB_PREFIX": "pitchground/jobs", "SAGEMAKER_OUTPUT_PREFIX": "pitchground/results"}.items():
        monkeypatch.setenv(key, value)
    s3 = FakeS3()
    def invoke(**kwargs):
        manifest = json.loads(s3.objects[kwargs["InputLocation"].split("test-pitchground/")[1]])
        assert manifest["job_id"] == kwargs["InferenceId"]
        assert kwargs["InvocationTimeoutSeconds"] == 900
        return {"OutputLocation": f"s3://test-pitchground/pitchground/results/output/{manifest['job_id']}.out",
                "FailureLocation": f"s3://test-pitchground/pitchground/results/failure/{manifest['job_id']}.error"}
    runtime = SimpleNamespace(invoke_endpoint_async=Mock(side_effect=invoke))
    monkeypatch.setattr(sm, "clients", lambda cfg: (s3, runtime))
    audio = tmp_path / "audio.webm"
    audio.write_bytes(b"explicit-test-recording" * 30)
    return s3, runtime, audio


def test_submission_polling_language_and_ownership(aws):
    s3, runtime, audio = aws
    job = sm.submit("learner-1", "speech", str(audio), payload={"language_hint": "hi"})
    manifest = next(json.loads(v) for k, v in s3.objects.items() if k.endswith("request.json"))
    assert manifest["payload"]["language_hint"] == "hi"
    assert sm.poll("learner-1", job["job_id"])["status"] == "queued"
    with pytest.raises(sm.SageMakerError) as missing:
        sm.poll("other-learner", job["job_id"])
    assert missing.value.status == 404
    output = {"text": "नमस्ते", "language": "hi", "metrics": {"filler_count": 2}}
    s3.objects[f"pitchground/results/output/{job['job_id']}.out"] = json.dumps({"version": 1, "job_id": job["job_id"], "result": output}).encode()
    assert sm.poll("learner-1", job["job_id"])["result"] == output
    assert runtime.invoke_endpoint_async.call_count == 1


@pytest.mark.parametrize("operation", ["speech", "attempt"])
def test_old_worker_alignment_retains_audio_and_never_turns_gaps_into_fillers(aws, operation):
    from app.ml.scoring_policy import load_policy, fluency_score
    from app.ml.speech_events import align_worker_result
    s3, _, audio = aws
    job = sm.submit("learner", operation, str(audio))
    transcript = {"text": "hello uhmmm again now", "language": "en", "words": [
        {"word": word, "start_sec": start, "end_sec": end} for word, start, end in
        [("hello", .4, .8), ("uhmmm", 1.2, 1.6), ("again", 2.5, 2.8), ("now", 4, 4.3)]
    ]}
    metrics = {"filler_detection": {"status": "complete", "audio_count": 1, "lexical_count": 0},
               "filler_events": [{"source": "audio", "start_sec": 1.9, "end_sec": 2.3, "confidence": .81}],
               "pause_count": 1, "filler_count": 1, "filler_rate": 25, "wpm": 48, "pause_ratio": .3}
    policy = load_policy()
    result = ({"transcript": transcript, "acoustic": metrics, "provenance": {"scoring_policy": policy},
               "fused": {"fluency": .7, "content": .85}}
              if operation == "attempt" else {**transcript, "metrics": metrics})
    key = f"pitchground/results/output/{job['job_id']}.out"
    s3.objects[key] = json.dumps({"version": 1, "job_id": job["job_id"], "result": result}).encode()
    aligned = sm.poll("learner", job["job_id"])["result"]
    if operation == "attempt":
        assert aligned["transcript"] == transcript
        assert aligned["fused"] == {"fluency": fluency_score(48, .3, 50, policy), "content": .85}
        assert aligned["provenance"]["filler_detection"] == aligned["acoustic"]["filler_detection"]
    else:
        assert aligned["words"] == transcript["words"] and aligned["text"] == transcript["text"]
        assert aligned["metrics"]["wpm"] == 61.5 and aligned["metrics"]["pause_ratio"] == .308
        assert aligned["metrics"]["response_latency_sec"] == .4 and aligned["metrics"]["silence_burst_count"] == 1
    acoustic = aligned["acoustic" if operation == "attempt" else "metrics"]
    assert acoustic["pause_events"] == [{"start_sec": 2.8, "end_sec": 4, "duration_sec": 1.2, "source": "word_gap"}]
    assert acoustic["pause_count"] == metrics["pause_count"]
    assert [e["source"] for e in acoustic["filler_events"]] == ["transcript", "audio"]
    assert acoustic["filler_events"][1]["confidence"] == .81
    assert acoustic["filler_count"] == 2 and acoustic["filler_rate"] == 50
    assert align_worker_result(json.loads(json.dumps(aligned)), operation) == aligned


def test_worker_failure_keeps_uncertain_totals_unavailable():
    from app.ml.speech_events import align_worker_result
    response = {"text": "uhmmm", "metrics": {
        "filler_events": [], "filler_detection": {"status": "unavailable"}}}
    acoustic = align_worker_result(response, "speech")["metrics"]
    assert acoustic["lexical_filler_count"] == 1
    assert acoustic["filler_count"] is None and acoustic["filler_rate"] is None
    assert acoustic["filler_events"][0]["start_sec"] is None


@pytest.mark.parametrize("failure", ["worker", "aws", "timeout", "wrong_job"])
def test_job_failures_are_not_fake_metrics(aws, monkeypatch, failure):
    s3, _, audio = aws
    job = sm.submit("learner", "speech", str(audio))
    if failure == "worker":
        s3.objects[f"pitchground/results/output/{job['job_id']}.out"] = json.dumps({"version": 1, "job_id": job["job_id"], "error": {"message": "Retry speech", "code": "invalid_recording"}}).encode()
    elif failure == "aws":
        s3.objects[f"pitchground/results/failure/{job['job_id']}.error"] = b'{}'
    elif failure == "timeout":
        monkeypatch.setattr(sm.time, "time", lambda: 1e12)
    else:
        s3.objects[f"pitchground/results/output/{job['job_id']}.out"] = b'{"version":1,"job_id":"another-job","result":{}}'
        with pytest.raises(sm.SageMakerError):
            sm.poll("learner", job["job_id"])
        return
    result = sm.poll("learner", job["job_id"])
    assert result["status"] == "failed"
    assert "result" not in result


def test_rejects_foreign_output_bucket_and_sanitizes_aws_error(aws):
    _, runtime, audio = aws
    runtime.invoke_endpoint_async.side_effect = None
    runtime.invoke_endpoint_async.return_value = {"OutputLocation": "s3://foreign/results/output"}
    with pytest.raises(sm.SageMakerError):
        sm.submit("learner", "speech", str(audio))
    runtime.invoke_endpoint_async.side_effect = RuntimeError("secret-credential-details")
    with pytest.raises(sm.SageMakerError) as error:
        sm.submit("learner", "speech", str(audio))
    assert "secret-credential-details" not in str(error.value)


@pytest.fixture
def practice_db(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.db import Base
    from app.models import Learner, Session as Practice, Attempt
    from app.agents.llm_client import LLMError
    monkeypatch.setattr("app.services.interview_result.review_answer", Mock(side_effect=LLMError("not_configured", "answers")))
    engine = create_engine("sqlite:///" + str(tmp_path / "isolated.db"), connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        learner = Learner(email="aws-test@example.com", display_name="AWS test")
        db.add(learner)
        db.flush()
        practice = Practice(learner_id=learner.id, topic="Plants", mode="interview", language="Hindi", phase="baseline_recording")
        db.add(practice)
        db.flush()
        attempt = Attempt(session_id=practice.id, role="baseline", prompt="पौधों को पानी क्यों चाहिए?",
            pressure_spec_json=json.dumps({"answer_rubric": {"key_points": ["growth"], "reference_answer": "Water supports growth."}}))
        db.add(attempt)
        db.commit()
        yield db, learner, practice, attempt
    engine.dispose()


def fixture_bundle(attempt):
    from app.ml.types import SignalBundle, Transcript, TranscriptWord, AcousticSignals, LanguageSignals, FusedDimensions, QualityFlags
    return SignalBundle(attempt_id=attempt.id,
        transcript=Transcript(text="पानी पौधों को मिट्टी से पोषण लेने और बढ़ने में मदद करता है", language="hi", words=[TranscriptWord(word="पानी", start_sec=0, end_sec=1)], provenance={"model": "test-double"}),
        acoustic=AcousticSignals(wpm=24, duration_sec=10, speech_duration_sec=5, filler_count=2),
        language=LanguageSignals(primary="hi"), fused=FusedDimensions(fluency=.5),
        quality=QualityFlags(audio_ok=True), provenance={"source": "recorded_media"})


@pytest.mark.parametrize("mode", ["interview", "debate", "impromptu", "language-diagnostic", "recovery-training"])
def test_all_modes_send_full_analysis_contract(aws, practice_db, mode):
    from app.orchestration.sagemaker_jobs import submit_attempt
    s3, _, audio = aws
    db, learner, practice, attempt = practice_db
    practice.mode = mode
    attempt.audio_path = str(audio)
    db.commit()
    submit_attempt(db, practice, attempt)
    manifest = next(json.loads(v) for k, v in s3.objects.items() if k.endswith("request.json"))
    payload = manifest["payload"]
    assert payload["config"]["question_key_points"] == ["growth"]
    assert payload["config"]["reference_answer"] == "Water supports growth."
    assert payload["config"]["defer_answer_review"] == (mode == "interview")
    assert payload["language_hint"] == "hi"
    assert payload["recovery"] == (mode == "recovery-training")
    assert attempt.analysis_status == "queued"
    assert json.loads(attempt.pressure_spec_json)["sagemaker_job_id"] == manifest["job_id"]


@pytest.mark.parametrize("mode", ["debate", "impromptu", "language-diagnostic", "recovery-training"])
def test_render_only_gemini_reviews_remote_speech_without_sending_credentials(aws, practice_db, monkeypatch, mode):
    import httpx
    from app.agents import llm_client
    from app.orchestration.sagemaker_jobs import submit_attempt, refresh_attempt
    from app.ml.types import TranscriptWord
    s3, _, audio = aws
    db, _, practice, attempt = practice_db
    practice.mode = mode
    attempt.audio_path = str(audio)
    attempt.pressure_spec_json = json.dumps({**json.loads(attempt.pressure_spec_json), "interruption_sec": 2})
    db.commit()
    monkeypatch.setenv("GEMINI_API_KEY", "secondary-test-only")
    monkeypatch.setattr(llm_client, "settings_for", lambda role:
                        llm_client.LLMSettings("primary-test-only", "https://provider.invalid", "model", 5, 1024))
    submit_attempt(db, practice, attempt)
    manifest = next(json.loads(v) for k, v in s3.objects.items() if k.endswith("request.json"))
    assert manifest["payload"]["config"]["defer_answer_review"] is True
    assert "test-only" not in json.dumps(manifest) + attempt.pressure_spec_json
    bundle = fixture_bundle(attempt)
    bundle.transcript.words.append(TranscriptWord(word="पौधों", start_sec=3, end_sec=4))
    if mode == "recovery-training":
        bundle.recovery = {"preInterruption": {"fluency": 77}, "postInterruption": {"fluency": 68},
                           "recoverySeconds": 1}
    s3.objects[f"pitchground/results/output/{manifest['job_id']}.out"] = json.dumps({
        "version": 1, "job_id": manifest["job_id"], "result": bundle.model_dump()}).encode()
    review = {"structure": .73, "correctness": .8, "relevance": .9, "coverage": .7, "specificity": .5,
              "feedback": "अपना उदाहरण विस्तार से समझाएँ।"}
    fallback = httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(review)}]}}]})
    calls = 3 if mode == "recovery-training" else 1
    post = Mock(side_effect=[httpx.Response(503), fallback] * calls)
    monkeypatch.setattr(llm_client.httpx, "post", post)
    refresh_attempt(db, practice, attempt)
    refresh_attempt(db, practice, attempt)
    assert post.call_count == 2 * calls
    assert attempt.analysis_status == "complete"
    data = json.loads(attempt.metrics.signal_bundle_json)
    assert data["fused"]["content"] == .8
    assert data["fused"]["structure"] == .73
    assert data["content"]["feedback"] == review["feedback"]
    assert data["provenance"]["answer_model"].startswith("gemini-")
    assert "test-only" not in attempt.metrics.signal_bundle_json
    if mode == "recovery-training":
        assert data["recovery"]["preInterruption"] == {"structure": 73, "fluency": 77}
        assert data["recovery"]["postInterruption"] == {"structure": 73, "fluency": 68}
        assert data["recovery"]["relevanceMaintained"] is True


def test_remote_result_advances_phase_and_persists_once(aws, practice_db):
    from app.orchestration.sagemaker_jobs import submit_attempt, refresh_attempt
    from app.models import ProfileSnapshot, TranscriptRow, AttemptMetrics
    s3, runtime, audio = aws
    db, learner, practice, attempt = practice_db
    attempt.audio_path = str(audio)
    db.commit()
    submit_attempt(db, practice, attempt)
    submit_attempt(db, practice, attempt)
    assert runtime.invoke_endpoint_async.call_count == 1
    job_id = json.loads(attempt.pressure_spec_json)["sagemaker_job_id"]
    bundle = fixture_bundle(attempt)
    s3.objects[f"pitchground/results/output/{job_id}.out"] = json.dumps({"version": 1, "job_id": job_id, "result": bundle.model_dump()}).encode()
    refresh_attempt(db, practice, attempt)
    refresh_attempt(db, practice, attempt)
    assert attempt.analysis_status == "complete"
    assert practice.phase == "baseline_analyzed"
    assert attempt.transcript.language == "hi"
    assert json.loads(attempt.metrics.signal_bundle_json)["acoustic"]["filler_count"] == 2
    assert db.query(ProfileSnapshot).count() == db.query(TranscriptRow).count() == db.query(AttemptMetrics).count() == 1


def test_short_interview_never_advances_or_saves_scores(aws, practice_db):
    from app.orchestration.sagemaker_jobs import submit_attempt, refresh_attempt
    s3, _, audio = aws
    db, _, practice, attempt = practice_db
    attempt.audio_path = str(audio)
    db.commit()
    submit_attempt(db, practice, attempt)
    job = json.loads(attempt.pressure_spec_json)["sagemaker_job_id"]
    bundle = fixture_bundle(attempt)
    bundle.transcript.text = "uh umm ahh"
    s3.objects[f"pitchground/results/output/{job}.out"] = json.dumps(
        {"version": 1, "job_id": job, "result": bundle.model_dump()}).encode()
    refresh_attempt(db, practice, attempt)
    assert attempt.analysis_status == "failed" and not attempt.metrics
    assert practice.phase == "baseline_recording" and not practice.baseline
    assert json.loads(practice.events[-1].payload_json)["code"] == "short_answer"


def test_evidence_saved_and_reused_across_pressure(aws, practice_db, monkeypatch):
    from app.api.rest.sessions import advance
    from app.models import Attempt
    from app.schemas.api import AdvanceBody
    from app.orchestration.orchestrator import store_analysis_bundle
    db, learner, practice, attempt = practice_db
    bundle = fixture_bundle(attempt)
    review = {name: {"score": score, "proof": bundle.transcript.text, "reason": "Review", "fix": "Suggestion"}
              for name, score in zip(["correctness","relevance","specificity","coverage","structure","clarity"],
                                     [.75, .5, .25, .5, .75, 1])}
    evaluator = Mock(return_value=review)
    monkeypatch.setattr("app.services.interview_result.review_answer", evaluator)
    monkeypatch.setattr("app.orchestration.orchestrator.render_prompt", Mock(return_value={
        "prompt_text": attempt.prompt, "reference_answer": "Water supports growth.", "key_points": ["growth"]}))
    store_analysis_bundle(db, practice, attempt, bundle)
    evaluator.assert_called_once_with(attempt.prompt, "Water supports growth.", ["growth"], bundle.transcript.text, "hi",
                                      provenance=bundle.provenance)
    body = AdvanceBody(from_phase="baseline_analyzed", baseline_attempt_id=attempt.id)
    assert advance(practice.id, body, db, learner)["phase"] == "pressure_prompt"
    assert advance(practice.id, body, db, learner)["phase"] == "pressure_prompt"
    baseline = json.loads(practice.baseline.vector_json)
    assert baseline["clarity"] == 1 and baseline["clarity"] != baseline["fluency"]
    advance(practice.id, AdvanceBody(from_phase="pressure_prompt"), db, learner)
    pressure = Attempt(session_id=practice.id, role="pressure", prompt=attempt.prompt,
                       pressure_spec_json=attempt.pressure_spec_json)
    db.add(pressure)
    db.commit()
    store_analysis_bundle(db, practice, pressure, fixture_bundle(pressure))
    assert evaluator.call_count == 1
    assert practice.phase == "pressure_analyzed"
    event = next(e for e in practice.events if e.event_type == "baseline_pressure_comparison")
    comparison = json.loads(event.payload_json)
    assert comparison["attempt_a"] == attempt.id and comparison["attempt_b"] == pressure.id
    assert any(row["metric"] == "content.clarity" and row["delta"] == 0 for row in comparison["rows"])


@pytest.mark.parametrize("failure", ["rate_limited", "provider_unavailable", "invalid_response"])
def test_timed_round_survives_unavailable_question_provider(practice_db, monkeypatch, failure):
    from app.agents.llm_client import LLMError
    from app.api.rest.sessions import advance
    from app.schemas.api import AdvanceBody
    from app.orchestration.orchestrator import store_analysis_bundle, create_attempt
    db, learner, practice, attempt = practice_db
    store_analysis_bundle(db, practice, attempt, fixture_bundle(attempt))
    generation = Mock(side_effect=LLMError(failure, "questions"))
    monkeypatch.setattr("app.orchestration.orchestrator.render_prompt", generation)
    body = AdvanceBody(from_phase="baseline_analyzed", baseline_attempt_id=attempt.id)
    for _ in range(2):
        result = advance(practice.id, body, db, learner)
        assert result["phase"] == "pressure_prompt"
        action = result["current_action"]
        assert action["question_spec"]["prompt_text"] == attempt.prompt
        assert action["pressure_spec"]["time_limit_sec"] == 20
        assert "answer_rubric" not in action and "reference_answer" not in action["question_spec"]
    assert generation.call_count == 1
    advance(practice.id, AdvanceBody(from_phase="pressure_prompt"), db, learner)
    pressure = create_attempt(db, practice, "pressure")
    assert json.loads(pressure.pressure_spec_json)["answer_rubric"] == json.loads(attempt.pressure_spec_json)["answer_rubric"]


def test_review_retry_is_scoped_and_does_not_duplicate_measurements(practice_db, monkeypatch):
    from app.api.rest.attempts import retry_review
    from app.agents.llm_client import LLMError
    from app.models import ProfileSnapshot, AttemptMetrics, LearnerDimensionScore
    from app.orchestration.orchestrator import store_analysis_bundle
    from fastapi import HTTPException
    db, learner, practice, attempt = practice_db
    bundle = fixture_bundle(attempt)
    review = {name: {"score": .75, "proof": bundle.transcript.text, "reason": "Review", "fix": "Suggestion"}
              for name in ["correctness", "relevance", "specificity", "coverage", "structure", "clarity"]}
    provider = Mock(side_effect=[LLMError("rate_limited", "answers", 10), review])
    monkeypatch.setattr("app.services.interview_result.review_answer", provider)
    store_analysis_bundle(db, practice, attempt, bundle)
    assert bundle.provenance["review_error"] == "rate_limited" and bundle.fused.structure is None
    with pytest.raises(HTTPException) as denied:
        retry_review(practice.id, attempt.id, db, SimpleNamespace(id="other"))
    assert denied.value.status_code == 404
    for _ in range(2):
        verified = retry_review(practice.id, attempt.id, db, learner)
        assert "review_error" not in verified["provenance"]
        assert verified["acoustic"] == bundle.acoustic.model_dump()
        assert verified["content"]["review"] == review
    assert provider.call_count == 2
    assert practice.phase == "baseline_analyzed"
    assert json.loads(practice.baseline.vector_json)["structure"] == .75
    assert db.query(ProfileSnapshot).count() == db.query(AttemptMetrics).count() == 1
    assert json.loads(db.query(ProfileSnapshot).one().payload_json)["fused"]["structure"] == .75
    assert db.query(LearnerDimensionScore).filter_by(dimension="structure").one().n == 1


def test_failed_submission_leaves_attempt_retryable(aws, practice_db):
    from app.orchestration.sagemaker_jobs import submit_attempt
    _, runtime, audio = aws
    db, _, practice, attempt = practice_db
    attempt.audio_path = str(audio)
    db.commit()
    runtime.invoke_endpoint_async.side_effect = RuntimeError("test outage")
    with pytest.raises(sm.SageMakerError):
        submit_attempt(db, practice, attempt)
    assert attempt.analysis_status == "pending"
    assert "sagemaker_job_id" not in json.loads(attempt.pressure_spec_json)


def test_worker_preserves_output_and_removes_downloads(aws, monkeypatch):
    import boto3
    from app import sagemaker_worker as worker
    from app.ml import speech_service
    s3, _, audio = aws
    job = sm.submit("learner", "speech", str(audio), payload={"language_hint": "hi"})
    request = next(json.loads(v) for k, v in s3.objects.items() if k.endswith("request.json"))
    monkeypatch.setattr(boto3, "client", lambda service: s3)
    monkeypatch.setattr(worker, "validate_duration", lambda path: None)
    paths = []
    expected = {"text": "नमस्ते", "language": "hi", "metrics": {"filler_count": 2}}
    def speech(path, hint):
        assert Path(path).exists() and hint == "hi"
        paths.append(path)
        return expected
    monkeypatch.setattr(speech_service, "speech_response", speech)
    response = worker.execute(request)
    assert response == {"version": 1, "job_id": job["job_id"], "result": expected}
    assert not Path(paths[0]).exists()
    request["audio"] = "pitchground/jobs/another/recording.webm"
    assert worker.execute(request)["error"]["code"] == "invalid_recording"


def test_api_can_start_with_model_imports_blocked(tmp_path):
    code = '''
import importlib.abc, sys
class BlockModels(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname.split(".")[0] in {"numpy", "torch", "transformers", "librosa", "cv2", "mediapipe", "faster_whisper", "av", "soundfile"}:
            raise RuntimeError("Heavy ML dependency imported on Render: " + fullname)
sys.meta_path.insert(0, BlockModels())
from app.main import app
from fastapi.testclient import TestClient
with TestClient(app) as client:
    assert client.get("/health").json()["ok"]
from app.ml.factory import get_analyzer
try:
    get_analyzer()
except RuntimeError as exc:
    assert "local model loading is disabled" in str(exc)
else:
    raise AssertionError("Local model was loaded")
print("API started without model runtimes")
'''
    env = {**os.environ, "ML_EXECUTION_MODE": "sagemaker", "AWS_REGION": "us-east-1",
        "SAGEMAKER_BUCKET": "test-pitchground", "SAGEMAKER_ENDPOINT_NAME": "test-ml",
        "DATABASE_URL": "sqlite:///" + str(tmp_path / "startup.db"), "JWT_SECRET": "isolated-sagemaker-test-secret-with-32-characters"}
    result = subprocess.run([sys.executable, "-c", code], env=env, cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_stt_api_queues_and_authenticates_job(aws, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.rest import stt
    from app.deps import get_current_learner
    api = FastAPI()
    api.include_router(stt.router)
    api.dependency_overrides[get_current_learner] = lambda: SimpleNamespace(id="learner")
    with TestClient(api) as client:
        response = client.post("/v1/stt/transcribe", files={"audio": ("recording.webm", b"test audio"*100)}, data={"language_hint": "hi"})
        assert response.status_code == 202
        job_id = response.json()["job_id"]
        assert client.get(f"/v1/stt/jobs/{job_id}").json()["status"] == "queued"
        monkeypatch.setenv("MAX_AUDIO_UPLOAD_MB", "0")
        assert client.post("/v1/stt/transcribe", files={"audio": ("audio.webm", b"a"*400)}).status_code == 413
    api.dependency_overrides.clear()
    assert TestClient(api).get(f"/v1/stt/jobs/{job_id}").status_code == 401


def test_attempt_http_roundtrip_and_learner_isolation(aws, practice_db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.rest import attempts, sessions
    from app.db import get_db
    from app.deps import get_current_learner
    s3, _, audio = aws
    db, learner, practice, attempt = practice_db
    attempt.audio_path = str(audio)
    db.commit()
    api = FastAPI()
    api.include_router(attempts.router)
    api.include_router(sessions.router)
    api.dependency_overrides[get_db] = lambda: db
    api.dependency_overrides[get_current_learner] = lambda: learner
    def forbidden(*args, **kwargs):
        raise AssertionError("Render must never run local inference")
    monkeypatch.setattr(attempts, "analyze_attempt_job", forbidden)
    url = f"/v1/sessions/{practice.id}/attempts/{attempt.id}"
    resume = "/v1/sessions/interview/resumable"
    with TestClient(api) as client:
        assert client.get(resume).json()[0]["analysis_status"] == "pending"
        assert client.post(url + "/complete").status_code == 202
        assert client.get(url).json()["analysis_status"] == "queued"
        saved = client.get(resume).json()[0]
        assert saved["attempt_id"] == attempt.id and saved["analysis_status"] == "queued"
        assert "audio_path" not in saved and "pressure_spec" not in saved
        assert client.post(url + "/complete").json()["analysis_status"] == "queued"
        assert aws[1].invoke_endpoint_async.call_count == 1
        job_id = json.loads(attempt.pressure_spec_json)["sagemaker_job_id"]
        s3.objects[f"pitchground/results/output/{job_id}.out"] = json.dumps({"version": 1, "job_id": job_id, "result": fixture_bundle(attempt).model_dump()}).encode()
        result = client.get(url)
        assert result.status_code == 200, result.text
        assert result.json()["analysis_status"] == "complete"
        assert result.json()["transcript_validated"]
        assert client.get(resume).json()[0]["analysis_status"] == "complete"
        assert client.get(f"/v1/sessions/{practice.id}").json()["phase"] == "baseline_analyzed"
        assert client.post(url + "/complete").json()["analysis_status"] == "complete"
        assert aws[1].invoke_endpoint_async.call_count == 1
        api.dependency_overrides[get_current_learner] = lambda: SimpleNamespace(id="another-learner")
        assert client.get(url).status_code == 403
        assert client.get(resume).json() == []


def test_deployment_and_invocation_match_aws_sdk_schema(aws):
    import importlib.util
    from botocore.session import get_session
    from botocore.validate import validate_parameters
    path = Path(__file__).resolve().parents[2] / "deploy" / "sagemaker" / "deploy_endpoint.py"
    spec = importlib.util.spec_from_file_location("deployment", path)
    deployment = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(deployment)
    plan = deployment.build_plan(SimpleNamespace(endpoint="test-ml", region="us-east-1", bucket="test-pitchground",
        image="123456789012.dkr.ecr.us-east-1.amazonaws.com/pitchground-ml:v1",
        role_arn="arn:aws:iam::123456789012:role/TestRole", secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:groq-test",
        instance_type="ml.m5.xlarge"))
    service = get_session().get_service_model("sagemaker")
    for key, operation in (("model", "CreateModel"), ("config", "CreateEndpointConfig"), ("endpoint", "CreateEndpoint")):
        validate_parameters(plan[key], service.operation_model(operation).input_shape)
    _, runtime, audio = aws
    sm.submit("learner", "speech", str(audio))
    service = get_session().get_service_model("sagemaker-runtime")
    validate_parameters(runtime.invoke_endpoint_async.call_args.kwargs, service.operation_model("InvokeEndpointAsync").input_shape)


def test_worker_attempt_keeps_vision_and_recovery_on_aws(aws, practice_db, monkeypatch):
    import boto3
    from app import sagemaker_worker as worker
    from app.ml import local_transcriber, real_analyzer, recovery
    from app.orchestration.sagemaker_jobs import submit_attempt
    s3, _, audio = aws
    db, _, practice, attempt = practice_db
    practice.mode = "recovery-training"
    attempt.audio_path = str(audio)
    video = audio.with_name("video.webm")
    video.write_bytes(b"explicit-video-test-double" * 30)
    attempt.video_path = str(video)
    db.commit()
    submit_attempt(db, practice, attempt)
    request = next(json.loads(v) for k, v in s3.objects.items() if k.endswith("request.json"))
    bundle = fixture_bundle(attempt)
    monkeypatch.setattr(boto3, "client", lambda service: s3)
    monkeypatch.setattr(worker, "validate_duration", lambda path: None)
    transcriber = Mock()
    transcriber.transcribe.return_value = bundle.transcript
    analyzer = Mock()
    analyzer.analyze_attempt.return_value = bundle
    monkeypatch.setattr(local_transcriber, "LocalWhisperTranscriber", lambda: transcriber)
    monkeypatch.setattr(real_analyzer, "RealAnalyzer", lambda: analyzer)
    measure = Mock(return_value={"source": "explicit-test-double"})
    monkeypatch.setattr(recovery, "measure_recovery", measure)
    output = worker.execute(request)
    assert "error" not in output, json.dumps({"output": output, "request": request}, ensure_ascii=False)
    media, transcript, config = analyzer.analyze_attempt.call_args.args
    assert not config.skip_vision and media.video_path
    assert config.practice_language == "hi" and transcript.language == "hi"
    assert output["result"]["recovery"] == {"source": "explicit-test-double"}
    assert measure.call_count == 1
    assert not Path(media.video_path).exists() and not Path(media.audio_path).exists()
