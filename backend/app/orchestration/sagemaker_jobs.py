"""Submit durable remote jobs and apply their results exactly once."""
from __future__ import annotations
import json
import tempfile
from pathlib import Path
from app.agents.llm_client import LLMError, gemini_enabled
from app.ml import sagemaker
from app.ml.content import ContentEvaluator, content_score
from app.ml.types import AnalysisConfig, SignalBundle
from app.models import SessionEvent
from app.storage.media import REMOTE_PREFIXES, resolve_local_path


def _config(session, attempt, metadata):
    rubric = metadata.get("answer_rubric", {})
    hint = metadata.get("language") or {"Hindi": "hi", "English": "en", "Malayalam": "ml", "Mixed": "auto"}.get(session.language, "auto")
    return AnalysisConfig(practice_language=hint, question_key_points=rubric.get("key_points", []),
        question_prompt=attempt.prompt, reference_answer=rubric.get("reference_answer", ""),
        skip_vision=not bool(attempt.video_path), role=attempt.role,
        defer_answer_review=session.mode == "interview" or metadata.get("api_answer_review", False))


def submit_attempt(db, session, attempt):
    db.refresh(attempt, with_for_update=True)
    if attempt.analysis_status in ("queued", "complete"):
        return
    metadata = json.loads(attempt.pressure_spec_json or "{}")
    # Keep both LLM credentials on the API server. Only send the existing
    # deferral flag to the worker, and remember the choice across job polls.
    metadata["api_answer_review"] = gemini_enabled() and session.mode != "interview"
    config = _config(session, attempt, metadata)
    downloads = []
    try:
        paths = {}
        for kind, ref in (("audio", attempt.audio_path), ("video", attempt.video_path)):
            paths[kind] = resolve_local_path(ref) if ref else None
            if ref and ref.startswith(REMOTE_PREFIXES) and paths[kind]:
                downloads.append(Path(paths[kind]))
        job = sagemaker.submit(session.learner_id, "attempt", paths["audio"], video_path=paths["video"],
            payload={"attempt_id": attempt.id, "language_hint": config.practice_language, "config": config.model_dump(),
                     "recovery": session.mode == "recovery-training", "interruption_sec": metadata.get("interruption_sec")})
        metadata["sagemaker_job_id"] = job["job_id"]
        attempt.pressure_spec_json = json.dumps(metadata)
        attempt.analysis_status = "queued"
        attempt.status = "queued"
        db.commit()
    finally:
        for path in downloads:
            if path.resolve().parent == Path(tempfile.gettempdir()).resolve():
                path.unlink(missing_ok=True)


def _review_remote_content(session, attempt, metadata, bundle):
    """Use the same content evaluator and scoring rules as local recording analysis."""
    config = _config(session, attempt, metadata)
    evaluator = ContentEvaluator()
    transcript = bundle.transcript
    bundle.content = evaluator.review(transcript.text, transcript.language, config, bundle.provenance)
    bundle.fused.structure = bundle.content.structure
    bundle.fused.content = content_score(bundle.content)
    if session.mode != "recovery-training":
        return
    # Mirror the worker's interruption split. Keep all waveform-derived
    # measurements on AWS and grade only the two actual transcript spans here.
    cut = metadata.get("interruption_sec")
    if not isinstance(cut, (int, float)) or not bundle.recovery:
        raise LLMError("invalid_response", "answers")
    for name, words in (
        ("preInterruption", [w.word for w in transcript.words if w.end_sec <= cut]),
        ("postInterruption", [w.word for w in transcript.words if w.start_sec >= cut]),
    ):
        if not words or not isinstance(bundle.recovery.get(name), dict):
            raise LLMError("invalid_response", "answers")
        review = evaluator.review(" ".join(words), transcript.language, config)
        bundle.recovery[name]["structure"] = round(review.structure * 100)
        if name == "postInterruption":
            bundle.recovery["relevanceMaintained"] = review.relevance >= .6


def refresh_attempt(db, session, attempt):
    if attempt.analysis_status != "queued":
        return
    # PostgreSQL row locking prevents simultaneous polls from applying the same result twice.
    db.refresh(attempt, with_for_update=True)
    if attempt.analysis_status != "queued":
        return
    metadata = json.loads(attempt.pressure_spec_json or "{}")
    job_id = metadata.get("sagemaker_job_id")
    if not job_id:
        result = {"status": "failed", "error": {"message": "This recording was queued before SageMaker was configured. Retry analysis.", "code": "missing_job"}}
    else:
        result = sagemaker.poll(session.learner_id, job_id)
    if result["status"] == "queued":
        db.commit()
        return
    if result["status"] == "complete":
        from app.orchestration.orchestrator import store_analysis_bundle
        try:
            bundle = SignalBundle.model_validate(result["result"])
            if bundle.attempt_id != attempt.id or not bundle.quality.audio_ok:
                raise ValueError("Invalid analysis result")
        except ValueError:
            result = {"status": "failed", "error": {"message": "The analysis result was invalid. Retry this recording.", "code": "invalid_result"}}
        else:
            from app.services.interview_result import ShortResponse
            try:
                if (session.mode != "interview" and metadata.get("api_answer_review")
                        and (not bundle.content or bundle.content.validation_status != "llm_reviewed")):
                    _review_remote_content(session, attempt, metadata, bundle)
                store_analysis_bundle(db, session, attempt, bundle)
                return
            except LLMError as exc:
                result = {"status": "failed", "error": {"message": str(exc), "code": exc.code,
                                                         "retry_after": exc.retry_after}}
            except ShortResponse as exc:
                result = {"status": "failed", "error": {"message": str(exc), "code": "short_answer"}}
    error = result.get("error") or {"message": "Analysis failed. Please retry.", "code": "analysis_failed"}
    attempt.analysis_status = "failed"
    attempt.status = "failed"
    db.add(SessionEvent(session_id=session.id, event_type="analysis_failed", payload_json=json.dumps({**error, "attempt_id": attempt.id})))
    db.commit()
