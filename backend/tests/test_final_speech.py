"""Final API measurements derived from recognizer alignments, independent of answer review."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.ml.language import language_evidence
from app.ml.scoring_policy import fluency_score, load_policy
from app.ml.speech_events import align_worker_result, finalize_speech_metrics
from app.ml.types import (
    AcousticSignals, ContentSignals, FillerEvent, FusedDimensions, LanguageSignals,
    QualityFlags, SignalBundle, Transcript, TranscriptWord,
)


def _transcript(words, language="en"):
    return Transcript(text=" ".join(w for w, _, _ in words), language=language,
                      words=[TranscriptWord(word=w, start_sec=start, end_sec=end) for w, start, end in words])


def _bundle(transcript):
    return SignalBundle(
        attempt_id="timing-test", transcript=transcript,
        acoustic=AcousticSignals(duration_sec=12, speech_duration_sec=4, wpm=20, pause_ratio=.35,
                                 pause_count=3, filler_detection={"status": "unavailable"}),
        content=ContentSignals(correctness=.8), language=LanguageSignals(),
        fused=FusedDimensions(fluency=.6, content=.8, structure=.4),
        quality=QualityFlags(audio_ok=True), provenance={"scoring_policy": load_policy()},
    )


def test_joined_whisper_sentences_keep_their_observed_boundaries():
    from app.ml.speech_quality import lexical_words
    raw = "Um, table.A foreign key.For example, NASA."
    values = ["Um,", "table", ".A", "foreign", "key", ".For", "example,", "NASA."]
    transcript = _transcript([(w, i, i + .8) for i, w in enumerate(values)])
    transcript.text = raw
    bundle = _bundle(transcript)
    bundle.quality.warnings = ["no_video", "word_timing_incomplete"]
    bundle.acoustic.filler_detection = {"status": "complete"}
    bundle.acoustic.filler_count = 1
    finalize_speech_metrics(bundle, "en")
    assert bundle.transcript.text == raw
    assert bundle.provenance["speech_timing"]["status"] == "complete"
    assert bundle.acoustic.word_count == 8
    assert bundle.quality.warnings == ["no_video"]
    assert bundle.acoustic.filler_rate == 12.5
    assert len(lexical_words("U.S.A. example.com 1.23")) == 3
    assert len(lexical_words("है।फिर")) == 2
    transcript.text += " missing"
    assert finalize_speech_metrics(_bundle(transcript)).provenance["speech_timing"]["status"] == "partial"


def test_first_onset_to_last_offset_excludes_preroll_tail_and_filled_gaps():
    transcript = _transcript([("hello", 2, 2.4), ("there", 3, 3.5), ("friend", 4.6, 5), ("again", 6, 7)])
    bundle = _bundle(transcript)
    ac = bundle.acoustic
    ac.filler_events = [FillerEvent(start_sec=3.8, end_sec=4.4, confidence=.8, source="audio")]
    ac.filler_count, ac.filler_rate, ac.filler_detection = 1, 25, {"status": "complete"}
    original = bundle.model_copy(deep=True)
    assert finalize_speech_metrics(bundle, "English") is bundle
    assert ac.wpm == 48 and ac.word_count == 4 and ac.response_latency_sec == 2
    assert ac.pause_count == 2 and ac.silence_burst_count == 1
    assert [e.duration_sec for e in ac.pause_events] == [.6, 1]
    assert ac.pause_ratio == .32 and ac.duration_sec == 12 and ac.speech_duration_sec == 4
    assert ac.filler_events == original.acoustic.filler_events
    assert bundle.fused.fluency == fluency_score(48, .32, 25, load_policy())
    assert bundle.fused.content == original.fused.content and bundle.content == original.content
    assert bundle.provenance["speech_timing"]["source"] == "word_timestamps"
    assert bundle.provenance["speech_timing"]["span_sec"] == 5
    first = bundle.model_dump()
    assert finalize_speech_metrics(bundle, "en").model_dump() == first


@pytest.mark.parametrize(("transcript", "status"), [
    (Transcript(text="untimed words"), "missing"),
    (_transcript([("hello", 1, 2)]), "insufficient"),
    (_transcript([("bad", 2, 2), ("time", 2, 3)]), "partial"),
    (_transcript([("bad", 3, 4), ("order", 1, 2)]), "partial"),
    (_transcript([("bad", 1, 2), ("duration", 15, 16)]), "partial"),
])
def test_partial_timing_preserves_recording_measurements_and_exposes_warning(transcript, status):
    bundle = _bundle(transcript)
    before = bundle.acoustic.model_copy(deep=True)
    finalize_speech_metrics(bundle, "auto")
    assert bundle.acoustic == before
    assert bundle.provenance["speech_timing"]["status"] == status
    assert bundle.provenance["speech_timing"]["source"] == "recording"
    assert "word_timing_incomplete" in bundle.quality.warnings


def test_standalone_speech_and_persisted_attempt_agree_even_when_waveform_unavailable():
    transcript = _transcript([("Hello", 1, 1.5), ("नमस्ते", 2.5, 3), ("നന്ദി", 3, 4)], "hi")
    bundle = _bundle(transcript)
    standalone = align_worker_result({**transcript.model_dump(), "transcription": {"requested_language": "hi"},
                                      "metrics": bundle.acoustic.model_dump()}, "speech")["metrics"]
    finalize_speech_metrics(bundle, "Hindi")
    for field in ("wpm", "pause_count", "pause_ratio", "response_latency_sec", "pause_events"):
        assert standalone[field] == bundle.acoustic.model_dump()[field]
    assert standalone["primary_language"] == bundle.language.primary == "mixed"
    assert standalone["primary_ratio"] == bundle.language.primary_ratio == .333
    assert standalone["code_switch_rate"] == bundle.language.code_switch_rate == 40
    assert standalone["language_evidence"]["word_counts"] == {"en": 1, "hi": 1, "ml": 1}
    assert standalone["language_evidence"]["switch_count"] == 2
    assert bundle.fused.fluency == fluency_score(60, .333, None, load_policy())


def test_actual_script_audio_and_unknowns_are_independent_of_requested_language():
    language, evidence = language_evidence(Transcript(text="નમસ્તે મિત્રો", language="en"), "English")
    assert language.primary == "gu" and language.primary_ratio == 0
    assert evidence["word_counts"] == {"gu": 2} and language.code_switch_rate is None
    language, evidence = language_evidence(Transcript(text="namaste dosto", language="hi"), "en")
    assert language.primary == "hi" and language.primary_ratio == 0
    language, evidence = language_evidence(Transcript(text="नमस्ते ummm दोस्तों", language="hi"), "Hindi")
    assert language.primary == "hi" and evidence["switch_count"] == 0
    language, evidence = language_evidence(Transcript(text="ummm 2026 ..."), "en")
    assert language.primary == "unknown" and language.primary_ratio is None and evidence["switch_count"] is None
    language, _ = language_evidence(Transcript(text="bonjour", language="unknown"), "English")
    assert language.primary == "unknown" and language.primary_ratio is None


def test_whisper_keeps_bracketed_hesitations_and_repeats_without_seeding_fillers(tmp_path):
    from app.ml.local_transcriber import LocalWhisperTranscriber

    audio = tmp_path / "isolated.wav"
    audio.write_bytes(b"fixture-only" * 100)
    segments = []
    for index, word in enumerate(["[music]", "[um]", "[uh]", "I", "I", "agree"]):
        item = SimpleNamespace(word=word, start=index, end=index + .5, probability=.95)
        segments.append(SimpleNamespace(text=word, start=index, end=index + .5, words=[item]))
    model = Mock()
    model.transcribe.return_value = iter(segments), SimpleNamespace(language="en", duration=6)
    with patch("app.ml.local_transcriber.get_whisper_model", return_value=model):
        transcript = LocalWhisperTranscriber("small").transcribe(str(audio))
    assert transcript.text == "[um] [uh] I I agree"
    assert [w.word for w in transcript.words] == transcript.text.split()
    assert model.transcribe.call_args.kwargs["initial_prompt"] is None
    assert model.transcribe.call_args.kwargs["suppress_tokens"] == []
