from __future__ import annotations

import asyncio
import base64
from datetime import timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any

from dateutil.parser import isoparse
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from google_auth_oauthlib.flow import InstalledAppFlow
from jinja2 import Environment, FileSystemLoader, select_autoescape

from config import get_settings
from models.candidate import EmailSendResult, InterviewScheduleResult
from tools.candidate_db import get_candidate_by_id
from utils.helpers import (
    confirm_write_action,
    ensure_runtime_directories,
    ensure_under_data_dir,
    html_to_text,
    safe_output_path,
)


settings = get_settings()

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.send"]
CALENDAR_SCOPES = ["https://www.googleapis.com/auth/calendar.events"]

EMAIL_SUBJECTS = {
    "invite": "{{ company_name or '招聘团队' }}面试邀约 - {{ position_title or position or '目标岗位' }}",
    "reject": "{{ company_name or '招聘团队' }}招聘结果通知",
    "followup": "{{ company_name or '招聘团队' }}候选人进展跟进",
    "offer": "{{ company_name or '招聘团队' }}录用通知 - {{ position_title or position or '目标岗位' }}",
}


def _template_environment() -> Environment:
    ensure_runtime_directories()
    return Environment(
        loader=FileSystemLoader(str(settings.email_template_dir)),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )


def render_email_template(template_name: str, variables: dict[str, Any]) -> tuple[str, str, str]:
    """Render a Jinja2 HTML template and return subject, HTML, and plain text."""

    environment = _template_environment()
    template = environment.get_template(f"{template_name}.html")
    html_body = template.render(**variables)
    subject_template = environment.from_string(EMAIL_SUBJECTS.get(template_name, "{{ subject or 'RecruitMCP 通知' }}"))
    subject = (variables.get("subject") or subject_template.render(**variables)).strip()
    return subject, html_body, html_to_text(html_body)


def _load_google_credentials_sync(scopes: list[str]) -> Credentials:
    token_path = ensure_under_data_dir(settings.google_token_file)
    credentials_path = ensure_under_data_dir(settings.google_credentials_file)
    creds: Credentials | None = None

    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), scopes)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    else:
        if not credentials_path.exists():
            raise FileNotFoundError(
                f"Google OAuth credentials file not found: {credentials_path}. "
                "Place the client secret JSON in the configured data/oauth directory."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), scopes=scopes)
        creds = flow.run_local_server(port=0)

    token_path.write_text(creds.to_json(), encoding="utf-8")
    return creds


def _build_google_service_sync(api_name: str, version: str, scopes: list[str]):
    creds = _load_google_credentials_sync(scopes)
    return build(api_name, version, credentials=creds, cache_discovery=False)


def _send_gmail_message_sync(to: str, subject: str, plain_text: str, html_body: str) -> dict[str, Any]:
    sender = settings.gmail_sender or "me"
    message = MIMEMultipart("alternative")
    message["To"] = to
    message["Subject"] = subject
    if settings.gmail_sender:
        message["From"] = settings.gmail_sender

    message.attach(MIMEText(plain_text, "plain", "utf-8"))
    message.attach(MIMEText(html_body, "html", "utf-8"))
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode("utf-8")

    service = _build_google_service_sync("gmail", "v1", GMAIL_SCOPES)
    return service.users().messages().send(userId=sender, body={"raw": raw}).execute()


