"""Request and response models (they also generate openapi.yaml)."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .styles import STYLES


class SectionIn(BaseModel):
    start_s: float = Field(..., ge=0, description="Section start in seconds (snapped to the nearest beat).")
    mood: str = Field("", max_length=200, description="Mood or energy words, e.g. 'calm intro', 'uplifting peak'.")


class OutputIn(BaseModel):
    sample_rate: Literal[48000, 44100] = 48000
    target_lufs: float = Field(-16.0, ge=-30, le=-8)
    formats: list[Literal["wav", "mp3"]] = ["wav", "mp3"]


class MusicJobRequest(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "prompt": "warm, optimistic acoustic pop for a product launch, builds to an uplifting finish",
        "duration_s": 45.0,
        "sections": [{"start_s": 0.0, "mood": "calm intro"}, {"start_s": 12.5, "mood": "build-up"},
                     {"start_s": 30.0, "mood": "uplifting peak"}],
        "seed": 42}]})

    prompt: str = Field(..., min_length=1, max_length=1000)
    duration_s: float = Field(..., ge=5, le=300, description="5 to 300 seconds.")
    sections: Optional[list[SectionIn]] = Field(None, max_length=50)
    tempo_bpm: Optional[float] = Field(None, ge=40, le=220)
    key: Optional[str] = Field(None, max_length=20, description="e.g. 'D minor', 'F#', 'Bb major'.")
    loopable: bool = False
    narration_url: Optional[str] = Field(None, description="http(s) URL or upload:// reference from POST /api/v1/uploads.")
    seed: Optional[int] = Field(None, ge=0, le=2**31 - 1)
    style: Optional[str] = Field(None, description=f"Optional style override: {sorted(STYLES)}")
    output: OutputIn = OutputIn()
    callback_url: Optional[str] = Field(None, description="Called with the final job status, signed with "
                                                          "HMAC-SHA256 in X-IncuBrix-Signature.")

    @field_validator("style")
    @classmethod
    def _style(cls, v):
        if v is not None and v not in STYLES:
            raise ValueError(f"unknown style '{v}'; choose one of {sorted(STYLES)}")
        return v


class RegenerateRequest(BaseModel):
    stem: str = Field(..., description="Name of the stem to regenerate, e.g. 'drums'.")
    stem_seed: Optional[int] = Field(None, ge=0, le=2**31 - 1, description="New seed for that stem only.")
    callback_url: Optional[str] = None


class JobAccepted(BaseModel):
    job_id: str
    status: str
    status_url: str
    idempotent_replay: bool = False


class ErrorBody(BaseModel):
    code: str
    message: str
    retryable: bool
    details: dict = {}


class ErrorResponse(BaseModel):
    error: ErrorBody


class JobStatus(BaseModel):
    job_id: str
    kind: str
    status: Literal["queued", "running", "succeeded", "failed"]
    progress: int
    stage: str = ""
    created_at: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    attempts: int = 0
    warnings: list[dict] = []
    result: Optional[dict] = None
    error: Optional[ErrorBody] = None


class UploadResponse(BaseModel):
    upload_id: str
    narration_url: str
    bytes: int
