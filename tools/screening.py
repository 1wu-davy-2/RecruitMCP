from __future__ import annotations

import math
import re
from typing import Any

from mcp.server.fastmcp import Context

from models.candidate import CandidateProfile, ScreeningResult
from tools.resume_parser import KNOWN_SKILLS
from utils.helpers import extract_json_from_text, sample_text


DEGREE_PRIORITY = ["博士", "phd", "硕士", "master", "mba", "本科", "bachelor", "大专", "associate"]


def _normalize_profile(resume_json: dict[str, Any] | CandidateProfile) -> CandidateProfile:
    if isinstance(resume_json, CandidateProfile):
        return resume_json
    return CandidateProfile.model_validate(resume_json)


def _extract_keywords(text: str) -> list[str]:
    keywords: list[str] = []
    for skill in KNOWN_SKILLS:
        if re.search(rf"\b{re.escape(skill)}\b", text, re.I) or skill in text:
            keywords.append(skill)

    chinese_keywords = re.findall(r"[\u4e00-\u9fff]{2,8}", text)
    for keyword in chinese_keywords:
        if keyword not in keywords and keyword not in {"负责", "熟悉", "优先", "经验", "能力", "以上", "相关"}:
            keywords.append(keyword)
    return keywords[:40]


def _extract_required_years(jd_text: str) -> float | None:
    match = re.search(r"(\d+(?:\.\d+)?)\s*年(?:以上)?", jd_text)
    return float(match.group(1)) if match else None


def _extract_required_degree(jd_text: str) -> str | None:
    lowered = jd_text.lower()
    for degree in DEGREE_PRIORITY:
        if degree in lowered:
            return degree
    return None


def _degree_score(candidate: CandidateProfile, jd_degree: str | None) -> tuple[int, str]:
    if not jd_degree:
        return 10, "JD 未明确学历要求，学历项按中性得分处理。"
    combined = " ".join(
        " ".join([edu.degree, edu.major, edu.details]) for edu in candidate.education
    ).lower()
    if jd_degree.lower() in combined:
        return 15, f"候选人学历信息覆盖 JD 要求的 `{jd_degree}`。"
    if jd_degree.lower() in {"本科", "bachelor"} and candidate.education:
        return 10, "候选人具备明确教育背景，但学位层级与 JD 表述不完全一致。"
    return 4, f"简历中未看到与 `{jd_degree}` 明确匹配的学历信息。"


def _experience_score(candidate: CandidateProfile, required_years: float | None) -> tuple[int, str]:
    candidate_years = candidate.years_of_experience or 0.0
    if required_years is None:
        score = min(25, 8 + int(min(candidate_years, 8) * 2))
        return score, "JD 未写明年限要求，按候选人简历经验年限折算。"
    if candidate_years >= required_years:
        return 25, f"候选人经验年限约 {candidate_years:g} 年，满足 JD 对 {required_years:g} 年经验的要求。"
    ratio = candidate_years / required_years if required_years else 0
    return max(6, int(25 * ratio)), f"候选人经验约 {candidate_years:g} 年，略低于 JD 的 {required_years:g} 年要求。"


def _skill_score(candidate: CandidateProfile, jd_keywords: list[str]) -> tuple[int, list[str], list[str], str]:
    candidate_text = " ".join(candidate.skills) + "\n" + candidate.raw_resume_text
    jd_skills = [keyword for keyword in jd_keywords if keyword in KNOWN_SKILLS or len(keyword) <= 8][:15]
    if not jd_skills:
        return 20, [], [], "JD 未提炼出明确技能关键词，技能项按中性评分处理。"

    matched = []
    missing = []
    for skill in jd_skills:
        if re.search(rf"\b{re.escape(skill)}\b", candidate_text, re.I) or skill in candidate_text:
            matched.append(skill)
        else:
            missing.append(skill)

    ratio = len(matched) / len(jd_skills) if jd_skills else 0
    score = min(45, max(8, math.floor(45 * ratio)))
    reason = f"JD 技能关键词命中 {len(matched)}/{len(jd_skills)}，核心匹配项包括：{', '.join(matched[:6]) or '暂无'}。"
    return score, matched, missing, reason


def _local_screen(candidate: CandidateProfile, jd_text: str) -> ScreeningResult:
    jd_keywords = _extract_keywords(jd_text)
    skill_score, matched, missing, skill_reason = _skill_score(candidate, jd_keywords)
    experience_score, experience_reason = _experience_score(candidate, _extract_required_years(jd_text))
    degree_score, degree_reason = _degree_score(candidate, _extract_required_degree(jd_text))

    bonus = 0
    bonus_reasons: list[str] = []
    if candidate.current_company:
        if candidate.current_company in jd_text:
            bonus += 8
            bonus_reasons.append(f"当前公司 `{candidate.current_company}` 与 JD 目标背景高度相关。")
        elif re.search(re.escape(candidate.current_company), jd_text, re.I):
            bonus += 5
            bonus_reasons.append(f"JD 对候选人当前公司背景有明显相关性。")
    if candidate.summary and len(candidate.summary) > 40:
        bonus += 5
        bonus_reasons.append("简历信息相对完整，便于后续面试深挖。")

    score = min(100, skill_score + experience_score + degree_score + bonus)
    match_level = "strong" if score >= 80 else "medium" if score >= 60 else "weak"
    reasons = [skill_reason, experience_reason, degree_reason, *bonus_reasons]
    if missing:
        reasons.append(f"当前主要差距点：{', '.join(missing[:6])}。")

    return ScreeningResult(
        score=score,
        match_level=match_level,
        reasons=reasons,
        matched_keywords=matched,
        missing_keywords=missing,
    )


async def screen_candidate(
    resume_json: dict[str, Any],
    jd_text: str,
    ctx: Context | None = None,
    use_sampling: bool = True,
) -> dict:
    """Score a resume against a JD and return score, match level, and reasons."""

    candidate = _normalize_profile(resume_json)
    fallback = _local_screen(candidate, jd_text)

    if use_sampling and ctx is not None:
        prompt = f"""
你是一名资深招聘负责人。请根据候选人简历和 JD 输出严格 JSON：
{{
  "score": 0-100 的整数,
  "match_level": "strong|medium|weak",
  "reasons": ["理由1", "理由2", "理由3"],
  "matched_keywords": ["关键词"],
  "missing_keywords": ["关键词"]
}}

候选人简历 JSON：
{candidate.model_dump_json(indent=2, exclude_none=True)}

JD：
{jd_text}

只返回 JSON，不要额外说明。
""".strip()
        sampled = await sample_text(prompt, ctx, max_tokens=1200)
        if sampled:
            try:
                return ScreeningResult.model_validate(extract_json_from_text(sampled)).model_dump(mode="json")
            except Exception:
                pass

    return fallback.model_dump(mode="json")

