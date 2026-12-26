from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class LearnerCreate(BaseModel):
    display_name: str
    practice_language: Literal["en", "hi"] = "en"


class LearnerOut(BaseModel):
    id: str
    display_name: str
    practice_language: str
    email: str | None = None
    created_at: str | None = None


class SessionCreate(BaseModel):
    learner_id: str | None = None
    mode: Literal["interview", "debate", "impromptu", "language-diagnostic", "recovery-training"] = "interview"
    topic: str = Field(min_length=2, max_length=2000, pattern=r"\S")
    audience: str = ""
    language: str = "English"
    difficulty: str = "Standard"
    policy: dict[str, Any] | None = None

    @field_validator("policy")
    @classmethod
    def reject_client_policy(cls, value):
        if value:
            raise ValueError("Practice policy is managed by the server; use the session setup fields.")
        return value


class AdvanceBody(BaseModel):
    from_phase: str
    baseline_attempt_id: str | None = None


class AttemptCreate(BaseModel):
    interruption_sec: float | None = Field(default=None, ge=0, le=3600)
    role: str = "baseline"
    language: Literal["en", "hi", "ml", "auto"] | None = None
    prompt: str | None = Field(default=None, min_length=2, max_length=4000)


class SessionFinish(BaseModel):
    phase: str = "completed"
    diagnosis: dict[str, Any] | None = None
    transcript: str | None = None
    metrics: dict[str, Any] | None = None


class ErrorBody(BaseModel):
    error: dict[str, Any]

