from __future__ import annotations

from typing import Any

from sqlalchemy import or_, select

from database import session_scope
from models.candidate import (
    CandidateFilters,
    CandidateORM,
    CandidateProfile,
    CandidateRecord,
    CandidateStatus,
    SaveCandidateResult,
    StatusUpdateResult,
)
from utils.helpers import confirm_write_action


def _to_record(candidate: CandidateORM) -> CandidateRecord:
    return CandidateRecord(
        id=candidate.id,
        full_name=candidate.full_name,
        phone=candidate.phone,
        email=candidate.email,
        location=candidate.location,
        summary=candidate.summary,
        education=candidate.education or [],
        work_experience=candidate.work_experience or [],
        skills=candidate.skills or [],
        expected_salary=candidate.expected_salary,
        current_company=candidate.current_company,
        current_title=candidate.current_title,
        years_of_experience=candidate.years_of_experience,
        certifications=candidate.certifications or [],
        languages=candidate.languages or [],
        raw_resume_text=candidate.raw_resume_text,
        resume_source=candidate.resume_source,
        status=candidate.status,
        screening_score=candidate.screening_score,
        match_level=candidate.match_level,
        screening_reasons=candidate.screening_reasons or [],
        created_at=candidate.created_at,
        updated_at=candidate.updated_at,
    )


async def get_candidate_by_id(candidate_id: int) -> CandidateORM | None:
    """Return the raw ORM candidate entity by its primary key."""

    async with session_scope() as session:
        result = await session.execute(select(CandidateORM).where(CandidateORM.id == candidate_id))
        return result.scalar_one_or_none()


async def save_candidate(
    candidate_data: dict[str, Any],
    require_confirmation: bool = True,
    ctx: Any = None,
) -> dict:
    """Persist a candidate profile to the database."""

    approved, reason = await confirm_write_action(
        ctx,
        action_name="保存候选人到数据库",
        details=f"候选人：{candidate_data.get('full_name') or '未命名'}",
        require_confirmation=require_confirmation,
    )
    if not approved:
        return SaveCandidateResult(
            success=False,
            candidate_id=None,
            message=f"保存已取消：{reason}",
            confirmation_required=require_confirmation,
        ).model_dump(mode="json")

    profile = CandidateProfile.model_validate(candidate_data)
    async with session_scope() as session:
        existing = None
        if profile.email or profile.phone:
            conditions = []
            if profile.email:
                conditions.append(CandidateORM.email == str(profile.email))
            if profile.phone:
                conditions.append(CandidateORM.phone == profile.phone)
            result = await session.execute(
                select(CandidateORM).where(or_(*conditions))
            )
            existing = result.scalar_one_or_none()

        candidate = existing or CandidateORM()
        candidate.full_name = profile.full_name
        candidate.phone = profile.phone
        candidate.email = str(profile.email) if profile.email else None
        candidate.location = profile.location
        candidate.summary = profile.summary
        candidate.education = [item.model_dump() for item in profile.education]
        candidate.work_experience = [item.model_dump() for item in profile.work_experience]
        candidate.skills = profile.skills
        candidate.expected_salary = profile.expected_salary
        candidate.current_company = profile.current_company
        candidate.current_title = profile.current_title
        candidate.years_of_experience = profile.years_of_experience
        candidate.certifications = profile.certifications
        candidate.languages = profile.languages
        candidate.raw_resume_text = profile.raw_resume_text
        candidate.resume_source = profile.resume_source
        candidate.resume_json = profile.model_dump(mode="json")
        if existing is None:
            session.add(candidate)
        await session.flush()

        return SaveCandidateResult(
            success=True,
            candidate_id=candidate.id,
            message="候选人已成功保存。",
            confirmation_required=False,
        ).model_dump(mode="json")


async def list_candidates(filters: dict[str, Any] | None = None) -> list[dict]:
    """List candidates and support combined filtering conditions."""

    candidate_filters = CandidateFilters.model_validate(filters or {})
    async with session_scope() as session:
        stmt = select(CandidateORM)
        if candidate_filters.status:
            stmt = stmt.where(CandidateORM.status == candidate_filters.status)
        if candidate_filters.min_score is not None:
            stmt = stmt.where(CandidateORM.screening_score >= candidate_filters.min_score)
        if candidate_filters.max_score is not None:
            stmt = stmt.where(CandidateORM.screening_score <= candidate_filters.max_score)
        if candidate_filters.email:
            stmt = stmt.where(CandidateORM.email == candidate_filters.email)
        if candidate_filters.current_company:
            stmt = stmt.where(CandidateORM.current_company.contains(candidate_filters.current_company))
        if candidate_filters.created_after:
            stmt = stmt.where(CandidateORM.created_at >= candidate_filters.created_after)
        if candidate_filters.created_before:
            stmt = stmt.where(CandidateORM.created_at <= candidate_filters.created_before)
        if candidate_filters.keyword:
            keyword = f"%{candidate_filters.keyword}%"
            stmt = stmt.where(
                or_(
                    CandidateORM.full_name.like(keyword),
                    CandidateORM.email.like(keyword),
                    CandidateORM.current_company.like(keyword),
                    CandidateORM.summary.like(keyword),
                )
            )
        result = await session.execute(stmt.order_by(CandidateORM.created_at.desc()))
        candidates = list(result.scalars().all())

    if candidate_filters.skills_any:
        expected = {skill.lower() for skill in candidate_filters.skills_any}
        candidates = [
            candidate
            for candidate in candidates
            if expected.intersection({skill.lower() for skill in candidate.skills or []})
        ]

    return [_to_record(candidate).model_dump(mode="json") for candidate in candidates]


async def update_candidate_status(
    candidate_id: int,
    new_status: str,
    notes: str | None = None,
    require_confirmation: bool = True,
    ctx: Any = None,
) -> dict:
    """Update a candidate's workflow status."""

    status = CandidateStatus(new_status)
    approved, reason = await confirm_write_action(
        ctx,
        action_name="更新候选人状态",
        details=f"candidate_id={candidate_id}, new_status={status.value}",
        require_confirmation=require_confirmation,
    )
    if not approved:
        return StatusUpdateResult(
            success=False,
            candidate_id=candidate_id,
            old_status=None,
            new_status=status,
            message=f"状态更新已取消：{reason}",
            confirmation_required=require_confirmation,
        ).model_dump(mode="json")

    async with session_scope() as session:
        result = await session.execute(select(CandidateORM).where(CandidateORM.id == candidate_id))
        candidate = result.scalar_one_or_none()
        if candidate is None:
            raise ValueError(f"Candidate `{candidate_id}` not found.")

        old_status = candidate.status
        candidate.status = status
        if notes:
            note_line = f"[{status.value}] {notes}"
            candidate.notes = f"{candidate.notes}\n{note_line}".strip() if candidate.notes else note_line
        await session.flush()

        return StatusUpdateResult(
            success=True,
            candidate_id=candidate_id,
            old_status=old_status,
            new_status=status,
            message="候选人状态已更新。",
            confirmation_required=False,
        ).model_dump(mode="json")
