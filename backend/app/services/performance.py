"""Scores shared by attempt results, practice reports and learner history."""
from __future__ import annotations

import math
from statistics import fmean

from app.ml.types import SignalBundle
from app.services.answer_review import DIMENSIONS, is_sufficient


def _unit(value: float | None) -> bool:
    return value is not None and math.isfinite(value) and 0 <= value <= 1


def _complete_review(bundle: SignalBundle, interview: bool) -> bool:
    content = bundle.content
    if not content or content.validation_status != "llm_reviewed" or bundle.provenance.get("review_error"):
        return False
    if not all(_unit(getattr(content, key)) for key in ("correctness", "coverage", "specificity", "relevance", "structure")):
        return False
    if not interview:
        return True
    # Interview reviews are evidence-linked. A legacy holistic result cannot
    # replace an unavailable criterion or an unsupported transcript quote.
    for key in DIMENSIONS:
        item = content.review.get(key)
        if not isinstance(item, dict) or item.get("score") != getattr(content, key) or not _unit(getattr(content, key)):
            return False
        if not all(isinstance(item.get(k), str) and item[k].strip() for k in ("reason", "proof", "fix")):
            return False
        if item["proof"] not in bundle.transcript.text:
            return False
    return True


def overall(bundle: SignalBundle, mode: str | None = None) -> int | None:
    """Use a fixed denominator. Optional camera and language share never boost an answer."""
    interview = mode == "interview" or bool(bundle.provenance.get("interview_version"))
    audio = bundle.acoustic
    if (not bundle.quality.audio_ok or bundle.provenance.get("source") != "recorded_media"
            or not is_sufficient(bundle.transcript.text)
            or not all(math.isfinite(v) and v > 0 for v in (audio.duration_sec, audio.speech_duration_sec, audio.wpm))
            or audio.filler_detection.get("status") != "complete" or audio.filler_count is None
            or audio.filler_count < 0 or audio.filler_rate is None or not math.isfinite(audio.filler_rate)
            or audio.filler_rate < 0 or not _unit(audio.pause_ratio)):
        return None
    timing = bundle.provenance.get("speech_timing") or {}
    if interview and (timing.get("status") != "complete" or timing.get("source") != "word_timestamps"):
        return None
    scores = (bundle.fused.content, bundle.fused.structure, bundle.fused.fluency)
    if not all(_unit(score) for score in scores) or not _complete_review(bundle, interview):
        return None
    return round(100 * fmean(scores))


def delivery(bundle: SignalBundle) -> float | None:
    """Comparable spoken delivery in the observed language, independent of word share."""
    if bundle.language.primary in ("", "unknown", "auto"):
        return None
    if not _unit(bundle.fused.fluency) or not _unit(bundle.fused.structure):
        return None
    return 100 * fmean((bundle.fused.fluency, bundle.fused.structure))


def session_score(attempts, scores: dict[str, int | None]) -> int | None:
    """A session reflects the last take, only after all submitted rounds are scored."""
    if not attempts or any(scores.get(a.id) is None for a in attempts):
        return None
    return scores.get(attempts[-1].id)


# Use independent sessions to avoid treating retries as recurring problems.
# The practice target matches the existing strength threshold on the dashboard.
PRACTICE_TARGET = .75
RECENT_SESSIONS = 5
MIN_REPEATS = 2
CHANGE_THRESHOLD = 3  # Same percentage point tolerance as the profile trend.
_EXERCISES = {
    "fluency": ("impromptu", "Give a short answer and pause between ideas instead of filling the gaps."),
    "structure": ("impromptu", "Open with your point, support it with an example and finish with a takeaway."),
    "content": ("interview", "Answer the question directly and support your claim with a specific example."),
    "clarity": ("interview", "Explain one idea per sentence and define unfamiliar terms."),
}


def recommendation(history: list[tuple[SignalBundle, SignalBundle | None, SignalBundle | None]]) -> dict | None:
    """Prefer repeated pressure drops, then persistent weaknesses over isolated lows."""
    recent = history[-RECENT_SESSIONS:]
    candidates = []
    for key, (mode, exercise) in _EXERCISES.items():
        def score(bundle):
            if bundle is None:
                return None
            return bundle.content.clarity if key == "clarity" else getattr(bundle.fused, key)

        values = [score(last) for last, _, _ in recent if _unit(score(last))]
        paired = [(score(base), score(pressure)) for _, base, pressure in recent
                  if _unit(score(base)) and _unit(score(pressure))]
        def dropped(base, pressure):
            return pressure < PRACTICE_TARGET and round((base - pressure) * 100) > CHANGE_THRESHOLD

        drops = [a - b for a, b in paired if dropped(a, b)]
        if len(drops) >= MIN_REPEATS and dropped(*paired[-1]):
            reason = (f"{key.title()} fell by an average of {round(fmean(drops) * 100)} points "
                      f"under pressure in {len(drops)} of {len(paired)} recent interviews.")
            candidates.append(((2, len(drops), fmean(drops)), key, "interview", reason + " " + exercise))
        below = [v for v in values if v < PRACTICE_TARGET]
        if len(below) >= MIN_REPEATS and values[-1] < PRACTICE_TARGET:
            reason = f"{key.title()} was below {round(PRACTICE_TARGET * 100)}/100 in {len(below)} of {len(values)} recent sessions."
            candidates.append(((1, len(below), -fmean(values)), key, mode, reason + " " + exercise))
    if not candidates:
        return None
    _, key, mode, reason = max(candidates, key=lambda row: row[0])
    return {"weakness": key, "mode": mode, "reason": reason}
