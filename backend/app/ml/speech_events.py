"""Align observed hesitations and pauses without loading a speech model on the API."""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right

from app.ml.language import LanguageExtractor
from app.ml.scoring_policy import fluency_score
from app.ml.speech_quality import lexical_words
from app.ml.types import FillerEvent, PauseEvent, Transcript

MIN_PAUSE_SEC = 0.5  # Same minimum inter-speech silence as the recording VAD.
ALIGNMENT_VERSION = "timed-hesitations-v2"


def _words(transcript: Transcript):
    return transcript.words or [word for segment in transcript.segments for word in segment.words]


def lexical_events(transcript: Transcript) -> list[FillerEvent]:
    words = _words(transcript)
    if not words:
        return [FillerEvent(source="transcript", text=m.group())
                for m in LanguageExtractor._FILLERS.finditer(transcript.text)]

    starts, ends = [], []
    for word in words:
        starts.append(ends[-1] + 1 if ends else 0)
        ends.append(starts[-1] + len(word.word))
    events = []
    for match in LanguageExtractor._FILLERS.finditer(" ".join(w.word for w in words)):
        aligned = words[bisect_right(ends, match.start()):bisect_left(starts, match.end())]
        # "I ... mean" across a break is not one continuous discourse marker.
        if any(b.start_sec - a.end_sec >= MIN_PAUSE_SEC for a, b in zip(aligned, aligned[1:])):
            continue
        events.append(FillerEvent(start_sec=aligned[0].start_sec, end_sec=aligned[-1].end_sec,
                                  source="transcript", text=match.group()))
    return events


def merge_evidence(audio_events: list[FillerEvent], text_events: list[FillerEvent]) -> list[FillerEvent]:
    """Pair each waveform event at most once, retaining separately spoken repeats."""
    events = [event.model_copy() for event in audio_events]
    for lexical in text_events:
        best, overlap = None, 0
        if lexical.start_sec is not None and lexical.end_sec is not None:
            for event in events:
                if event.source != "audio" or event.start_sec is None or event.end_sec is None:
                    continue
                shared = min(event.end_sec, lexical.end_sec) - max(event.start_sec, lexical.start_sec)
                if shared > overlap:
                    best, overlap = event, shared
        if best:
            best.source = "audio+transcript"
            best.text = lexical.text
        else:
            events.append(lexical)
    return sorted(events, key=lambda e: e.start_sec if e.start_sec is not None else math.inf)


def filler_summary(transcript: Transcript, events: list[FillerEvent], metadata: dict) -> dict:
    complete = metadata["status"] == "complete"
    words = lexical_words(transcript.text)
    return {
        "lexical_filler_count": metadata["lexical_count"],
        "filler_detection": {**metadata, "alignment_version": ALIGNMENT_VERSION},
        "filler_count": len(events) if complete else None,
        "filler_rate": round(len(events) * 100 / len(words), 2) if complete and words else None,
    }


def pause_events(spans, source: str) -> list[PauseEvent]:
    """Only gaps *between* occupied spans count. Exclude leading and trailing quiet."""
    events = []
    previous_end = None
    for start, end in sorted(spans):
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
            continue
        if previous_end is not None:
            duration = round(start - previous_end, 3)
            if duration >= MIN_PAUSE_SEC:
                events.append(PauseEvent(start_sec=round(previous_end, 3), end_sec=round(start, 3),
                                         duration_sec=duration, source=source))
        previous_end = max(end, previous_end or end)
    return events


def align_worker_result(result: dict, operation: str) -> dict:
    """Upgrade original SageMaker responses using their own timestamps and audio events."""
    attempt = operation == "attempt"
    acoustic = result.get("acoustic" if attempt else "metrics")
    if not acoustic:
        return result
    metadata = acoustic.get("filler_detection") or {}
    if metadata.get("alignment_version") == ALIGNMENT_VERSION:
        return result
    transcript = Transcript.model_validate(result["transcript"] if attempt else result)
    audio = [FillerEvent.model_validate({**event, "source": "audio", "text": None})
             for event in acoustic.get("filler_events", []) if event["source"] in ("audio", "audio+transcript")]

    # Older workers report VAD totals without spans. Mark gaps as alignment evidence,
    # never as confirmed silence, and exclude detected vocalizations from each gap.
    words = [w for w in _words(transcript) if lexical_words(w.word) and w.end_sec > w.start_sec]
    if "pause_events" not in acoustic and len(words) >= 2:
        spans = [(w.start_sec, w.end_sec) for w in words]
        spans.extend((e.start_sec, e.end_sec) for e in audio if e.start_sec is not None and e.end_sec is not None
                     and words[0].start_sec <= e.start_sec < e.end_sec <= words[-1].end_sec)
        acoustic["pause_events"] = [e.model_dump() for e in pause_events(spans, "word_gap")]

    if metadata.get("status") not in ("complete", "unavailable") or "filler_events" not in acoustic:
        return result
    if metadata.get("audio_count", len(audio)) != len(audio):
        return result  # Partial event history cannot replace measured totals.
    lexical = lexical_events(transcript)
    events = merge_evidence(audio, lexical)
    previous_rate = acoustic.get("filler_rate")
    acoustic.update(filler_summary(transcript, events, {**metadata, "lexical_count": len(lexical)}))
    acoustic["filler_events"] = [e.model_dump() for e in events]
    if attempt:
        provenance = result.setdefault("provenance", {})
        provenance["filler_detection"] = acoustic["filler_detection"]
        policy = provenance.get("scoring_policy")
        if policy and previous_rate != acoustic["filler_rate"] and result.get("fused", {}).get("fluency") is not None:
            result["fused"]["fluency"] = fluency_score(
                acoustic["wpm"], acoustic["pause_ratio"], acoustic["filler_rate"], policy)
    return result
