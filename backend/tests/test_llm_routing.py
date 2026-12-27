"""Role isolation and provider failure semantics, using explicit HTTP test doubles."""
import json
import traceback
from unittest.mock import patch
import httpx
import pytest
from app.agents import llm_client as llm

@pytest.fixture(autouse=True)
def no_cooldown(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    llm._cooldowns.clear()
    yield
    llm._cooldowns.clear()


@pytest.fixture
def providers(monkeypatch):
    primary = llm.LLMSettings("primary-test-only", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b", 5, 2048)
    monkeypatch.setattr(llm, "settings_for", lambda role: primary)
    monkeypatch.setenv("GEMINI_API_KEY", "secondary-test-only")
    with patch.object(llm.httpx, "post") as post:
        yield post


def groq(data):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(data)}}]})


def gemini(data, reason="STOP"):
    return httpx.Response(200, json={"candidates": [{"finishReason": reason, "content": {
        "parts": [{"thought": True, "text": "private analysis"}, {"text": json.dumps(data)}]}}]})


@pytest.mark.parametrize("role", ["questions", "answers", "coaching", "debate"])
def test_primary_success_never_contacts_gemini(providers, role):
    providers.return_value = groq({"result": "primary"})
    assert llm.chat_json("system", "user", role=role) == {"result": "primary"}
    assert providers.call_count == 1


@pytest.mark.parametrize("failure", [
    httpx.ConnectError("network"), httpx.ReadTimeout("timeout"), httpx.Response(401),
    httpx.Response(403), httpx.Response(400), httpx.Response(429), httpx.Response(503),
    httpx.Response(200, text="invalid"), httpx.Response(200, json={"choices": []}),
    httpx.Response(200, json={"choices": [{"message": {"content": "{"}}]}),
    httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": "{}"}}]}),
    groq({}), groq([]),
])
def test_gemini_fallback_preserves_context_and_separates_secrets(providers, failure):
    providers.side_effect = [failure, gemini({"answer": "valid"})]
    provenance = {}
    assert llm.chat_json("review", "submitted text", role="answers", provenance=provenance) == {"answer": "valid"}
    primary, fallback = providers.call_args_list
    assert primary.kwargs["headers"] == {"Authorization": "Bearer primary-test-only"}
    assert fallback.kwargs["headers"] == {"x-goog-api-key": "secondary-test-only"}
    assert fallback.args[0] == f"{llm.GEMINI_BASE}/models/{llm.GEMINI_MODEL}:generateContent"
    assert provenance == {"answer_model": llm.GEMINI_MODEL}
    payload = fallback.kwargs["json"]
    assert payload["contents"][0]["parts"][0]["text"] == "submitted text"
    assert payload["systemInstruction"]["parts"][0]["text"] == "review"
    assert payload["generationConfig"] == {"responseMimeType": "application/json", "maxOutputTokens": 2048}
    for request in (primary, fallback):
        assert request.kwargs["follow_redirects"] is False
        assert "test-only" not in request.args[0] + json.dumps(request.kwargs["json"])


def test_role_cooldown_uses_gemini_then_returns_to_groq(providers):
    providers.side_effect = [httpx.Response(429, headers={"Retry-After": "12"}),
                             gemini({"a": 1}), gemini({"a": 2}), groq({"a": 3})]
    with patch.object(llm.time, "monotonic", return_value=100) as clock:
        assert llm.chat_json("s", "u") == {"a": 1}
        clock.return_value = 105
        assert llm.chat_json("s", "u") == {"a": 2}
        clock.return_value = 114
        assert llm.chat_json("s", "u") == {"a": 3}
    assert ["x-goog-api-key" in c.kwargs["headers"] for c in providers.call_args_list] == [False, True, True, False]


def test_timeout_leaves_room_for_gemini(providers):
    with patch.object(llm.time, "monotonic", return_value=100) as clock:
        def send(url, **kwargs):
            if "x-goog-api-key" in kwargs["headers"]:
                assert kwargs["timeout"] == 3
                return gemini({"a": 1})
            assert kwargs["timeout"] == 2.5
            clock.return_value = 102
            raise httpx.ReadTimeout("busy")
        providers.side_effect = send
        assert llm.chat_json("s", "u") == {"a": 1}


