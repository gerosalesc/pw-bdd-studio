"""Pydantic models shared across pw-bdd-studio catalog, annotations, runner, and API."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


class PurposeProfile(BaseModel):
    """Audience profile for explanatory video texts (e.g., User Manual vs QA Training)."""

    id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9_-]{0,48}$")
    label: str = Field(..., min_length=1, max_length=120)
    badge_text: str = Field(..., min_length=1, max_length=48)
    accent_color: str = Field(default="#10b981", pattern=r"^#[0-9a-fA-F]{6}$")
    description: str = Field(default="", max_length=400)
    builtin: bool = False


class StepAnnotation(BaseModel):
    """Explanatory caption attached to a single scenario step for a specific purpose."""

    step_index: int = Field(..., ge=0)
    step_signature: str = Field(default="")
    title: str = Field(default="", max_length=180)
    body: str = Field(default="", max_length=600)
    highlight_note: str = Field(default="", max_length=240)
    enabled: bool = True


class ScenarioPurposeAnnotation(BaseModel):
    """Full annotation bundle for one scenario under one audience purpose."""

    purpose_id: str
    intro_title: str = Field(default="", max_length=180)
    intro_body: str = Field(default="", max_length=400)
    steps: list[StepAnnotation] = Field(default_factory=list)


class ScenarioAnnotationSaveRequest(BaseModel):
    """Payload to save explanatory step texts for a single (scenario, purpose) pair."""

    purpose_id: str
    intro_title: str = Field(default="", max_length=180)
    intro_body: str = Field(default="", max_length=400)
    steps: list[StepAnnotation] = Field(default_factory=list)


class CatalogStep(BaseModel):
    index: int
    keyword: str
    name: str
    line_number: int


class CatalogScenario(BaseModel):
    scenario_key: str
    tc_id: str = ""
    role_group: str
    feature_name: str
    feature_rel_path: str
    scenario_name: str
    line_number: int
    tags: list[str] = Field(default_factory=list)
    is_ignored: bool = False
    templated: bool = False
    steps: list[CatalogStep] = Field(default_factory=list)
    example_rows: list[dict[str, str]] = Field(default_factory=list)
    annotated_purposes: list[str] = Field(default_factory=list)


class CatalogFeature(BaseModel):
    feature_rel_path: str
    feature_name: str
    role_group: str
    tags: list[str] = Field(default_factory=list)
    scenarios: list[CatalogScenario] = Field(default_factory=list)


class CatalogResponse(BaseModel):
    project_name: str
    features_dir: str
    roles: list[str]
    all_tags: list[str]
    total_features: int
    total_scenarios: int
    ignored_count: int
    features: list[CatalogFeature]


class SpeedSettings(BaseModel):
    preset: Literal["fast", "qa_normal", "qa_training", "end_user_manual", "custom"] = (
        "end_user_manual"
    )
    slow_mo_ms: int = Field(default=500, ge=0, le=3000)
    step_pause_ms: int = Field(default=1500, ge=0, le=8000)
    video_speed_factor: float = Field(default=1.0, ge=0.5, le=2.0)


class RunCreateRequest(BaseModel):
    scenario_keys: list[str] = Field(..., min_length=1)
    purpose_id: str = "end_user"
    speed: SpeedSettings = Field(default_factory=SpeedSettings)
    record_video: bool = True
    burn_captions: bool = True
    caption_layout: Literal["bottom_bar", "overlay"] = "bottom_bar"
    headed: bool = False
    include_ignored: bool = False
    video_width: int = Field(default=1280, ge=320, le=1920)
    video_height: int = Field(default=800, ge=240, le=1200)


class ExportVideoRequest(BaseModel):
    purpose_id: str
    caption_layout: Literal["bottom_bar", "overlay"] = "bottom_bar"
    video_speed_factor: float = Field(default=1.0, ge=0.5, le=2.0)