def _create_calendar_event_sync(
    candidate_name: str,
    candidate_email: str | None,
    interview_time: str,
    interview_type: str,
    duration_minutes: int,
    interviewer_name: str | None,
    meeting_location: str | None,
    timezone: str,
) -> dict[str, Any]:
    start_time = isoparse(interview_time)
    end_time = start_time + timedelta(minutes=duration_minutes)
    description = (
        f"候选人：{candidate_name}\n"
        f"面试形式：{interview_type}\n"
        f"面试官：{interviewer_name or '待补充'}\n"
        f"地点/方式：{meeting_location or '线上会议链接将在创建后附上'}"
    )

    event_body: dict[str, Any] = {
        "summary": f"Interview - {candidate_name}",
        "description": description,
        "start": {"dateTime": start_time.isoformat(), "timeZone": timezone},
        "end": {"dateTime": end_time.isoformat(), "timeZone": timezone},
        "attendees": [{"email": candidate_email}] if candidate_email else [],
        "location": meeting_location if interview_type == "onsite" and meeting_location else None,
    }
    event_body = {key: value for key, value in event_body.items() if value is not None}

    if interview_type != "onsite":
        event_body["conferenceData"] = {
            "createRequest": {
                "requestId": f"recruitmcp-{candidate_name}-{int(start_time.timestamp())}",
                "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }
        }

    service = _build_google_service_sync("calendar", "v3", CALENDAR_SCOPES)
    created = (
        service.events()
        .insert(
            calendarId=settings.google_calendar_id,
            body=event_body,
            conferenceDataVersion=1 if interview_type != "onsite" else 0,
            sendUpdates="all" if candidate_email else "none",
        )
        .execute()
    )
    return created


def _create_ics_file(
    candidate_name: str,
    interview_time: str,
    duration_minutes: int,
    interview_type: str,
    meeting_location: str | None,
) -> Path:
    start_time = isoparse(interview_time)
    end_time = start_time + timedelta(minutes=duration_minutes)
    path = safe_output_path(settings.emails_dir, f"invite_{candidate_name}", ".ics")
    ics_content = f"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//RecruitMCP//Interview//EN
BEGIN:VEVENT
UID:{candidate_name}-{int(start_time.timestamp())}@recruitmcp.local
DTSTAMP:{start_time.strftime("%Y%m%dT%H%M%S")}
DTSTART:{start_time.strftime("%Y%m%dT%H%M%S")}
DTEND:{end_time.strftime("%Y%m%dT%H%M%S")}
SUMMARY:Interview - {candidate_name}
DESCRIPTION:Interview Type: {interview_type}
LOCATION:{meeting_location or "TBD"}
END:VEVENT
END:VCALENDAR
"""
    path.write_text(ics_content, encoding="utf-8")
    return path


async def send_email(
    to: str,
    template_name: str,
    variables: dict[str, Any],
    subject: str | None = None,
    require_confirmation: bool = True,
    ctx: Any = None,
) -> dict:
    """Send recruitment email via Gmail API, or save a preview when Gmail is not configured."""

    approved, reason = await confirm_write_action(
        ctx,
        action_name="发送招聘邮件",
        details=f"to={to}, template={template_name}",
        require_confirmation=require_confirmation,
    )
    if not approved:
        return EmailSendResult(
            success=False,
            status="cancelled",
            to=to,
            subject=subject or "",
            confirmation_required=require_confirmation,
            message_id=None,
            preview_file=None,
        ).model_dump(mode="json")

    merged_variables = {**variables}
    if subject:
        merged_variables["subject"] = subject
    rendered_subject, html_body, plain_text = render_email_template(template_name, merged_variables)

    try:
        gmail_response = await asyncio.to_thread(_send_gmail_message_sync, to, rendered_subject, plain_text, html_body)
        return EmailSendResult(
            success=True,
            status="sent",
            to=to,
            subject=rendered_subject,
            message_id=gmail_response.get("id"),
            preview_file=None,
            confirmation_required=False,
        ).model_dump(mode="json")
    except (FileNotFoundError, HttpError, OSError):
        preview_path = safe_output_path(settings.emails_dir, f"{template_name}_{to}", ".html")
        preview_path.write_text(html_body, encoding="utf-8")
        return EmailSendResult(
            success=True,
            status="preview_only",
            to=to,
            subject=rendered_subject,
            preview_file=str(preview_path),
            confirmation_required=False,
        ).model_dump(mode="json")


async def schedule_interview(
    candidate_id: int,
    interview_time: str,
    type: str,
    duration_minutes: int = 60,
    interviewer_name: str | None = None,
    meeting_location: str | None = None,
    timezone: str | None = None,
    require_confirmation: bool = True,
    ctx: Any = None,
) -> dict:
    """Create a calendar event and send the interview invitation email in one call."""

    approved, reason = await confirm_write_action(
        ctx,
        action_name="创建面试日程并发送邀约",
        details=f"candidate_id={candidate_id}, interview_time={interview_time}, type={type}",
        require_confirmation=require_confirmation,
    )
    if not approved:
        return InterviewScheduleResult(
            success=False,
            candidate_id=candidate_id,
            calendar_status="cancelled",
            email_status=f"cancelled: {reason}",
            invite_file=None,
            confirmation_required=require_confirmation,
        ).model_dump(mode="json")

    candidate = await get_candidate_by_id(candidate_id)
    if candidate is None:
        raise ValueError(f"Candidate `{candidate_id}` not found.")

    tz_value = timezone or settings.timezone
    calendar_event_link = None
    calendar_event_id = None
    calendar_status = "not_created"
    invite_file = None

    try:
        event = await asyncio.to_thread(
            _create_calendar_event_sync,
            candidate.full_name,
            candidate.email,
            interview_time,
            type,
            duration_minutes,
            interviewer_name,
            meeting_location,
            tz_value,
        )
        calendar_event_link = event.get("htmlLink")
        calendar_event_id = event.get("id")
        calendar_status = "created"
    except (FileNotFoundError, HttpError, OSError):
        invite_path = _create_ics_file(candidate.full_name, interview_time, duration_minutes, type, meeting_location)
        invite_file = str(invite_path)
        calendar_status = "preview_only"

    email_status = "skipped"
    if candidate.email:
        email_result = await send_email(
            to=candidate.email,
            template_name="invite",
            variables={
                "candidate_name": candidate.full_name,
                "position_title": candidate.current_title or "目标岗位",
                "company_name": "招聘团队",
                "interview_time": interview_time,
                "interview_type": type,
                "interviewer_name": interviewer_name or "待确认",
                "meeting_location": meeting_location or calendar_event_link or "将另行通知",
                "calendar_event_link": calendar_event_link,
            },
            require_confirmation=False,
            ctx=None,
        )
        email_status = email_result["status"]

    return InterviewScheduleResult(
        success=True,
        candidate_id=candidate_id,
        calendar_event_link=calendar_event_link,
        calendar_event_id=calendar_event_id,
        calendar_status=calendar_status,
        email_status=email_status,
        invite_file=invite_file,
        confirmation_required=False,
    ).model_dump(mode="json")