def test_invalid_practice_report_is_replaced_by_valid_coaching(providers):
    from types import SimpleNamespace
    from app.services.practice_report import report
    from app.ml.types import SignalBundle
    bundle = SignalBundle.model_validate({
        "attempt_id": "a", "transcript": {"text": "Plant roots absorb water and nutrients from the soil."},
        "quality": {"audio_ok": True}, "language": {}, "provenance": {"source": "recorded_media"},
        "acoustic": {"duration_sec": 6, "speech_duration_sec": 5, "wpm": 90}, "fused": {"fluency": .8},
    })
    attempt = SimpleNamespace(id="a", prompt="What do roots do?", analysis_status="complete",
                              metrics=SimpleNamespace(signal_bundle_json=bundle.model_dump_json()))
    valid = {"diagnosis": {"headline": "Clear main point", "explanation": "The answer explains absorption."},
             "challenge": {"objective": "Explain how roots work", "framework": ["Function", "Example"],
                           "prompt": "Explain what roots do.", "timeLimitSeconds": 30, "weaknessTargeted": "Examples"}}
    providers.side_effect = [groq({"diagnosis": valid["diagnosis"]}), gemini(valid)]
    result = report(SimpleNamespace(topic="Plants", mode="impromptu", language="English"), [attempt])
    assert result["challenge"]["framework"] == valid["challenge"]["framework"]
    assert result["analysis"]["overallScore"] is None
    assert providers.call_count == 2


def test_missing_primary_key_uses_configured_model(providers, monkeypatch):
    monkeypatch.setattr(llm, "settings_for", lambda role: llm.LLMSettings("", "unused", "unused", 5, 2048))
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test-model")
    providers.return_value = gemini({"answer": "valid"})
    assert llm.chat_json("s", "u") == {"answer": "valid"}
    assert providers.call_count == 1
    assert providers.call_args.args[0].endswith("/models/gemini-test-model:generateContent")


def test_invalid_question_or_empty_rubric_uses_gemini(providers):
    from app.agents.interviewer import render_prompt
    question = {"prompt_text": "What do roots do?", "expected_duration_sec": 45, "key_points": ["absorb water"],
                "reference_answer": "Roots absorb water and minerals."}
    providers.side_effect = [groq({**question, "key_points": ["  "]}), gemini(question)]
    assert render_prompt("Botany")["key_points"] == ["absorb water"]
    assert providers.call_count == 2


def test_wrong_language_gets_one_gemini_attempt(providers):
    from app.api.rest.debate import DebateCounterRequest, generate_counter
    answer = "लेकिन इस सेवा की लागत कौन वहन करेगा?"
    providers.side_effect = [groq({"counter_argument": "Wrong language here."}), gemini({"counter_argument": answer})]
    request = DebateCounterRequest(topic="Public transport", user_transcript="छात्रों के लिए बस मुफ्त होनी चाहिए।")
    assert generate_counter(request)["counter_argument"] == answer
    assert providers.call_count == 2


def test_coaching_must_cite_measured_evidence(providers):
    from app.agents.diagnosis import render_diagnosis
    from app.ml.types import CandidateFailure, Evidence
    candidate = CandidateFailure(condition="freeze", score=.5, evidence_ids=["pause"])
    evidence = Evidence(id="pause", attempt_id="a", metric="pause", delta=.3, threshold=.2, modality="audio")
    diagnosis = {"condition": "freeze", "rationale": "The pause increased.", "evidence_ids": ["pause"]}
    providers.side_effect = [groq({**diagnosis, "evidence_ids": ["invented"]}), gemini(diagnosis)]
    result = render_diagnosis([candidate], [evidence], "Example transcript")
    assert result["evidence_ids"] == ["pause"]
    assert providers.call_count == 2


def test_coaching_challenge_rejects_blank_steps(providers):
    from app.agents.challenge import render_challenge
    valid = {"objective": "Explain the example", "coaching": "Start with your main point.",
             "framework": ["State the claim", "Give an example"]}
    providers.side_effect = [groq({**valid, "framework": [" "]}), gemini(valid)]
    challenge = render_challenge({"condition": "freeze"}, "How do plants grow?")
    assert challenge["framework"] == valid["framework"]
    assert providers.call_count == 2


def test_reflected_credential_never_enters_an_app_response(providers):
    providers.side_effect = [groq({"reply": "primary-test-only"}), gemini({"reply": "secondary-test-only"})]
    with pytest.raises(llm.LLMError) as error:
        llm.chat_json("s", "u")
    assert error.value.code == "invalid_response"
    assert "test-only" not in str(error.value)


