from __future__ import annotations

import argparse
import asyncio
from typing import Any

import uvicorn
from mcp.server.fastmcp import Context, FastMCP

from config import get_settings
from database import init_db
from tools.calendar_email import schedule_interview as schedule_interview_service
from tools.calendar_email import send_email as send_email_service
from tools.candidate_db import list_candidates as list_candidates_service
from tools.candidate_db import save_candidate as save_candidate_service
from tools.candidate_db import update_candidate_status as update_candidate_status_service
from tools.generators import analyze_resume_gaps as analyze_resume_gaps_service
from tools.generators import draft_offer_letter as draft_offer_letter_service
from tools.generators import generate_candidate_summary as generate_candidate_summary_service
from tools.generators import generate_interview_questions as generate_interview_questions_service
from tools.generators import generate_recruitment_email as generate_recruitment_email_service
from tools.reports import generate_report as generate_report_service
from tools.resume_parser import parse_resume as parse_resume_service
from tools.screening import screen_candidate as screen_candidate_service
from utils.helpers import ensure_runtime_directories, get_logger, log_tool_invocation


settings = get_settings()
logger = get_logger()
mcp = FastMCP(
    settings.app_name,
    instructions=(
        "RecruitMCP 是一个招聘场景专用 MCP Server，提供简历解析、候选人筛选、"
        "招聘流程管理、邮件与日历联动、报表输出，以及候选人画像、面试问题、"
        "Offer 草拟和简历差距分析等工具。"
    ),
)


@mcp.tool()
async def parse_resume(
    file_path: str | None = None,
    base64_content: str | None = None,
    filename: str | None = None,
) -> dict[str, Any]:
    """解析 PDF / DOCX / DOC 简历并返回标准 Candidate JSON.

    支持通过 `file_path` 读取 `./data/` 内文件，或直接传入 `base64_content`。
    输出包含姓名、手机、邮箱、教育、工作经历、技能、期望薪资、当前公司等标准字段。
    """

    log_tool_invocation("parse_resume", {"file_path": file_path, "filename": filename, "base64_content": base64_content})
    return await parse_resume_service(file_path=file_path, base64_content=base64_content, filename=filename)


@mcp.tool()
async def screen_candidate(
    resume_json: dict[str, Any],
    jd_text: str,
    use_sampling: bool = True,
    ctx: Context = None,
) -> dict[str, Any]:
    """根据候选人简历与 JD 进行匹配打分，并返回详细理由。

    默认先走本地匹配逻辑；当客户端支持 sampling 且 `use_sampling=true` 时，
    会进一步生成更自然的评估理由与关键词命中分析。
    """

    log_tool_invocation("screen_candidate", {"resume_json": resume_json, "jd_text": jd_text, "use_sampling": use_sampling})
    return await screen_candidate_service(resume_json=resume_json, jd_text=jd_text, ctx=ctx, use_sampling=use_sampling)


@mcp.tool()
async def save_candidate(
    candidate_data: dict[str, Any],
    require_confirmation: bool = True,
    ctx: Context = None,
) -> dict[str, Any]:
    """保存候选人数据到 SQLite 数据库。

    该工具属于写操作，默认会触发人工确认。若客户端不支持确认交互，
    可显式传入 `require_confirmation=false` 进行程序化调用。
    """

    log_tool_invocation("save_candidate", {"candidate_data": candidate_data, "require_confirmation": require_confirmation})
    return await save_candidate_service(candidate_data=candidate_data, require_confirmation=require_confirmation, ctx=ctx)


