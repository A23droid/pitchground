from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from threading import Lock
from typing import Any, Literal
import httpx
from app.config import OPENAI_API_KEY, OPENAI_BASE_URL, OPENAI_MODEL

LLMRole = Literal["questions", "answers", "coaching", "debate"]
logger = logging.getLogger(__name__)
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_MODEL = "gemini-3.5-flash-lite"


class LLMError(RuntimeError):
    def __init__(self, code: str, role: str, retry_after: int | None = None):
        self.code, self.role, self.retry_after = code, role, retry_after
        messages = {
            "not_configured": "The AI service for this step is not configured.",
            "rate_limited": "The AI provider is busy. Retry after the indicated wait.",
            "credentials_rejected": "The AI provider rejected the credentials for this step.",
            "provider_unavailable": "The AI provider is temporarily unavailable. Please retry.",
            "invalid_response": "The AI provider returned an invalid response. Please retry.",
        }
        super().__init__(messages[code])


class _TransientFailure(LLMError):
    """Only transport and server failures merit repeating a primary request."""


@dataclass(frozen=True)
class LLMSettings:
    api_key: str = field(repr=False)
    base_url: str
    model: str
    timeout: float
    max_tokens: int


def settings_for(role: LLMRole) -> LLMSettings:
    prefix = f"GROQ_{role.upper()}"
    key = os.getenv(f"{prefix}_API_KEY", "").strip() or os.getenv("GROQ_API_KEY", "").strip()
    if key:
        base = os.getenv("GROQ_BASE_URL", "").strip() or "https://api.groq.com/openai/v1"
    else:
        key, base = OPENAI_API_KEY.strip(), OPENAI_BASE_URL
    model = os.getenv(f"{prefix}_MODEL", "").strip() or os.getenv("GROQ_MODEL", "").strip() or OPENAI_MODEL
    return LLMSettings(key, base.rstrip("/"), model, float(os.getenv("LLM_TIMEOUT_SECONDS", "45")), int(os.getenv("LLM_MAX_COMPLETION_TOKENS", "4096")))


def gemini_enabled() -> bool:
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


def _gemini_settings(primary: LLMSettings) -> LLMSettings:
    model = os.getenv("GEMINI_MODEL", "").strip() or GEMINI_MODEL
    return LLMSettings(os.getenv("GEMINI_API_KEY", "").strip(), GEMINI_BASE, model,
                       primary.timeout, primary.max_tokens)


_cooldowns: dict[tuple[str, str], float] = {}
_lock = Lock()


def _retry_seconds(value: str | None) -> int:
    if value:
        try: return max(1, math.ceil(float(value)))
        except (ValueError, OverflowError):
            try: return max(1, math.ceil((parsedate_to_datetime(value)-datetime.now(timezone.utc)).total_seconds()))
            except (TypeError, ValueError, OverflowError): pass
    return 60


def _post(cfg: LLMSettings, role: LLMRole, url: str, headers: dict, payload: dict) -> dict:
    if not cfg.api_key:
        raise LLMError("not_configured", role)
    bucket = (cfg.base_url, cfg.model)
    with _lock:
        remaining = _cooldowns.get(bucket, 0)-time.monotonic()
    if remaining > 0:
        raise LLMError("rate_limited", role, math.ceil(remaining))
    try:
        target = httpx.URL(url)
        if (target.scheme != "https" or target.userinfo or target.query or target.fragment):
            raise LLMError("not_configured", role)
        response = httpx.post(url, headers=headers, json=payload, timeout=cfg.timeout, follow_redirects=False)
    except httpx.RequestError:
        raise _TransientFailure("provider_unavailable", role) from None
    except (httpx.InvalidURL, UnicodeError):
        raise LLMError("not_configured", role) from None
    if response.status_code == 429:
        retry = _retry_seconds(response.headers.get("retry-after"))
        with _lock:
            _cooldowns[bucket] = time.monotonic() + retry
        raise LLMError("rate_limited", role, retry)
    if response.status_code in (401, 403):
        raise LLMError("credentials_rejected", role)
    if response.status_code >= 500:
        raise _TransientFailure("provider_unavailable", role)
    if not response.is_success:
        raise LLMError("provider_unavailable", role)
    try:
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (ValueError, RecursionError):
        raise LLMError("invalid_response", role) from None