def test_both_fail_no_data_or_secrets_in_errors(providers, caplog):
    from app.agents.interviewer import render_prompt
    caplog.set_level("INFO")
    topic = "private learner input"
    providers.side_effect = [httpx.ConnectError("primary-test-only"),
                             gemini({"prompt_text": "private provider reply", "unknown": "secondary-test-only"})]
    with pytest.raises(llm.LLMError) as error:
        render_prompt(topic)
    assert error.value.code == "invalid_response"
    assert providers.call_count == 2
    text = "".join(traceback.format_exception(error.value)) + caplog.text + repr(llm.settings_for("questions"))
    assert not any(word in text for word in ["primary-test-only", "secondary-test-only", "private provider", "private learner"])


def test_independent_cooldowns_and_retry_hint(providers):
    providers.side_effect = [httpx.Response(429, headers={"Retry-After": "15"}),
                             httpx.Response(429, headers={"Retry-After": "8"})]
    for _ in range(2):
        with pytest.raises(llm.LLMError) as error:
            llm.chat_json("s", "u")
        assert error.value.code == "rate_limited" and error.value.retry_after == 8
    assert providers.call_count == 2


@pytest.mark.parametrize("secondary", [gemini({"x": 1}, "MAX_TOKENS"), httpx.Response(200, json={"candidates": []}),
                                      httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})])
def test_no_partial_or_blocked_response_is_accepted(providers, secondary):
    providers.side_effect = [httpx.Response(503), secondary]
    with pytest.raises(llm.LLMError, match="invalid response"):
        llm.chat_json("s", "u")


def test_independent_credentials_and_models(monkeypatch):
    monkeypatch.setenv("GROQ_QUESTIONS_API_KEY","test-question-key")
    monkeypatch.setenv("GROQ_ANSWERS_API_KEY","test-answer-key")
    monkeypatch.setenv("GROQ_ANSWERS_MODEL","test-answer-model")
    assert llm.settings_for("questions").api_key=="test-question-key"
    assert llm.settings_for("answers").api_key=="test-answer-key"
    assert llm.settings_for("answers").model=="test-answer-model"
    assert llm.settings_for("questions").base_url=="https://api.groq.com/openai/v1"


def test_missing_credential_fails_explicitly():
    cfg=llm.LLMSettings("","https://api.example.invalid/v1","test",1,128)
    with patch.object(llm,"settings_for",return_value=cfg),pytest.raises(llm.LLMError) as error:
        llm.chat_json("system","user",role="answers")
    assert error.value.code=="not_configured"


def test_rate_limit_respects_wait_without_key_rotation():
    cfg=llm.LLMSettings("test-only-key","https://api.example.invalid/v1","test",1,128)
    response=httpx.Response(429,headers={"retry-after":"12"})
    with patch.object(llm,"settings_for",return_value=cfg),patch.object(llm.httpx,"post",return_value=response) as request:
        with pytest.raises(llm.LLMError) as error:llm.chat_json("s","u",role="questions")
        assert error.value.retry_after==12
        with pytest.raises(llm.LLMError):llm.chat_json("s","u",role="answers")
        assert request.call_count==1


def test_rejected_credential_does_not_try_a_different_key():
    cfg=llm.LLMSettings("test-only-key","https://api.example.invalid/v1","test",1,128)
    with patch.object(llm,"settings_for",return_value=cfg),patch.object(llm.httpx,"post",return_value=httpx.Response(401,text="sensitive-provider-message")) as request:
        with pytest.raises(llm.LLMError) as error:llm.chat_json("s","u",role="answers")
        assert error.value.code=="credentials_rejected"
        assert "sensitive" not in str(error.value)
        assert request.call_count==1


def test_transient_retry_uses_same_configured_credential():
    cfg=llm.LLMSettings("test-only-key","https://api.example.invalid/v1","test",1,128)
    responses=[httpx.Response(503),httpx.Response(200,json={"choices":[{"message":{"content":json.dumps({"result":"reviewed"})}}]})]
    with patch.object(llm,"settings_for",return_value=cfg),patch.object(llm.time,"sleep"),patch.object(llm.httpx,"post",side_effect=responses) as request:
        assert llm.chat_json("s","u",role="coaching")=={"result":"reviewed"}
        assert request.call_args_list[0].kwargs["headers"]==request.call_args_list[1].kwargs["headers"]


def test_malformed_json_does_not_generate_fallback_data():
    cfg=llm.LLMSettings("test-only-key","https://api.example.invalid/v1","test",1,128)
    with patch.object(llm,"settings_for",return_value=cfg),patch.object(llm.httpx,"post",return_value=httpx.Response(200,json={"choices":[{"message":{"content":"not json"}}]})):
        with pytest.raises(llm.LLMError) as error:llm.chat_json("s","u")
        assert error.value.code=="invalid_response"
