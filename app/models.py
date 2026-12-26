from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class PinRequest(BaseModel):
    pin: str = ""


class SetControlRequest(BaseModel):
    value: str | int | float | bool


class ApplyControlsRequest(BaseModel):
    values: dict[str, str | int | float | bool]


class CaptureRequest(BaseModel):
    backup_to_pi: bool = False


BulbStrategy = Literal["auto", "press_full", "immediate"]


class BulbStartRequest(BaseModel):
    safety_seconds: int | None = Field(default=None, ge=1, le=86400)
    strategy: BulbStrategy = "auto"


class TimedBulbRequest(BaseModel):
    seconds: float = Field(ge=0.5, le=86400)
    strategy: BulbStrategy = "auto"


class ManualFocusRequest(BaseModel):
    direction: Literal["near", "far"]
    step: Literal["small", "medium", "large", "limit", "pull", "fast"] = "small"


class IntervalometerRequest(BaseModel):
    interval_seconds: float = Field(ge=1, le=86400)
    shots: int = Field(ge=1, le=10000)
    start_delay_seconds: float = Field(default=0, ge=0, le=86400)
    backup_to_pi: bool = False


class PresetPayload(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    description: str = Field(default="", max_length=280)
    required_mode: str = Field(default="M", max_length=20)
    values: dict[str, str | int | float | bool]
    notes: list[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        return " ".join(value.split())


class ApplyPresetRequest(BaseModel):
    preset_id: str


class AdvancedSetRequest(BaseModel):
    path: str
    value: Any


class DoubleExposureCompleteRequest(BaseModel):
    mode: Literal["screen", "average", "lighten", "darken", "additive"] = "screen"


class AIApplyRequest(BaseModel):
    response: str = Field(min_length=1, max_length=50000)
