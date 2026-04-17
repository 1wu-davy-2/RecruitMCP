from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from html import unescape
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import httpx
from mcp.server.fastmcp import Context
from mcp.types import SamplingMessage, TextContent
from pydantic import BaseModel, Field

from config import get_settings


settings = get_settings()
LOGGER_NAME = "recruitmcp"


class WriteConfirmation(BaseModel):
    approve: bool = Field(description="是否批准执行这次写操作。")
    reason: str | None = Field(default=None, description="可选备注，用于记录审批原因。")


def ensure_runtime_directories() -> None:
    """Create the runtime directories used by the application."""

    for directory in [
        settings.data_dir,
        settings.generated_dir,
        settings.reports_dir,
        settings.offers_dir,
        settings.emails_dir,
        settings.resumes_dir,
        settings.email_template_dir,
        settings.logs_dir,
        settings.oauth_dir,
    ]:
        directory.mkdir(parents=True, exist_ok=True)


def get_logger() -> logging.Logger:
    """Return the application logger and configure it on first use."""

    logger = logging.getLogger(LOGGER_NAME)
    if logger.handlers:
        return logger

    ensure_runtime_directories()
    logger.setLevel(settings.log_level.upper())
    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    file_handler = RotatingFileHandler(
        settings.logs_dir / "recruitmcp.log",
        maxBytes=2 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.propagate = False
    return logger


def serialize_for_log(payload: Any) -> Any:
    """Convert payloads into compact, JSON-serializable values."""

    if isinstance(payload, BaseModel):
        return payload.model_dump()
    if isinstance(payload, Path):
        return str(payload)
    if isinstance(payload, dict):
        serialized: dict[str, Any] = {}
        for key, value in payload.items():
            if key == "base64_content" and isinstance(value, str):
                serialized[key] = f"<base64:{len(value)} chars>"
            else:
                serialized[key] = serialize_for_log(value)
        return serialized
    if isinstance(payload, (list, tuple, set)):
        return [serialize_for_log(item) for item in payload]
    if isinstance(payload, datetime):
        return payload.isoformat()
    return payload


def log_tool_invocation(tool_name: str, params: dict[str, Any]) -> None:
    """Write a structured log entry for every tool invocation."""

    logger = get_logger()
    safe_params = serialize_for_log(params)
    logger.info("tool=%s params=%s", tool_name, json.dumps(safe_params, ensure_ascii=False))


def ensure_under_data_dir(path_value: str | Path, must_exist: bool = False) -> Path:
    """Ensure a path stays within `./data` for safe file operations."""

    ensure_runtime_directories()
    candidate = Path(path_value)
    if not candidate.is_absolute():
        candidate = settings.data_dir / candidate
    resolved = candidate.resolve()
    data_root = settings.data_dir.resolve()
    if data_root not in [resolved, *resolved.parents]:
        raise ValueError(f"Path must stay within the data directory: {resolved}")
    if must_exist and not resolved.exists():
        raise FileNotFoundError(f"File does not exist: {resolved}")
    return resolved


def safe_output_path(directory: Path, stem: str, suffix: str) -> Path:
    """Build a timestamped output path inside the specified directory."""

    ensure_runtime_directories()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    clean_stem = slugify_filename(stem) or "output"
    return ensure_under_data_dir(directory / f"{clean_stem}_{timestamp}{suffix}")


def slugify_filename(value: str) -> str:
    """Create a filesystem-friendly stem from arbitrary text."""

    return re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")


def normalize_whitespace(text: str) -> str:
    """Normalize mixed whitespace and remove excessive blank lines."""

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def html_to_text(html: str) -> str:
    """Very small HTML-to-text helper for preview output."""

    text = re.sub(r"<\s*br\s*/?\s*>", "\n", html, flags=re.I)
    text = re.sub(r"</p\s*>", "\n\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return normalize_whitespace(unescape(text))


def extract_json_from_text(text: str) -> Any:
    """Extract a JSON object or array from LLM text output."""

    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?", "", cleaned).strip()
        cleaned = re.sub(r"```$", "", cleaned).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"(\{.*\}|\[.*\])", cleaned, re.S)
        if not match:
            raise
        return json.loads(match.group(1))


async def confirm_write_action(
    ctx: Context | None,
    action_name: str,
    details: str,
    require_confirmation: bool = True,
) -> tuple[bool, str]:
    """Ask the MCP client for human confirmation before a write operation."""

    if not require_confirmation:
        return True, "confirmation bypassed"
    if ctx is None or not hasattr(ctx, "elicit"):
        return False, "client does not support interactive confirmation"

    result = await ctx.elicit(
        message=f"请确认是否执行写操作：{action_name}\n\n{details}",
        schema=WriteConfirmation,
    )
    if result.action != "accept" or result.data is None:
        return False, "confirmation cancelled"
    if not result.data.approve:
        return False, result.data.reason or "user rejected the request"
    return True, result.data.reason or "approved"


async def sample_text(prompt: str, ctx: Context | None, max_tokens: int = 1400) -> str | None:
    """Use MCP sampling when the connected client supports it."""

    if settings.enable_sampling_generation and ctx is not None and hasattr(ctx, "session") and ctx.session is not None:
        result = await ctx.session.create_message(
            messages=[
                SamplingMessage(
                    role="user",
                    content=TextContent(type="text", text=prompt),
                )
            ],
            max_tokens=max_tokens,
        )
        if getattr(result.content, "type", None) == "text":
            return result.content.text
        return str(result.content)

    if settings.anthropic_api_key:
        async with httpx.AsyncClient(base_url=settings.anthropic_base_url.rstrip("/"), timeout=60.0) as client:
            response = await client.post(
                "/v1/messages",
                headers={
                    "x-api-key": settings.anthropic_api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": settings.anthropic_model,
                    "max_tokens": max_tokens,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            response.raise_for_status()
            payload = response.json()
            parts = payload.get("content", [])
            texts = [part.get("text", "") for part in parts if part.get("type") == "text"]
            return "\n".join(texts).strip() or None

    return None


def chunk_list(items: list[Any], size: int) -> list[list[Any]]:
    """Split a list into evenly sized chunks."""

    return [items[index : index + size] for index in range(0, len(items), size)]
