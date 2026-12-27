"""Align observed hesitations and pauses without loading a speech model on the API."""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right

from app.ml.language import LanguageExtractor, language_evidence
from app.ml.scoring_policy import fluency_score, load_policy
from app.ml.speech_quality import lexical_words
from app.ml.types import FillerEvent, PauseEvent, SignalBundle, Transcript

MIN_PAUSE_SEC = 0.5  # Same minimum inter-speech silence as the recording VAD.
LONG_PAUSE_SEC = 0.7  # Match the existing acoustic silence-burst definition.
ALIGNMENT_VERSION = "timed-hesitations-v3"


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


def _word_timing(transcript: Transcript, fillers: list[FillerEvent], recording_duration: float | None):
    """Use first onset through final offset, including internal gaps but no preroll or tail."""
    recognized = len(lexical_words(transcript.text))
    words = [w for w in _words(transcript) if lexical_words(w.word)]
    timed = [w for w in words if 0 <= w.start_sec < w.end_sec and math.isfinite(w.end_sec)
             and (not recording_duration or w.end_sec <= recording_duration + .5)]
    count = sum(len(lexical_words(w.word)) for w in timed)
    if not words:
        status = "missing"
    elif count != recognized or len(words) != len(timed) or any(
            a.start_sec > b.start_sec for a, b in zip(timed, timed[1:])):
        status = "partial"
    elif len(timed) < 2:
        status = "insufficient"
    else:
        status = "complete"
    evidence = {"source": "recording", "status": status, "timed_word_count": count,
                "recognized_word_count": recognized, "span_sec": None,
                "pause_min_sec": MIN_PAUSE_SEC, "long_pause_min_sec": LONG_PAUSE_SEC}
    if status != "complete":
        # Preserve the independently measured recording/VAD fields if alignment failed.
        return {}, evidence
    first, last = timed[0].start_sec, max(w.end_sec for w in timed)
    span = last - first
    occupied = [(w.start_sec, w.end_sec) for w in timed]
    # A waveform-only "um" can land wholly inside an ASR gap. It occupies time,
    # but must never be fabricated as another recognized word.
    occupied.extend((max(first, e.start_sec), min(last, e.end_sec)) for e in fillers
                    if e.source.startswith("audio") and e.start_sec is not None and e.end_sec is not None)
    gaps = pause_events(occupied, "word_gap")
    evidence.update(source="word_timestamps", span_sec=round(span, 6))
    return {
        "word_count": count, "wpm": round(count * 60 / span, 1),
        "pause_count": len(gaps), "pause_events": gaps,
        "silence_burst_count": sum(e.duration_sec >= LONG_PAUSE_SEC for e in gaps),
        "pause_ratio": round(min(1.0, sum(e.duration_sec for e in gaps) / span), 3),
        "response_latency_sec": first,
    }, evidence


def finalize_speech_metrics(bundle: SignalBundle, target_hint: str | None = None) -> SignalBundle:
    """Finalize local and remote attempts identically before storage, without changing content."""
    acoustic = bundle.acoustic
    timing, evidence = _word_timing(bundle.transcript, acoustic.filler_events, acoustic.duration_sec)
    for name, value in timing.items():
        setattr(acoustic, name, value)
    bundle.provenance["speech_timing"] = evidence
    if timing:
        bundle.quality.warnings = [w for w in bundle.quality.warnings if w != "word_timing_incomplete"]
        if acoustic.filler_detection.get("status") == "complete" and acoustic.filler_count is not None:
            acoustic.filler_rate = round(acoustic.filler_count * 100 / acoustic.word_count, 2)
    elif "word_timing_incomplete" not in bundle.quality.warnings:
        bundle.quality.warnings.append("word_timing_incomplete")
    bundle.language, bundle.provenance["language_evidence"] = language_evidence(
        bundle.transcript, target_hint, evidence["span_sec"])
    bundle.fused.language_stability = bundle.language.primary_ratio
    if bundle.quality.audio_ok and timing:
        policy = bundle.provenance.get("scoring_policy") or load_policy()
        rate = acoustic.filler_rate if acoustic.filler_detection.get("status") == "complete" else None
        bundle.fused.fluency = fluency_score(acoustic.wpm, acoustic.pause_ratio, rate, policy)
    return bundle


def _align_fillers(result, acoustic, transcript, attempt):
    metadata = acoustic.get("filler_detection") or {}
    if metadata.get("alignment_version") == ALIGNMENT_VERSION:
        return
    audio = [FillerEvent.model_validate({**event, "source": "audio", "text": None})
             for event in acoustic.get("filler_events", []) if event["source"] in ("audio", "audio+transcript")]

    if metadata.get("status") not in ("complete", "unavailable") or "filler_events" not in acoustic:
        return
    if metadata.get("audio_count", len(audio)) != len(audio):
        return  # Partial event history cannot replace measured totals.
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


def align_worker_result(result: dict, operation: str) -> dict:
    """Use the same timing and language evidence for standalone ASR and old worker responses."""
    attempt = operation == "attempt"
    acoustic = result.get("acoustic" if attempt else "metrics")
    if not acoustic:
        return result
    if attempt:
        transcript = Transcript.model_validate(result["transcript"])
    else:
        transcript = Transcript.model_validate({**result, "provenance": result.get("transcription") or {}})
    _align_fillers(result, acoustic, transcript, attempt)
    if not attempt and "words" not in result and "segments" not in result and "duration_sec" not in acoustic:
        return result  # Legacy summary without word or recording evidence.
    events = [FillerEvent.model_validate(e) for e in acoustic.get("filler_events", [])]
    timing, evidence = _word_timing(transcript, events, acoustic.get("duration_sec"))
    if attempt:
        # The application knows the practice mode and target at storage time.
        # Keep the original VAD totals for modes outside the interview flow.
        if timing and "pause_events" not in acoustic:
            acoustic["pause_events"] = [e.model_dump() for e in timing["pause_events"]]
        return result
    if timing:
        timing["pause_events"] = [e.model_dump() for e in timing["pause_events"]]
        acoustic.update(timing)
    language, source = language_evidence(
        transcript, transcript.provenance.get("requested_language"), evidence["span_sec"])
    acoustic.update(speech_timing=evidence, language_evidence=source, primary_language=language.primary,
                    primary_ratio=language.primary_ratio, code_switch_rate=language.code_switch_rate)
    return result
