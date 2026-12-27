from __future__ import annotations

import json

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from pathlib import Path
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import get_current_learner
from app.models import Attempt, EvidenceRow, Learner, SessionEvent, Session as SessionModel
from app.orchestration.orchestrator import analyze_attempt_job, create_attempt
from app.schemas.api import AttemptCreate
from app.storage.media import save_upload, resolve_local_path, REMOTE_PREFIXES
from app.storage.upload_limits import validate_upload
from app.ml import sagemaker
from app.ml.speech_quality import SPEECH_PIPELINE_VERSION
from app.services.performance import overall
from app.services.verified_metrics import verified_bundle

router = APIRouter(prefix="/v1/sessions/{session_id}/attempts", tags=["attempts"])


def _session(db: Session, session_id: str, learner: Learner) -> SessionModel:
    session = db.get(SessionModel, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.learner_id != learner.id:
        raise HTTPException(status_code=403, detail="Forbidden")
    return session


@router.post("", status_code=201)
def post_attempt(
    session_id: str,
    body: AttemptCreate,
    db: Session = Depends(get_db),
    learner: Learner = Depends(get_current_learner),
):
    session = _session(db, session_id, learner)
    try:
        attempt = create_attempt(db, session, body.role, body.language, body.prompt, body.interruption_sec)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "id": attempt.id,
        "session_id": attempt.session_id,
        "role": attempt.role,
        "prompt": attempt.prompt,
        "pressure_spec": {k: v for k,v in json.loads(attempt.pressure_spec_json or "{}").items() if k != "answer_rubric"},
    }


@router.post("/{attempt_id}/media")
async def upload_media(
    session_id: str,
    attempt_id: str,
    audio: UploadFile = File(...),
    video: UploadFile | None = File(default=None),
    db: Session = Depends(get_db),
    learner: Learner = Depends(get_current_learner),
):
    session = _session(db, session_id, learner)
    attempt = db.get(Attempt, attempt_id)
    if not attempt or attempt.session_id != session.id:
        raise HTTPException(status_code=404, detail="Attempt not found")

    if attempt.analysis_status not in ("pending", "failed"):
        raise HTTPException(status_code=409, detail="This recording is already queued or analyzed.")
    bytes_audio = await validate_upload(audio, "audio")
    bytes_video = await validate_upload(video, "video") if video else 0
    try:
        audio_path = await save_upload(session_id, attempt_id, "audio", audio.filename or "audio.webm", audio.file)
        video_path = None
        if video is not None and bytes_video:
            video_path = await save_upload(session_id, attempt_id, "video", video.filename or "video.webm", video.file)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if attempt.transcript:
        db.delete(attempt.transcript)
        attempt.transcript=None
    attempt.audio_path = audio_path
    attempt.video_path = video_path
    db.commit()
    return {
        "audio_path": audio_path,
        "video_path": video_path,
        "bytes_audio": bytes_audio,
        "bytes_video": bytes_video,
    }


@router.post("/{attempt_id}/complete", status_code=202)
def complete_attempt(
    session_id: str,
    attempt_id: str,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    learner: Learner = Depends(get_current_learner),
):
    session = _session(db, session_id, learner)
    attempt = db.get(Attempt, attempt_id)
    if not attempt or attempt.session_id != session.id:
        raise HTTPException(status_code=404, detail="Attempt not found")
    if not attempt.audio_path:
        raise HTTPException(status_code=415, detail="Media missing audio")
    if attempt.analysis_status in ("queued", "complete"):
        return {"attempt_id": attempt_id, "analysis_status": attempt.analysis_status}
    if sagemaker.enabled():
        from app.orchestration.sagemaker_jobs import submit_attempt
        submit_attempt(db, session, attempt)
        return {"attempt_id": attempt_id, "analysis_status": attempt.analysis_status}
    attempt.analysis_status = "queued"
    db.commit()
    background.add_task(analyze_attempt_job, session_id, attempt_id)
    return {"attempt_id": attempt_id, "analysis_status": "queued"}


@router.post("/{attempt_id}/review")
def retry_review(session_id: str, attempt_id: str, db: Session = Depends(get_db),
                 learner: Learner = Depends(get_current_learner)):
    from app.orchestration.orchestrator import retry_interview_review
    session = db.query(SessionModel).filter_by(id=session_id, learner_id=learner.id).with_for_update().one_or_none()
    if not session:
        raise HTTPException(404, "Session not found")
    attempt = db.query(Attempt).filter_by(id=attempt_id, session_id=session_id).with_for_update().one_or_none()
    if not attempt:
        raise HTTPException(404, "Attempt not found")
    try:
        bundle = retry_interview_review(db, session, attempt)
        return {**bundle.model_dump(), "overall_score": overall(bundle, session.mode)}
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, "This saved response cannot be reviewed again.") from exc


