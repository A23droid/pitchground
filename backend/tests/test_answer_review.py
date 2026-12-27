"""Offline contract tests using a written answer and explicit provider test doubles."""
import json
import traceback
from unittest.mock import Mock

import pytest


@pytest.fixture
def service():
    from app.services import answer_review
    return answer_review


@pytest.fixture
def inputs():
    return {
        "prompt": "How would you evaluate a library's new hours?",
        "reference": "Compare readership before and after the change and include staffing costs.",
        "key_points": ["Compare readership", "Include staffing costs"],
        "transcript": "I would  track library visits. Compare the same weekdays before and after the change.",
        "language": "en",
    }


@pytest.fixture
def provider(service, monkeypatch):
    feedback = {
        "reason": "The answer gives a measurable outcome.",
        "proof": 1,
        "fix": "State how staffing costs affect the decision.",
    }
    response = {
        "correctness": dict(feedback, grade=3),
        "relevance": dict(feedback, grade=4),
        "specificity": dict(feedback, grade=2, proof=2),
        "clarity": dict(feedback, grade=3),
        "coverage": feedback.copy(),
        "coverage_details": [
            {"index": 1, "grade": 4, "proof": 2},
            {"index": 2, "grade": 0, "proof": None},
        ],
        "structure": dict(feedback, opening={"grade": 3, "proof": 1}, main={"grade": 4, "proof": 2},
                          conclusion={"grade": 0, "proof": None}),
    }
    client = Mock(return_value=response)
    monkeypatch.setattr(service, "chat_json", client)
    return client


def test_joined_sentences_give_separate_verbatim_evidence(service):
    raw = "It identifies a row.A foreign key  references another row.For example, a customer."
    excerpts = service._excerpts(raw)
    assert list(excerpts.values()) == [
        "It identifies a row.", "A foreign key  references another row.", "For example, a customer."
    ]
    assert "".join(excerpts.values()) == raw


def test_gemini_replaces_invalid_proof_and_keeps_the_saved_rubric(service, inputs, provider, monkeypatch):
    import httpx
    from app.agents import llm_client
    monkeypatch.setattr(service, "chat_json", llm_client.chat_json)
    monkeypatch.setattr(llm_client, "settings_for", lambda role:
                        llm_client.LLMSettings("primary-test-only", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b", 5, 2048))
    monkeypatch.setenv("GEMINI_API_KEY", "secondary-test-only")
    valid = provider.return_value
    bad = {**valid, "clarity": {**valid["clarity"], "proof": 999}}
    post = Mock(side_effect=[
        httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(bad)}}]}),
        httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(valid)}]}}]}),
    ])
    monkeypatch.setattr(llm_client.httpx, "post", post)
    result = service.review_answer(**inputs)
    assert result["clarity"]["proof"] in inputs["transcript"]
    assert result["coverage"]["score"] == .5
    primary, fallback = [call.kwargs["json"] for call in post.call_args_list]
    assert primary["messages"][1]["content"] == fallback["contents"][0]["parts"][0]["text"]
    assert primary["response_format"]["json_schema"]["schema"] == fallback["generationConfig"]["responseJsonSchema"]


def test_exact_proofs_and_server_derived_scores(service, inputs, provider):
    result = service.review_answer(**inputs)
    assert provider.call_count == 1
    assert provider.call_args.kwargs["role"] == "answers"
    assert provider.call_args.kwargs["temperature"] == 0.0
    schema = provider.call_args.kwargs["response_schema"]
    assert schema["additionalProperties"] is False
    assert schema["$defs"]["_Rating"]["properties"]["proof"]["enum"] == [1, 2]
    assert schema["$defs"]["_Point"]["properties"]["index"]["enum"] == [1, 2]
    system, data = provider.call_args.args
    request = json.loads(data)
    assert inputs["transcript"] not in system
    assert request["question"] == inputs["prompt"]
    assert request["reference"] == inputs["reference"]
    assert [entry["point"] for entry in request["key_points"]] == inputs["key_points"]
    for name in service.DIMENSIONS:
        assert set(result[name]) == {"score", "reason", "proof", "fix"}
        assert 0 <= result[name]["score"] <= 1
        assert result[name]["proof"] in inputs["transcript"]
    assert result["correctness"]["proof"] == "I would  track library visits."
    assert result["specificity"]["proof"] == "Compare the same weekdays before and after the change."
    assert result["coverage"]["score"] == 0.5
    assert result["structure"]["score"] == pytest.approx((0.75 + 1 + 0) / 3)
    assert result["coverage_details"] == [
        {"key_point": inputs["key_points"][0], "score": 1.0, "proof": result["specificity"]["proof"]},
        {"key_point": inputs["key_points"][1], "score": 0.0, "proof": None},
    ]


