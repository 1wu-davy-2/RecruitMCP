from __future__ import annotations

import base64
from datetime import datetime
from typing import Any

import pandas as pd
from dateutil.parser import isoparse
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import select

from config import get_settings
from database import session_scope
from models.candidate import CandidateORM
from utils.helpers import chunk_list, safe_output_path


settings = get_settings()


def _candidate_rows(candidates: list[CandidateORM]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for candidate in candidates:
        rows.append(
            {
                "ID": candidate.id,
                "姓名": candidate.full_name,
                "邮箱": candidate.email or "",
                "电话": candidate.phone or "",
                "当前公司": candidate.current_company or "",
                "当前职位": candidate.current_title or "",
                "技能": ", ".join(candidate.skills or []),
                "状态": candidate.status.value if hasattr(candidate.status, "value") else str(candidate.status),
                "筛选分数": candidate.screening_score or "",
                "匹配等级": candidate.match_level or "",
                "创建时间": candidate.created_at.isoformat() if candidate.created_at else "",
            }
        )
    return rows


def _build_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"总候选人数": 0}
    statuses: dict[str, int] = {}
    for row in rows:
        statuses[row["状态"]] = statuses.get(row["状态"], 0) + 1
    summary: dict[str, Any] = {"总候选人数": len(rows)}
    summary.update({f"状态_{status}": count for status, count in statuses.items()})
    return summary


def _write_excel(rows: list[dict[str, Any]], summary: dict[str, Any], output_path: str) -> None:
    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        pd.DataFrame([summary]).to_excel(writer, index=False, sheet_name="Summary")
        pd.DataFrame(rows).to_excel(writer, index=False, sheet_name="Candidates")


def _write_pdf(rows: list[dict[str, Any]], summary: dict[str, Any], output_path: str) -> None:
    document = SimpleDocTemplate(output_path, pagesize=A4)
    styles = getSampleStyleSheet()
    story = [
        Paragraph("RecruitMCP 招聘报表", styles["Title"]),
        Spacer(1, 12),
        Paragraph(
            " / ".join(f"{key}: {value}" for key, value in summary.items()),
            styles["Normal"],
        ),
        Spacer(1, 12),
    ]
    table_rows = [["ID", "姓名", "状态", "筛选分数", "当前公司", "当前职位"]]
    for row in rows[: min(len(rows), 40)]:
        table_rows.append(
            [
                row["ID"],
                row["姓名"],
                row["状态"],
                row["筛选分数"],
                row["当前公司"],
                row["当前职位"],
            ]
        )
    if len(table_rows) == 1:
        table_rows.append(["-", "暂无数据", "-", "-", "-", "-"])

    for table_chunk in chunk_list(table_rows, 20):
        table = Table(table_chunk, repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#203864")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.whitesmoke, colors.lightgrey]),
                ]
            )
        )
        story.extend([table, Spacer(1, 10)])

    document.build(story)


async def generate_report(
    stage: str | None = None,
    date_range: dict[str, str] | None = None,
    include_base64: bool = False,
) -> dict:
    """Generate Excel and PDF recruitment reports for a workflow stage and date range."""

    start = isoparse(date_range["start"]) if date_range and date_range.get("start") else None
    end = isoparse(date_range["end"]) if date_range and date_range.get("end") else None

    async with session_scope() as session:
        stmt = select(CandidateORM)
        if stage:
            stmt = stmt.where(CandidateORM.status == stage)
        if start:
            stmt = stmt.where(CandidateORM.created_at >= start)
        if end:
            stmt = stmt.where(CandidateORM.created_at <= end)
        result = await session.execute(stmt.order_by(CandidateORM.created_at.desc()))
        candidates = list(result.scalars().all())

    rows = _candidate_rows(candidates[: settings.max_report_rows])
    summary = _build_summary(rows)

    excel_path = safe_output_path(settings.reports_dir, f"report_{stage or 'all'}", ".xlsx")
    pdf_path = safe_output_path(settings.reports_dir, f"report_{stage or 'all'}", ".pdf")
    _write_excel(rows, summary, str(excel_path))
    _write_pdf(rows, summary, str(pdf_path))

    payload = {
        "success": True,
        "generated_at": datetime.now().isoformat(),
        "stage": stage or "all",
        "summary": summary,
        "excel_path": str(excel_path),
        "pdf_path": str(pdf_path),
    }
    if include_base64:
        payload["excel_base64"] = base64.b64encode(excel_path.read_bytes()).decode("utf-8")
        payload["pdf_base64"] = base64.b64encode(pdf_path.read_bytes()).decode("utf-8")
    return payload