@router.get("/{attempt_id}")
def get_attempt(
    session_id: str,
    attempt_id: str,
    db: Session = Depends(get_db),
    learner: Learner = Depends(get_current_learner),
):
    session = _session(db, session_id, learner)
    attempt = db.get(Attempt, attempt_id)
    if not attempt or attempt.session_id != session.id:
        raise HTTPException(status_code=404, detail="Attempt not found")
    if sagemaker.enabled():
        from app.orchestration.sagemaker_jobs import refresh_attempt
        refresh_attempt(db, session, attempt)
    evidence_rows = db.query(EvidenceRow).filter(EvidenceRow.attempt_id == attempt.id).all()
    evidence_list = []
    for e in evidence_rows:
        try:
            if e.payload_json and e.payload_json != "{}":
                evidence_list.append(json.loads(e.payload_json))
            else:
                evidence_list.append({
                    "id": e.id,
                    "metric": e.metric,
                    "delta": float(e.delta or 0),
                    "threshold": float(e.threshold or 0),
                    "modality": e.modality,
                    "excerpt": e.excerpt,
                })
        except Exception:
            pass

    error = None
    if attempt.analysis_status == "failed":
        events = db.query(SessionEvent).filter(SessionEvent.session_id == session.id, SessionEvent.event_type == "analysis_failed").order_by(SessionEvent.created_at.desc()).all()
        error = next((payload for event in events if (payload := json.loads(event.payload_json)).get("attempt_id") == attempt.id), None)
    metrics = json.loads(attempt.metrics.signal_bundle_json) if attempt.metrics else None
    if metrics is not None:
        verified = verified_bundle(attempt.metrics) if attempt.analysis_status == "complete" else None
        metrics["overall_score"] = overall(verified, session.mode) if verified and verified.attempt_id == attempt.id else None
    return {
        "analysis_error": error,
        "video_recorded": bool(attempt.video_path),
        "transcript_validated": bool(attempt.transcript and attempt.transcript.text.strip() and
            json.loads(attempt.pressure_spec_json or "{}").get("transcription", {}).get("pipeline_version")
            == SPEECH_PIPELINE_VERSION),
        "id": attempt.id,
        "role": attempt.role,
        "prompt": attempt.prompt,
        "pressure_spec": {k: v for k,v in json.loads(attempt.pressure_spec_json or "{}").items() if k != "answer_rubric"},
        "transcript": {
            "text": attempt.transcript.text,
            "language": attempt.transcript.language,
        }
        if attempt.transcript
        else None,
        "metrics": metrics,
        "evidence": evidence_list,
        "analysis_status": attempt.analysis_status,
    }


@router.get("/{attempt_id}/camera")
def camera_recording(session_id: str, attempt_id: str, db: Session = Depends(get_db),
                     learner: Learner = Depends(get_current_learner)):
    """Let the same learner recover the video for on-device landmark measurement."""
    session = _session(db, session_id, learner)
    attempt = db.get(Attempt, attempt_id)
    if not attempt or attempt.session_id != session.id or not attempt.video_path or session.mode != "interview":
        raise HTTPException(status_code=404, detail="No camera recording available.")
    ref = attempt.video_path
    db.close()
    path = Path(resolve_local_path(ref))
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Recording unavailable.")
    cleanup = BackgroundTask(path.unlink, missing_ok=True) if ref.startswith(REMOTE_PREFIXES) else None
    return FileResponse(path, media_type="video/mp4" if path.suffix == ".mp4" else "video/webm",
                        headers={"Cache-Control": "private, no-store", "Content-Disposition": "attachment"},
                        background=cleanup)


@router.get("/{attempt_id}/recovery")
def recovery_result(session_id: str, attempt_id: str, db: Session = Depends(get_db), learner: Learner = Depends(get_current_learner)):
    session = _session(db, session_id, learner)
    attempt = db.get(Attempt, attempt_id)
    if not attempt or attempt.session_id != session.id or not attempt.metrics:
        raise HTTPException(status_code=404, detail="Recovery analysis not available")
    data = json.loads(attempt.metrics.signal_bundle_json).get("recovery")
    if not data:
        raise HTTPException(status_code=409, detail="Record speech before and after an interruption first.")
    return data