@pytest.mark.parametrize(("field", "value", "code"), [
    ("prompt", " ", "missing_prompt"),
    ("reference", None, "missing_reference"),
    ("reference", "\n", "missing_reference"),
    ("key_points", [], "missing_key_points"),
    ("key_points", ["first", " "], "missing_key_points"),
    ("transcript", "Um... umm uh hmmm, really really really really really really really really", "short_answer"),
    ("transcript", "I will compare four weeks before and after opening.", "short_answer"),
])
def test_invalid_inputs_cannot_trigger_a_review(service, inputs, provider, field, value, code):
    inputs[field] = value
    with pytest.raises(service.AnswerReviewUnavailable) as caught:
        service.review_answer(**inputs)
    assert caught.value.code == code
    provider.assert_not_called()


def test_sufficient_counts_words_and_excludes_hesitations(service):
    assert service.is_sufficient("I will compare four weeks before and after opening hours.")
    assert not service.is_sufficient("I I will compare four weeks before and after opening. Um, hmm!")
    assert service.is_sufficient("मैं हर सप्ताह लोगों की संख्या और खर्च की तुलना करूंगा।")
    assert not service.is_sufficient("... !!! उम ह्म्म मतलब umm er uh hmm")


@pytest.mark.parametrize("change", [
    lambda raw: raw.pop("clarity"),
    lambda raw: raw["clarity"].update(grade=True),
    lambda raw: raw["correctness"].update(grade=5),
    lambda raw: raw["relevance"].update(grade=-1),
    lambda raw: raw["specificity"].update(proof="Imagined transcript line"),
    lambda raw: raw["correctness"].update(proof=0),
    lambda raw: raw["correctness"].update(proof=3),
    lambda raw: raw["coverage"].update(reason="   "),
    lambda raw: raw["coverage"].update(grade=4),
    lambda raw: raw["coverage_details"].pop(),
    lambda raw: raw["coverage_details"].reverse(),
    lambda raw: raw["coverage_details"][1].update(index=1),
    lambda raw: raw["coverage_details"][1].update(grade=1),
    lambda raw: raw["coverage_details"][0].update(proof=99),
    lambda raw: raw["structure"].pop("opening"),
    lambda raw: raw["structure"]["main"].update(proof=None),
    lambda raw: raw["structure"]["conclusion"].update(proof=-1),
])
def test_malformed_or_ungrounded_provider_data_never_becomes_a_score(service, inputs, provider, change):
    change(provider.return_value)
    with pytest.raises(service.LLMError) as caught:
        service.review_answer(**inputs)
    assert caught.value.code == "invalid_response"
    assert caught.value.role == "answers"
    assert provider.call_count == 1


def test_failure_is_private_and_retry_hint_survives(service, inputs, provider, caplog):
    def failure(*args, **kwargs):
        raise service.LLMError("rate_limited", "answers", 12) from ValueError(inputs["transcript"])

    provider.side_effect = failure
    with pytest.raises(service.LLMError) as caught:
        service.review_answer(**inputs)
    assert (caught.value.code, caught.value.retry_after) == ("rate_limited", 12)
    assert inputs["transcript"] not in "".join(traceback.format_exception(caught.value)) + caplog.text
    assert provider.call_count == 1


def test_non_english_excerpts_stay_verbatim_and_feedback_matches_script(service, inputs, provider):
    inputs["transcript"] = "मैं हर सप्ताह लोगों की संख्या देखूंगा। मैं पुराने और नए समय की तुलना करूंगा।"
    with pytest.raises(service.LLMError, match="invalid response"):
        service.review_answer(**inputs)
    for name in service.DIMENSIONS:
        provider.return_value[name].update(reason="संख्या की तुलना स्पष्ट है।", fix="खर्च भी जोड़ें।")
    result = service.review_answer(**inputs)
    assert json.loads(provider.call_args.args[1])["feedback_language"] == "Hindi"
    assert result["correctness"]["proof"] == "मैं हर सप्ताह लोगों की संख्या देखूंगा।"
    assert result["coverage_details"][0]["proof"] == "मैं पुराने और नए समय की तुलना करूंगा।"
