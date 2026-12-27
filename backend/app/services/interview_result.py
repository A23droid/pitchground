"""Finalize once under the attempt lock, before saving an interview and advancing its round."""
from __future__ import annotations

import hashlib
import json
from sqlalchemy.orm import Session

from app.agents.llm_client import LLMError
from app.ml.speech_events import finalize_speech_metrics
from app.ml.types import ContentSignals, SignalBundle
from app.models import Attempt, AttemptMetrics, Session as Practice, SessionEvent
from app.services.answer_review import AnswerReviewUnavailable, is_sufficient, review_answer

VERSION = "interview-evidence-v1"
SHORT = "Too little speech to score. Record a fuller answer with at least 10 meaningful words."


class ShortResponse(ValueError):
    pass


def _review(db, session, attempt, rubric, transcript, provenance):
    # Reuse only a validated evaluation for the same learner and identical input.
    inputs = [attempt.prompt, rubric.get("reference_answer", ""), rubric.get("key_points", []),
              transcript.text, transcript.language]
    fingerprint = hashlib.sha256(json.dumps([VERSION, *inputs], ensure_ascii=False).encode()).hexdigest()
    event_type = "review_" + fingerprint[:24]
    prior = (db.query(AttemptMetrics.signal_bundle_json)
             .join(Attempt, Attempt.id == AttemptMetrics.attempt_id)
             .join(Practice, Practice.id == Attempt.session_id)
             .join(SessionEvent, SessionEvent.session_id == Practice.id)
             .filter(Practice.learner_id == session.learner_id, SessionEvent.event_type == event_type,
                     Attempt.analysis_status == "complete").all())
    for (raw,) in prior:
        data = json.loads(raw)
        if data.get("provenance", {}).get("review_input") == fingerprint:
            previous = (data.get("content") or {}).get("review")
            if previous:
                if model := data["provenance"].get("answer_model"):
                    provenance["answer_model"] = model
                return previous, fingerprint
    review = review_answer(*inputs, provenance=provenance)
    db.add(SessionEvent(session_id=session.id, event_type=event_type,
                        payload_json=json.dumps({"attempt_id": attempt.id})))
    return review, fingerprint


def finalize_interview(db: Session, session: Practice, attempt: Attempt, bundle: SignalBundle,
                       *, retry: bool = False) -> None:
    if not is_sufficient(bundle.transcript.text):
        raise ShortResponse(SHORT)
    hint = {"English": "en", "Malayalam": "ml", "Hindi": "hi"}.get(session.language, "auto")
    finalize_speech_metrics(bundle, hint)
    bundle.provenance.update(interview_version=VERSION, video_recorded=bool(attempt.video_path))
    rubric = json.loads(attempt.pressure_spec_json or "{}").get("answer_rubric", {})
    # The worker's legacy holistic scores have no verifiable per-criterion evidence.
    bundle.fused.structure = bundle.fused.content = None
    bundle.provenance.pop("answer_model", None)
    try:
        review, fingerprint = _review(db, session, attempt, rubric, bundle.transcript, bundle.provenance)
    except (AnswerReviewUnavailable, LLMError) as exc:
        if retry:
            raise
        bundle.content = ContentSignals(validation_status="unavailable")
        bundle.provenance["review_error"] = exc.code
        return
    bundle.provenance.pop("review_error", None)
    bundle.provenance["review_input"] = fingerprint
    values = {name: review[name]["score"] for name in (
        "correctness", "relevance", "specificity", "coverage", "structure", "clarity")}
    bundle.content = ContentSignals(**values, review=review, validation_status="llm_reviewed",
                                    reference_answer=rubric["reference_answer"])
    bundle.fused.structure = values["structure"]
    bundle.fused.content = sum(values[k] for k in ("correctness", "relevance", "specificity", "coverage")) / 4