def _primary(cfg, role, system, user, temperature, response_schema):
    payload = {"model": cfg.model, "temperature": temperature,
               "max_completion_tokens": cfg.max_tokens,
               "response_format": {"type": "json_object"},
               "messages": [{"role":"system","content":system},{"role":"user","content":user}]}
    if (response_schema and cfg.base_url == "https://api.groq.com/openai/v1"
            and cfg.model in {"openai/gpt-oss-120b", "openai/gpt-oss-20b"}):
        payload["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "interview_review", "strict": True, "schema": response_schema,
        }}
    data = _post(cfg, role, f"{cfg.base_url}/chat/completions",
                 {"Authorization": f"Bearer {cfg.api_key}"}, payload)
    choice = data["choices"][0]
    if choice.get("finish_reason") not in (None, "stop") or choice["message"].get("refusal"):
        raise ValueError
    return choice["message"]["content"]


def _gemini(cfg, role, system, user, response_schema):
    # The host is fixed. Keep the credential out of URLs, request bodies and prompts.
    if not re.fullmatch(r"gemini-[a-zA-Z0-9._-]+", cfg.model):
        raise LLMError("not_configured", role)
    generation = {"responseMimeType": "application/json", "maxOutputTokens": cfg.max_tokens}
    if response_schema:
        generation["responseJsonSchema"] = response_schema
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": generation,
    }
    data = _post(cfg, role, f"{GEMINI_BASE}/models/{cfg.model}:generateContent",
                 {"x-goog-api-key": cfg.api_key}, payload)
    candidate = data["candidates"][0]
    if candidate.get("finishReason") not in (None, "STOP"):
        raise ValueError
    return "".join(part["text"] for part in candidate["content"]["parts"] if not part.get("thought"))


def chat_json(system: str, user: str, *, role: LLMRole = "coaching", temperature: float = 0.3,
              response_schema: dict[str, Any] | None = None,
              validate: Callable[[dict], object] | None = None,
              provenance: dict | None = None) -> dict[str, Any]:
    """Try the configured primary first. Only a validated result can win the request."""
    primary = settings_for(role)
    fallback = _gemini_settings(primary)
    started = time.monotonic()
    if fallback.api_key:
        # Reserve time for Gemini before the caller's own timeout expires.
        primary = replace(primary, timeout=primary.timeout / 2)
    for attempt in range(2):
        use_gemini = attempt == 1 and bool(fallback.api_key)
        cfg = fallback if use_gemini else primary
        try:
            raw = (_gemini(cfg, role, system, user, response_schema) if use_gemini
                   else _primary(cfg, role, system, user, temperature, response_schema))
            if not isinstance(raw, str) or cfg.api_key in raw:
                raise ValueError
            parsed = json.loads(raw)
            if not isinstance(parsed, dict) or not parsed:
                raise ValueError
            if validate and fallback.api_key:
                # Include task-level checks (rubric, quotes, language) in failover.
                validate(parsed)
            if provenance is not None:
                provenance["answer_model"] = cfg.model
            return parsed
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
            # Provider text and validation errors may contain private inputs.
            failure = LLMError("invalid_response", role)
        except LLMError as exc:
            failure = exc
        if attempt:
            raise failure from None
        if fallback.api_key:
            logger.info("Switching to Gemini for %s (%s)", role, failure.code)
            elapsed = time.monotonic() - started
            fallback = replace(fallback, timeout=max(primary.timeout, fallback.timeout - elapsed))
        elif isinstance(failure, _TransientFailure):
            time.sleep(.25)
        else:
            raise failure from None
    raise LLMError("provider_unavailable", role)
