from __future__ import annotations

from collections import Counter
import math
import re
import unicodedata

from app.ml.speech_quality import lexical_words
from app.ml.types import LanguageSignals, Transcript

_LANGUAGE_NAMES = {"english": "en", "hindi": "hi", "malayalam": "ml", "gujarati": "gu",
                   "tamil": "ta", "telugu": "te", "kannada": "kn", "bengali": "bn", "marathi": "mr"}
_SCRIPTS = {"DEVANAGARI": "hi", "MALAYALAM": "ml", "GUJARATI": "gu", "TAMIL": "ta",
            "TELUGU": "te", "KANNADA": "kn", "BENGALI": "bn", "GURMUKHI": "pa"}
_VOCALIZATION = re.compile(r"(?:u+m+|[uae]+h+m*|e+r+m*|h+m+|m{2,}|उम(?:्म)*्?|[अह]म(?:्म)+्?|[उआअ]ह+|ഹും|ഉം)", re.I)


def _code(value: str | None) -> str | None:
    code = (value or "").strip().lower().split("-")[0]
    return _LANGUAGE_NAMES.get(code, code if re.fullmatch("[a-z]{2}", code) else None)


def _word_script(word: str) -> str | None:
    scripts = {unicodedata.name(c, "").partition(" ")[0] for c in word if c.isalpha()}
    if len(scripts) != 1:
        return None
    return scripts.pop()


def _word_label(script: str | None, detected: str | None, mixed_script: bool) -> str | None:
    if script == "DEVANAGARI" and detected in ("mr", "ne", "sa"):
        return detected
    if script == "LATIN":
        # A Latin transcript may be romanized speech. Use the audio detector for
        # single-script speech, never the learner's requested practice language.
        if mixed_script and (not detected or detected in _SCRIPTS.values() or detected == "mr"):
            return "en"
        return detected
    return _SCRIPTS.get(script)


def language_evidence(transcript: Transcript, target_hint: str | None, span_sec: float | None = None):
    """Classify observed script runs, keeping uncertain words out of switch counts."""
    timed = transcript.words or [w for s in transcript.segments for w in s.words]
    words = lexical_words(transcript.text) or lexical_words(" ".join(w.word for w in timed))
    detected = _code(transcript.provenance.get("detected_language") or
                     (transcript.language if "language" in transcript.model_fields_set else None))
    # A neutral vocalization between two Hindi words isn't an English switch.
    scripts = [_word_script(w) for w in words if not _VOCALIZATION.fullmatch(w.strip(".,!?;:…-—[]()।"))]
    mixed_script = any(script in _SCRIPTS for script in scripts)
    labels = [_word_label(script, detected, mixed_script) for script in scripts]
    counts = Counter(label for label in labels if label)
    target = _code(target_hint)
    observed = sum(counts.values())
    primary = "mixed" if len(counts) > 1 else next(iter(counts), "unknown")
    ratio = None
    if observed:
        ratio = (counts[target] if target else max(counts.values())) / observed
    pairs = [(a, b) for a, b in zip(labels, labels[1:]) if a and b]
    switches = sum(a != b for a, b in pairs) if pairs else None
    if span_sec is None:
        spans = [(item.start_sec, item.end_sec) for item in timed or transcript.segments
                 if 0 <= item.start_sec < item.end_sec and math.isfinite(item.end_sec)]
        if spans and (not timed or len(spans) == len(timed) == len(words)):
            span_sec = max(end for _, end in spans) - min(start for start, _ in spans)
    signals = LanguageSignals(primary=primary, primary_ratio=round(ratio, 3) if ratio is not None else None,
                              code_switch_rate=round(switches * 60 / span_sec, 3)
                              if switches is not None and span_sec and span_sec > 0 else None)
    evidence = {"method": "word_script_and_audio_language", "target": target,
                "word_counts": dict(counts), "unclassified_words": len(words) - observed,
                "switch_count": switches, "span_sec": span_sec}
    return signals, evidence


class LanguageExtractor:
    """Count observed vocal fillers separately from silent pauses and repeated words.

    Script-based language proportions are estimates; romanized code-switches require
    a multilingual language identifier and are not reliably detected by this rule.
    """
    # A combining vowel sign is part of the same word in Hindi and Malayalam.
    # Repeated consonants are meaningful in e.g. "ummm", "uhmm", "ahhh", "hmmm".
    _WORD = r"[\w\u0900-\u0903\u093a-\u094f\u0962-\u0963\u0d00-\u0d03\u0d3b-\u0d4d]"
    _FILLERS = re.compile(
        rf"(?<!{_WORD})(?:{_VOCALIZATION.pattern}|"
        r"you\s+know|i\s+mean|sort\s+of|kind\s+of|basically|actually|matlab|yaar|"
        r"मतलब|അങ്ങനെ)"
        rf"(?!{_WORD})", re.IGNORECASE)

    def extract(self, transcript: Transcript, practice_language: str = "en") -> tuple[LanguageSignals, float]:
        text = transcript.text.strip()
        words = lexical_words(text)
        filler_rate = round(len(self._FILLERS.findall(text)) / len(words) * 100, 2) if words else 0.0
        signals, _ = language_evidence(transcript, practice_language)
        return signals, filler_rate