@mcp.tool()
async def list_candidates(filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """查询候选人列表，并支持多条件筛选。

    支持按状态、关键词、分数区间、公司、邮箱、技能和时间范围组合过滤，
    返回结构化候选人记录列表。
    """

    log_tool_invocation("list_candidates", {"filters": filters})
    return await list_candidates_service(filters=filters)


@mcp.tool()
async def update_candidate_status(
    candidate_id: int,
    new_status: str,
    notes: str | None = None,
    require_confirmation: bool = True,
    ctx: Context = None,
) -> dict[str, Any]:
    """更新候选人的招聘流程状态。

    可用于推进 `new -> screened -> interviewed -> offered -> hired`
    或将候选人标记为 `rejected`，并附带可选备注。
    """

    log_tool_invocation(
        "update_candidate_status",
        {"candidate_id": candidate_id, "new_status": new_status, "notes": notes, "require_confirmation": require_confirmation},
    )
    return await update_candidate_status_service(
        candidate_id=candidate_id,
        new_status=new_status,
        notes=notes,
        require_confirmation=require_confirmation,
        ctx=ctx,
    )


@mcp.tool()
async def schedule_interview(
    candidate_id: int,
    interview_time: str,
    type: str,
    duration_minutes: int = 60,
    interviewer_name: str | None = None,
    meeting_location: str | None = None,
    timezone: str | None = None,
    require_confirmation: bool = True,
    ctx: Context = None,
) -> dict[str, Any]:
    """创建面试日历事件，并同时发送邀请邮件。

    优先使用 Google Calendar API 和 Gmail API；当外部凭证未配置时，
    会自动退化为本地 `.ics` 邀请文件和邮件预览文件。
    """

    log_tool_invocation(
        "schedule_interview",
        {
            "candidate_id": candidate_id,
            "interview_time": interview_time,
            "type": type,
            "duration_minutes": duration_minutes,
            "interviewer_name": interviewer_name,
            "meeting_location": meeting_location,
            "timezone": timezone,
            "require_confirmation": require_confirmation,
        },
    )
    return await schedule_interview_service(
        candidate_id=candidate_id,
        interview_time=interview_time,
        type=type,
        duration_minutes=duration_minutes,
        interviewer_name=interviewer_name,
        meeting_location=meeting_location,
        timezone=timezone,
        require_confirmation=require_confirmation,
        ctx=ctx,
    )


@mcp.tool()
async def send_email(
    to: str,
    template_name: str,
    variables: dict[str, Any],
    subject: str | None = None,
    require_confirmation: bool = True,
    ctx: Context = None,
) -> dict[str, Any]:
    """发送招聘邮件，支持 Jinja2 模板渲染与 Gmail API 集成。

    模板支持 `invite`、`reject`、`followup`、`offer` 四类。
    若 Gmail API 不可用，会在 `./data/generated/emails/` 下生成 HTML 预览。
    """

    log_tool_invocation(
        "send_email",
        {
            "to": to,
            "template_name": template_name,
            "variables": variables,
            "subject": subject,
            "require_confirmation": require_confirmation,
        },
    )
    return await send_email_service(
        to=to,
        template_name=template_name,
        variables=variables,
        subject=subject,
        require_confirmation=require_confirmation,
        ctx=ctx,
    )


@mcp.tool()
async def generate_report(
    stage: str | None = None,
    date_range: dict[str, str] | None = None,
    include_base64: bool = False,
) -> dict[str, Any]:
    """生成招聘报表，输出 Excel 和 PDF 两种格式。

    可按阶段和日期范围导出，默认生成到 `./data/generated/reports/`，
    并返回路径；如需要，也可附带 Base64 内容。
    """

    log_tool_invocation("generate_report", {"stage": stage, "date_range": date_range, "include_base64": include_base64})
    return await generate_report_service(stage=stage, date_range=date_range, include_base64=include_base64)


@mcp.tool()
async def generate_interview_questions(
    resume_json: dict[str, Any],
    jd_text: str,
    num_questions: int = 8,
    use_sampling: bool = True,
    ctx: Context = None,
) -> list[dict[str, Any]]:
    """根据候选人简历与 JD 生成针对性面试问题。

    输出的问题会覆盖经验深挖、能力缺口、项目 ownership、业务判断等维度，
    每条都包含提问动机 `rationale`。
    """

    log_tool_invocation(
        "generate_interview_questions",
        {"resume_json": resume_json, "jd_text": jd_text, "num_questions": num_questions, "use_sampling": use_sampling},
    )
    return await generate_interview_questions_service(
        resume_json=resume_json,
        jd_text=jd_text,
        num_questions=num_questions,
        ctx=ctx,
        use_sampling=use_sampling,
    )


@mcp.tool()
async def generate_candidate_summary(
    resume_json: dict[str, Any],
    use_sampling: bool = True,
    ctx: Context = None,
) -> str:
    """生成专业候选人画像/总结报告（Markdown）。

    结果适合招聘团队内部流转，默认包含基本概览、职业亮点、代表经历、
    风险点和推荐沟通策略。
    """

    log_tool_invocation("generate_candidate_summary", {"resume_json": resume_json, "use_sampling": use_sampling})
    return await generate_candidate_summary_service(resume_json=resume_json, ctx=ctx, use_sampling=use_sampling)


@mcp.tool()
async def draft_offer_letter(
    candidate_id: int,
    offer_details: dict[str, Any],
    save_to_file: bool = False,
    require_confirmation: bool = True,
    use_sampling: bool = True,
    ctx: Context = None,
) -> dict[str, Any]:
    """根据候选人档案和录用信息草拟 Offer Letter。

    默认直接返回正文；如 `save_to_file=true`，则会将草稿写入
    `./data/generated/offers/`，并在写入前支持人工确认。
    """

    log_tool_invocation(
        "draft_offer_letter",
        {
            "candidate_id": candidate_id,
            "offer_details": offer_details,
            "save_to_file": save_to_file,
            "require_confirmation": require_confirmation,
            "use_sampling": use_sampling,
        },
    )
    return await draft_offer_letter_service(
        candidate_id=candidate_id,
        offer_details=offer_details,
        save_to_file=save_to_file,
        require_confirmation=require_confirmation,
        ctx=ctx,
        use_sampling=use_sampling,
    )


@mcp.tool()
async def generate_recruitment_email(
    candidate_id: int,
    email_type: str,
    use_sampling: bool = True,
    ctx: Context = None,
) -> dict[str, Any]:
    """生成个性化招聘邮件草稿。

    支持 `invite`、`followup`、`reject`、`offer` 四类邮件，
    返回邮件标题和正文，便于人工审阅或继续调用 `send_email`。
    """

    log_tool_invocation(
        "generate_recruitment_email",
        {"candidate_id": candidate_id, "email_type": email_type, "use_sampling": use_sampling},
    )
    return await generate_recruitment_email_service(
        candidate_id=candidate_id,
        email_type=email_type,
        ctx=ctx,
        use_sampling=use_sampling,
    )


@mcp.tool()
async def analyze_resume_gaps(
    resume_json: dict[str, Any],
    jd_text: str,
    use_sampling: bool = True,
    ctx: Context = None,
) -> dict[str, Any]:
    """分析简历与 JD 的差距，并返回可执行的改进建议。

    输出整体差距等级、已匹配优势、主要缺口、改进建议和下一步动作，
    适合用于候选人反馈或简历优化指导。
    """

    log_tool_invocation(
        "analyze_resume_gaps",
        {"resume_json": resume_json, "jd_text": jd_text, "use_sampling": use_sampling},
    )
    return await analyze_resume_gaps_service(resume_json=resume_json, jd_text=jd_text, ctx=ctx, use_sampling=use_sampling)


async def bootstrap() -> None:
    """Prepare directories and initialize the database."""

    ensure_runtime_directories()
    await init_db()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="RecruitMCP server runner")
    parser.add_argument("--transport", choices=["stdio", "sse"], default=settings.default_transport)
    parser.add_argument("--host", default=settings.sse_host)
    parser.add_argument("--port", type=int, default=settings.sse_port)
    return parser.parse_args()


def main() -> None:
    """Run the RecruitMCP server in stdio or SSE mode."""

    args = parse_args()
    asyncio.run(bootstrap())
    if args.transport == "stdio":
        logger.info("Starting RecruitMCP with stdio transport")
        mcp.run()
        return

    logger.info("Starting RecruitMCP with SSE transport on %s:%s", args.host, args.port)
    uvicorn.run(app, host=args.host, port=args.port)


app = mcp.sse_app()


if __name__ == "__main__":
    main()
