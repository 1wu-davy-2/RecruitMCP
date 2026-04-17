from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import Context

from config import get_settings
from models.candidate import (
    CandidateProfile,
    InterviewQuestion,
    OfferDetails,
    OfferDraft,
    RecruitmentEmailDraft,
    ResumeGapAnalysis,
)
from tools.candidate_db import get_candidate_by_id
from tools.screening import _extract_keywords, _local_screen
from utils.helpers import confirm_write_action, extract_json_from_text, safe_output_path, sample_text


settings = get_settings()


def _profile(resume_json: dict[str, Any] | CandidateProfile) -> CandidateProfile:
    return resume_json if isinstance(resume_json, CandidateProfile) else CandidateProfile.model_validate(resume_json)


def _candidate_overview(profile: CandidateProfile) -> str:
    return (
        f"姓名：{profile.full_name or '未命名'}\n"
        f"当前公司：{profile.current_company or '未提供'}\n"
        f"当前职位：{profile.current_title or '未提供'}\n"
        f"核心技能：{', '.join(profile.skills[:10]) or '未提取到'}\n"
        f"工作经验：{profile.years_of_experience or '未明确'} 年\n"
        f"教育背景：{'; '.join(edu.school for edu in profile.education[:2]) or '未提取到'}"
    )


def _local_interview_questions(profile: CandidateProfile, jd_text: str, num_questions: int) -> list[InterviewQuestion]:
    jd_keywords = _extract_keywords(jd_text)
    resume_text = " ".join(profile.skills) + "\n" + profile.raw_resume_text
    matched = [keyword for keyword in jd_keywords if keyword in resume_text][: max(3, num_questions // 2)]
    missing = [keyword for keyword in jd_keywords if keyword not in resume_text][: max(2, num_questions // 3)]

    questions: list[InterviewQuestion] = []
    for keyword in matched:
        questions.append(
            InterviewQuestion(
                question=f"请结合你在 {profile.current_company or '过往项目'} 的经历，详细讲讲你如何把 `{keyword}` 用在真实业务场景里？",
                rationale=f"JD 明确关注 `{keyword}`，而候选人简历中也体现了相关经验，适合通过案例追问验证深度。",
                focus_area="经验深挖",
            )
        )
    for keyword in missing:
        questions.append(
            InterviewQuestion(
                question=f"这个岗位需要你较快承担 `{keyword}` 相关工作，如果你入职后的前 30-60 天就要接手，你会怎么补齐？",
                rationale=f"JD 提到了 `{keyword}`，但简历中体现不足，适合评估学习能力和迁移能力。",
                focus_area="能力缺口",
            )
        )

    generic_questions = [
        InterviewQuestion(
            question="挑一个你最有代表性的项目，讲讲你承担的角色、关键决策和最终结果。",
            rationale="用于验证候选人叙述的完整度，以及项目 ownership 是否真实。",
            focus_area="项目 ownership",
        ),
        InterviewQuestion(
            question="当业务目标、资源和时间发生冲突时，你通常如何做优先级判断？",
            rationale="用于判断候选人的业务判断力和协同方式。",
            focus_area="优先级管理",
        ),
        InterviewQuestion(
            question="你最近一次面对高压或模糊需求的经历是什么？你是如何拆解并推动落地的？",
            rationale="观察候选人在不确定环境中的推进能力。",
            focus_area="复杂问题解决",
        ),
        InterviewQuestion(
            question="如果加入这个岗位，你认为前三个月最需要先做成的两件事是什么？",
            rationale="判断候选人对岗位的理解深度和上手路径是否清晰。",
            focus_area="岗位理解",
        ),
    ]

    for question in generic_questions:
        if len(questions) >= num_questions:
            break
        questions.append(question)

    return questions[:num_questions]


def _local_candidate_summary(profile: CandidateProfile) -> str:
    experience_headlines = [
        f"- {item.company or '未注明公司'} / {item.title or '未注明职位'}：{item.summary or '简历未展开职责'}"
        for item in profile.work_experience[:3]
    ]
    strengths = [
        f"- 具备 `{skill}` 相关经验。" for skill in profile.skills[:6]
    ] or ["- 技能信息较少，建议结合原始简历进一步确认。"]
    risk_points = []
    if not profile.years_of_experience:
        risk_points.append("- 简历中没有明确经验年限，建议面试时重点核实。")
    if not profile.current_company:
        risk_points.append("- 当前公司未明确，背景可信度需要补充验证。")
    if not profile.education:
        risk_points.append("- 教育背景未提取完整，建议补问学历和专业。")
    if not risk_points:
        risk_points.append("- 关键字段相对完整，可直接进入结构化面试。")

    return f"""# 候选人画像总结

## 基本概览
- 姓名：{profile.full_name or '未命名'}
- 当前公司：{profile.current_company or '未提供'}
- 当前职位：{profile.current_title or '未提供'}
- 工作经验：{profile.years_of_experience or '未明确'} 年
- 核心技能：{', '.join(profile.skills[:10]) or '未提取到'}
- 联系方式：{profile.email or '未提供'} / {profile.phone or '未提供'}

## 职业亮点
{chr(10).join(strengths)}

## 代表经历
{chr(10).join(experience_headlines) if experience_headlines else '- 工作经历较少，建议结合原始简历补充。'}

## 风险与待确认点
{chr(10).join(risk_points)}

## 推荐沟通策略
- 先从最近一段工作经历切入，确认职责边界、业务场景和结果指标。
- 再围绕核心技能做案例追问，避免只停留在关键词命中。
- 若岗位要求较高，建议补充问学习速度、跨团队合作和抗压场景。
"""


def _local_offer_letter(profile: CandidateProfile, offer_details: OfferDetails) -> str:
    benefits = "\n".join(f"- {item}" for item in offer_details.benefits) or "- 按公司标准福利方案执行"
    return f"""# Offer Letter

尊敬的 {profile.full_name or '候选人'}：

感谢你参与 {offer_details.company_name} 的招聘流程。经过综合评估，我们很高兴向你发出以下录用邀请：

## 录用信息
- 公司：{offer_details.company_name}
- 职位：{offer_details.position_title}
- 部门：{offer_details.department or '待入职确认'}
- 汇报对象：{offer_details.reporting_to or '待入职确认'}
- 工作地点：{offer_details.work_location or '待入职确认'}
- 预计入职日期：{offer_details.start_date}

## 薪酬与福利
- 基本薪资：{offer_details.base_salary}
- 试用期：{offer_details.probation_period or '按公司制度执行'}
- 奖金：{offer_details.bonus or '如适用将另行说明'}
- 股权/长期激励：{offer_details.equity or '如适用将另行说明'}
- 福利说明：
{benefits}

## 其他说明
- Offer 有效期：{offer_details.expiration_date or '请于收到后 7 日内回复'}
- 联系人：{offer_details.contact_name or '招聘团队'} {offer_details.contact_title or ''}
- 补充说明：{offer_details.notes or '如有问题，欢迎随时联系招聘团队。'}

如你接受本录用邀请，请在有效期内书面回复确认。我们期待你加入 {offer_details.company_name}。

此致  
敬礼

{offer_details.company_name} 招聘团队
"""


def _local_recruitment_email(profile: CandidateProfile, email_type: str) -> RecruitmentEmailDraft:
    company_name = "招聘团队"
    position_title = profile.current_title or "目标岗位"
    templates = {
        "invite": (
            f"{company_name}面试邀约 - {position_title}",
            f"""你好，{profile.full_name or '候选人'}：

感谢你投递/参与 {position_title} 岗位。结合你的背景，我们希望邀请你进入下一轮沟通。

如果你方便，请回复以下可面试时间段，我们会尽快安排。

祝好，
{company_name}
""",
        ),
        "followup": (
            f"{company_name}招聘流程跟进 - {position_title}",
            f"""你好，{profile.full_name or '候选人'}：

感谢你此前参与沟通。我们正在推进该岗位评估流程，目前进展正常。

如有新的时间安排或补充材料，也欢迎直接回复这封邮件。

祝好，
{company_name}
""",
        ),
        "reject": (
            f"{company_name}招聘结果通知",
            f"""你好，{profile.full_name or '候选人'}：

感谢你参与本次招聘流程。经过综合评估，我们这次将优先推进与当前岗位要求更匹配的候选人。

你的背景中仍有不少亮点，我们会在后续合适机会优先联系你。

谢谢理解，祝你接下来一切顺利。
{company_name}
""",
        ),
        "offer": (
            f"{company_name}录用通知 - {position_title}",
            f"""你好，{profile.full_name or '候选人'}：

很高兴通知你，你已通过本轮评估。我们希望向你发出正式录用邀请。

如果你愿意继续推进，请回复确认，我们会第一时间发送完整 Offer 信息。

祝好，
{company_name}
""",
        ),
    }
    subject, body = templates[email_type]
    return RecruitmentEmailDraft(candidate_id=0, email_type=email_type, subject=subject, body=body)


def _local_gap_analysis(profile: CandidateProfile, jd_text: str) -> ResumeGapAnalysis:
    screening = _local_screen(profile, jd_text)
    matched_strengths = screening.reasons[:2]
    gaps = [f"JD 关注 `{item}`，但简历中未充分体现。" for item in screening.missing_keywords[:6]]
    if not gaps:
        gaps.append("简历与 JD 的硬性关键词重合度较高，主要需要通过面试验证深度。")

    improvement_tips = [
        "把与目标岗位最相关的项目放到简历前半部分，并量化结果。",
        "对 JD 关键词缺失部分补充具体案例，而不是只列技能名。",
        "在最近一段经历中写清业务场景、职责边界和成果指标。",
    ]
    recommended_actions = [
        "优先补充与 JD 强相关的项目描述。",
        "准备面试时对缺口项给出学习路径和迁移案例。",
        "如果是主动投递，建议同步更新求职信或邮件里的岗位匹配说明。",
    ]
    return ResumeGapAnalysis(
        overall_gap_level="low" if screening.score >= 80 else "medium" if screening.score >= 60 else "high",
        matched_strengths=matched_strengths,
        gaps=gaps,
        improvement_tips=improvement_tips,
        recommended_actions=recommended_actions,
    )


async def generate_interview_questions(
    resume_json: dict[str, Any],
    jd_text: str,
    num_questions: int = 8,
    ctx: Context | None = None,
    use_sampling: bool = True,
) -> list[dict]:
    """Generate targeted interview questions tailored to the resume and JD."""

    profile = _profile(resume_json)
    fallback = _local_interview_questions(profile, jd_text, num_questions)
    if use_sampling and ctx is not None:
        prompt = f"""
你是一位专业 HR 面试官。请基于候选人简历和 JD 输出严格 JSON 数组，
每个元素包含 `question`、`rationale`、`focus_area` 三个字段。
要求：
1. 全部使用专业中文。
2. 问题必须具体，能落到业务案例。
3. 总数为 {num_questions} 条。

候选人：
{_candidate_overview(profile)}

JD：
{jd_text}

只返回 JSON。
""".strip()
        sampled = await sample_text(prompt, ctx, max_tokens=1600)
        if sampled:
            try:
                payload = extract_json_from_text(sampled)
                return [InterviewQuestion.model_validate(item).model_dump(mode="json") for item in payload][:num_questions]
            except Exception:
                pass
    return [item.model_dump(mode="json") for item in fallback]


async def generate_candidate_summary(
    resume_json: dict[str, Any],
    ctx: Context | None = None,
    use_sampling: bool = True,
) -> str:
    """Generate a polished markdown summary for the candidate profile."""

    profile = _profile(resume_json)
    fallback = _local_candidate_summary(profile)
    if use_sampling and ctx is not None:
        prompt = f"""
请将以下候选人信息整理成一份专业中文 Markdown 候选人画像报告。
要求：
1. 包含 基本概览 / 职业亮点 / 代表经历 / 风险与待确认点 / 推荐沟通策略。
2. 语言克制、专业、适合招聘团队内部流转。
3. 只返回 Markdown。

候选人信息：
{_candidate_overview(profile)}

工作经历：
{profile.model_dump_json(indent=2, exclude_none=True)}
""".strip()
        sampled = await sample_text(prompt, ctx, max_tokens=1800)
        if sampled:
            return sampled.strip()
    return fallback


async def draft_offer_letter(
    candidate_id: int,
    offer_details: dict[str, Any],
    save_to_file: bool = False,
    require_confirmation: bool = True,
    ctx: Context | None = None,
    use_sampling: bool = True,
) -> dict:
    """Draft an offer letter using the stored candidate profile and offer details."""

    candidate = await get_candidate_by_id(candidate_id)
    if candidate is None:
        raise ValueError(f"Candidate `{candidate_id}` not found.")

    profile = CandidateProfile.model_validate(candidate.resume_json or {"full_name": candidate.full_name})
    details = OfferDetails.model_validate(offer_details)
    content = _local_offer_letter(profile, details)

    if use_sampling and ctx is not None:
        prompt = f"""
请基于以下 offer 信息，输出一封专业中文 Offer Letter，风格正式但不生硬。
保留结构化标题，便于 HR 内部审批。

候选人：
{_candidate_overview(profile)}

Offer 详情：
{details.model_dump_json(indent=2, exclude_none=True)}

只返回正文。
""".strip()
        sampled = await sample_text(prompt, ctx, max_tokens=2000)
        if sampled:
            content = sampled.strip()

    file_path = None
    if save_to_file:
        approved, reason = await confirm_write_action(
            ctx,
            action_name="保存 Offer 草稿到文件",
            details=f"candidate_id={candidate_id}, company={details.company_name}, position={details.position_title}",
            require_confirmation=require_confirmation,
        )
        if not approved:
            return OfferDraft(
                candidate_id=candidate_id,
                content=content,
                file_path=None,
                confirmation_required=require_confirmation,
            ).model_dump(mode="json") | {"message": f"未保存文件：{reason}"}

        output_path = safe_output_path(settings.offers_dir, f"offer_{profile.full_name or candidate_id}", ".md")
        output_path.write_text(content, encoding="utf-8")
        file_path = str(output_path)

    return OfferDraft(
        candidate_id=candidate_id,
        content=content,
        file_path=file_path,
        confirmation_required=False,
    ).model_dump(mode="json")


async def generate_recruitment_email(
    candidate_id: int,
    email_type: str,
    ctx: Context | None = None,
    use_sampling: bool = True,
) -> dict:
    """Generate a personalized recruitment email draft for invite, followup, reject, or offer."""

    candidate = await get_candidate_by_id(candidate_id)
    if candidate is None:
        raise ValueError(f"Candidate `{candidate_id}` not found.")

    profile = CandidateProfile.model_validate(candidate.resume_json or {"full_name": candidate.full_name})
    fallback = _local_recruitment_email(profile, email_type)
    fallback.candidate_id = candidate_id

    if use_sampling and ctx is not None:
        prompt = f"""
请为招聘场景生成一封专业中文邮件，只返回 JSON：
{{
  "subject": "邮件标题",
  "body": "邮件正文"
}}

邮件类型：{email_type}
候选人信息：
{_candidate_overview(profile)}

要求：
1. 语气专业、克制、礼貌。
2. 根据邮件类型调整语气。
3. 不要过度模板化。
""".strip()
        sampled = await sample_text(prompt, ctx, max_tokens=1200)
        if sampled:
            try:
                payload = extract_json_from_text(sampled)
                return RecruitmentEmailDraft(
                    candidate_id=candidate_id,
                    email_type=email_type,
                    subject=payload["subject"],
                    body=payload["body"],
                ).model_dump(mode="json")
            except Exception:
                pass

    return fallback.model_dump(mode="json")


async def analyze_resume_gaps(
    resume_json: dict[str, Any],
    jd_text: str,
    ctx: Context | None = None,
    use_sampling: bool = True,
) -> dict:
    """Analyze the gap between a resume and JD and return actionable improvement suggestions."""

    profile = _profile(resume_json)
    fallback = _local_gap_analysis(profile, jd_text)
    if use_sampling and ctx is not None:
        prompt = f"""
你是一位资深招聘顾问。请基于候选人简历和 JD 输出严格 JSON：
{{
  "overall_gap_level": "low|medium|high",
  "matched_strengths": ["..."],
  "gaps": ["..."],
  "improvement_tips": ["..."],
  "recommended_actions": ["..."]
}}

候选人：
{profile.model_dump_json(indent=2, exclude_none=True)}

JD：
{jd_text}

只返回 JSON。
""".strip()
        sampled = await sample_text(prompt, ctx, max_tokens=1500)
        if sampled:
            try:
                return ResumeGapAnalysis.model_validate(extract_json_from_text(sampled)).model_dump(mode="json")
            except Exception:
                pass

    return fallback.model_dump(mode="json")

