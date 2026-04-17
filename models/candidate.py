from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import DateTime, Enum as SAEnum, Integer, String, Text, func
from sqlalchemy.dialects.sqlite import JSON
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class CandidateStatus(str, Enum):
    """Supported candidate workflow stages."""

    NEW = "new"
    SCREENED = "screened"
    INTERVIEWED = "interviewed"
    OFFERED = "offered"
    HIRED = "hired"
    REJECTED = "rejected"


class EducationItem(BaseModel):
    school: str = ""
    degree: str = ""
    major: str = ""
    start_date: str | None = None
    end_date: str | None = None
    details: str = ""


class ExperienceItem(BaseModel):
    company: str = ""
    title: str = ""
    start_date: str | None = None
    end_date: str | None = None
    responsibilities: list[str] = Field(default_factory=list)
    achievements: list[str] = Field(default_factory=list)
    summary: str = ""


class CandidateProfile(BaseModel):
    """Standardized candidate payload used by parsing and CRUD tools."""

    model_config = ConfigDict(extra="allow", use_enum_values=True)

    full_name: str = ""
    phone: str | None = None
    email: EmailStr | None = None
    location: str | None = None
    summary: str | None = None
    education: list[EducationItem] = Field(default_factory=list)
    work_experience: list[ExperienceItem] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    expected_salary: str | None = None
    current_company: str | None = None
    current_title: str | None = None
    years_of_experience: float | None = None
    certifications: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    raw_resume_text: str = ""
    resume_source: str | None = None


class ScreeningResult(BaseModel):
    score: int
    match_level: str
    reasons: list[str]
    matched_keywords: list[str] = Field(default_factory=list)
    missing_keywords: list[str] = Field(default_factory=list)


class CandidateFilters(BaseModel):
    keyword: str | None = None
    status: CandidateStatus | None = None
    min_score: int | None = None
    max_score: int | None = None
    skills_any: list[str] = Field(default_factory=list)
    email: str | None = None
    current_company: str | None = None
    created_after: datetime | None = None
    created_before: datetime | None = None


class CandidateRecord(CandidateProfile):
    id: int
    status: CandidateStatus = CandidateStatus.NEW
    screening_score: int | None = None
    match_level: str | None = None
    screening_reasons: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class SaveCandidateResult(BaseModel):
    success: bool
    candidate_id: int | None = None
    message: str
    confirmation_required: bool = False


class StatusUpdateResult(BaseModel):
    success: bool
    candidate_id: int
    old_status: CandidateStatus | None = None
    new_status: CandidateStatus
    message: str
    confirmation_required: bool = False


class EmailSendResult(BaseModel):
    success: bool
    status: str
    to: str
    subject: str
    message_id: str | None = None
    preview_file: str | None = None
    confirmation_required: bool = False


class InterviewScheduleResult(BaseModel):
    success: bool
    candidate_id: int
    calendar_event_link: str | None = None
    calendar_event_id: str | None = None
    calendar_status: str
    email_status: str
    invite_file: str | None = None
    confirmation_required: bool = False


class InterviewQuestion(BaseModel):
    question: str
    rationale: str
    focus_area: str


class OfferDetails(BaseModel):
    company_name: str
    position_title: str
    department: str | None = None
    reporting_to: str | None = None
    work_location: str | None = None
    start_date: str
    base_salary: str
    probation_period: str | None = None
    bonus: str | None = None
    equity: str | None = None
    benefits: list[str] = Field(default_factory=list)
    expiration_date: str | None = None
    contact_name: str | None = None
    contact_title: str | None = None
    notes: str | None = None


class OfferDraft(BaseModel):
    candidate_id: int
    content: str
    file_path: str | None = None
    confirmation_required: bool = False


class RecruitmentEmailDraft(BaseModel):
    candidate_id: int
    email_type: str
    subject: str
    body: str


class ResumeGapAnalysis(BaseModel):
    overall_gap_level: str
    matched_strengths: list[str]
    gaps: list[str]
    improvement_tips: list[str]
    recommended_actions: list[str]


class CandidateORM(Base):
    """Database table for candidate records."""

    __tablename__ = "candidates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    education: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    work_experience: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    skills: Mapped[list[str]] = mapped_column(JSON, default=list)
    expected_salary: Mapped[str | None] = mapped_column(String(255), nullable=True)
    current_company: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    current_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    years_of_experience: Mapped[float | None] = mapped_column(nullable=True)
    certifications: Mapped[list[str]] = mapped_column(JSON, default=list)
    languages: Mapped[list[str]] = mapped_column(JSON, default=list)
    raw_resume_text: Mapped[str] = mapped_column(Text, default="")
    resume_source: Mapped[str | None] = mapped_column(String(255), nullable=True)
    resume_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    screening_score: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    match_level: Mapped[str | None] = mapped_column(String(20), nullable=True)
    screening_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[CandidateStatus] = mapped_column(
        SAEnum(CandidateStatus, native_enum=False),
        default=CandidateStatus.NEW,
        index=True,
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

