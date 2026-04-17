from __future__ import annotations

import base64
import io
import re
import shutil
import subprocess
from pathlib import Path
from typing import Iterable

import fitz
import pdfplumber
from docx import Document

from config import get_settings
from models.candidate import CandidateProfile, EducationItem, ExperienceItem
from utils.helpers import ensure_under_data_dir, normalize_whitespace


settings = get_settings()

EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_PATTERN = re.compile(
    r"(?:(?:\+?86[- ]?)?1[3-9]\d{9})|(?:\+?\d[\d ()-]{7,}\d)"
)
SALARY_PATTERN = re.compile(r"(?:期望薪资|薪资期望|Expected Salary|Salary)\s*[:：]?\s*([^\n，。,；;]{2,30})", re.I)
LOCATION_PATTERN = re.compile(r"(?:现居住地|所在地|居住地|Location)\s*[:：]?\s*([^\n，。,；;]{2,40})", re.I)
YEARS_PATTERN = re.compile(r"(\d+(?:\.\d+)?)\s*年")

SECTION_ALIASES = {
    "summary": ["个人简介", "职业概述", "summary", "profile", "professional summary", "自我评价"],
    "experience": ["工作经历", "工作经验", "experience", "professional experience", "employment history", "实习经历"],
    "education": ["教育背景", "教育经历", "education", "学历背景", "academic background"],
    "skills": ["技能", "技能清单", "核心技能", "skills", "technical skills", "专业技能"],
    "certifications": ["证书", "认证", "certifications", "licenses"],
    "languages": ["语言能力", "语言", "languages"],
}

KNOWN_SKILLS = [
    "Python", "Java", "Golang", "C++", "JavaScript", "TypeScript", "SQL", "MySQL", "PostgreSQL", "Redis",
    "MongoDB", "Elasticsearch", "Docker", "Kubernetes", "AWS", "Azure", "GCP", "Linux", "Git", "CI/CD",
    "FastAPI", "Django", "Flask", "Spring Boot", "React", "Vue", "Angular", "Node.js", "TensorFlow", "PyTorch",
    "Pandas", "Spark", "Hadoop", "Airflow", "Figma", "Excel", "Power BI", "Tableau", "产品设计", "项目管理",
    "招聘", "人才映射", "猎头", "校园招聘", "薪酬谈判", "组织发展", "数据分析", "英语", "普通话", "日语",
]


def _decode_base64_content(base64_content: str) -> bytes:
    return base64.b64decode(base64_content)


def _detect_extension(filename: str | None, content: bytes) -> str:
    if filename and "." in filename:
        return Path(filename).suffix.lower()
    if content.startswith(b"%PDF"):
        return ".pdf"
    if content.startswith(b"PK"):
        return ".docx"
    return ".txt"


def _read_pdf_from_bytes(content: bytes) -> str:
    text_parts: list[str] = []
    pdf = fitz.open(stream=content, filetype="pdf")
    for page in pdf:
        text_parts.append(page.get_text("text"))
    text = "\n".join(text_parts)
    if text.strip():
        return text
    with pdfplumber.open(io.BytesIO(content)) as plumber_pdf:
        return "\n".join(page.extract_text() or "" for page in plumber_pdf.pages)


def _read_docx_from_bytes(content: bytes) -> str:
    document = Document(io.BytesIO(content))
    lines = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]
    return "\n".join(lines)


def _read_doc_from_path(path: Path) -> str:
    antiword = shutil.which("antiword")
    if antiword:
        result = subprocess.run([antiword, str(path)], capture_output=True, text=True, check=False)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout
    raise RuntimeError("Legacy .doc parsing requires `antiword` to be installed and available in PATH.")


def _extract_text_from_path(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _read_pdf_from_bytes(path.read_bytes())
    if suffix == ".docx":
        return _read_docx_from_bytes(path.read_bytes())
    if suffix == ".doc":
        return _read_doc_from_path(path)
    if suffix in {".txt", ".md"}:
        return path.read_text(encoding="utf-8")
    raise ValueError(f"Unsupported resume format: {suffix}")


def _extract_text(file_path: str | None, base64_content: str | None, filename: str | None) -> tuple[str, str | None]:
    if not file_path and not base64_content:
        raise ValueError("Either `file_path` or `base64_content` must be provided.")

    if file_path:
        safe_path = ensure_under_data_dir(file_path, must_exist=True)
        return _extract_text_from_path(safe_path), safe_path.name

    content = _decode_base64_content(base64_content or "")
    suffix = _detect_extension(filename, content)
    if suffix == ".pdf":
        return _read_pdf_from_bytes(content), filename or "resume.pdf"
    if suffix == ".docx":
        return _read_docx_from_bytes(content), filename or "resume.docx"
    if suffix == ".doc":
        temp_path = ensure_under_data_dir(settings.generated_dir / "temp_resume.doc")
        temp_path.write_bytes(content)
        try:
            return _read_doc_from_path(temp_path), filename or "resume.doc"
        finally:
            temp_path.unlink(missing_ok=True)
    return content.decode("utf-8", errors="ignore"), filename or "resume.txt"


def _clean_lines(text: str) -> list[str]:
    return [line.strip(" -*•\t") for line in normalize_whitespace(text).splitlines() if line.strip()]


def _is_probable_name(line: str) -> bool:
    if len(line) > 40:
        return False
    if EMAIL_PATTERN.search(line) or PHONE_PATTERN.search(line):
        return False
    if re.search(r"(简历|resume|curriculum vitae|应聘|候选人)", line, re.I):
        return False
    if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", line):
        return True
    if re.fullmatch(r"[A-Z][A-Za-z'.-]+(?: [A-Z][A-Za-z'.-]+){0,3}", line):
        return True
    return False


def _extract_name(lines: list[str]) -> str:
    for line in lines[:8]:
        if _is_probable_name(line):
            return line
    return lines[0] if lines else ""


def _extract_section_map(lines: list[str]) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {key: [] for key in SECTION_ALIASES}
    current_section: str | None = None

    for line in lines:
        normalized = re.sub(r"[\s:：\-_/]+", "", line.lower())
        matched_section = None
        for section, aliases in SECTION_ALIASES.items():
            for alias in aliases:
                alias_normalized = re.sub(r"[\s:：\-_/]+", "", alias.lower())
                if normalized == alias_normalized or (
                    alias_normalized in normalized and len(normalized) <= max(len(alias_normalized) + 5, 20)
                ):
                    matched_section = section
                    break
            if matched_section:
                break

        if matched_section:
            current_section = matched_section
            continue

        if current_section:
            sections[current_section].append(line)

    return sections


def _split_blocks(lines: Iterable[str]) -> list[list[str]]:
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if not line.strip():
            if current:
                blocks.append(current)
                current = []
            continue
        current.append(line)
    if current:
        blocks.append(current)
    return blocks


def _parse_experience(lines: list[str]) -> list[ExperienceItem]:
    if not lines:
        return []

    text = "\n".join(lines)
    raw_blocks = re.split(r"\n(?=(?:20\d{2}|19\d{2}|[A-Za-z]{3,9}\s+\d{4}|[\u4e00-\u9fff]{2,20}\s*[|｜-]))", text)
    blocks = [block.strip().splitlines() for block in raw_blocks if block.strip()]
    parsed: list[ExperienceItem] = []

    for block in blocks[:8]:
        cleaned = [line.strip(" -*•\t") for line in block if line.strip()]
        if not cleaned:
            continue
        head = cleaned[0]
        second = cleaned[1] if len(cleaned) > 1 else ""
        date_match = re.search(
            r"((?:19|20)\d{2}[./-]?(?:0?[1-9]|1[0-2])?.{0,6}?(?:至今|Present|Now|(?:19|20)\d{2}[./-]?(?:0?[1-9]|1[0-2])?))",
            " ".join(cleaned[:2]),
            re.I,
        )
        company = ""
        title = ""
        if any(token in head for token in ["公司", "有限公司", "Inc", "Ltd", "Corp", "Technology", "科技", "集团"]):
            company = head
            title = second
        elif "|" in head or "｜" in head or " - " in head:
            parts = re.split(r"\s*[|｜-]\s*", head)
            company = parts[0]
            title = parts[1] if len(parts) > 1 else second
        else:
            title = head
            company = second

        responsibilities = [line for line in cleaned[2:] if len(line) > 6][:6]
        parsed.append(
            ExperienceItem(
                company=company,
                title=title,
                start_date=date_match.group(1).split("至")[0].split("Present")[0].strip() if date_match else None,
                end_date="至今" if date_match and ("至今" in date_match.group(1) or "Present" in date_match.group(1)) else None,
                responsibilities=responsibilities,
                achievements=responsibilities[:3],
                summary="；".join(responsibilities[:3]) if responsibilities else " ".join(cleaned[:3]),
            )
        )
    return parsed


def _parse_education(lines: list[str]) -> list[EducationItem]:
    if not lines:
        return []

    text = "\n".join(lines)
    raw_blocks = re.split(r"\n(?=(?:19|20)\d{2}|[\u4e00-\u9fffA-Za-z].{0,20}(?:大学|学院|University|College))", text)
    blocks = [block.strip().splitlines() for block in raw_blocks if block.strip()]
    parsed: list[EducationItem] = []

    for block in blocks[:6]:
        cleaned = [line.strip(" -*•\t") for line in block if line.strip()]
        if not cleaned:
            continue
        school = next((line for line in cleaned if re.search(r"(大学|学院|University|College|School)", line, re.I)), cleaned[0])
        degree = next((line for line in cleaned if re.search(r"(本科|硕士|博士|MBA|Bachelor|Master|PhD)", line, re.I)), "")
        major = next((line for line in cleaned if re.search(r"(专业|Major|计算机|软件|工商管理|人力资源)", line, re.I)), "")
        date_match = re.search(r"((?:19|20)\d{2}.{0,3}(?:19|20)\d{2}|(?:19|20)\d{2}.{0,3}(?:至今|Present))", " ".join(cleaned))
        parsed.append(
            EducationItem(
                school=school,
                degree=degree,
                major=major,
                details="；".join(cleaned[:4]),
                start_date=date_match.group(1).split("-")[0].strip() if date_match and "-" in date_match.group(1) else None,
                end_date=date_match.group(1).split("-")[-1].strip() if date_match and "-" in date_match.group(1) else None,
            )
        )
    return parsed


def _extract_skills(text: str, skill_lines: list[str]) -> list[str]:
    detected: list[str] = []
    haystack = f"{text}\n{'\n'.join(skill_lines)}"
    for skill in KNOWN_SKILLS:
        if re.search(rf"\b{re.escape(skill)}\b", haystack, re.I) or skill in haystack:
            detected.append(skill)
    unique: list[str] = []
    for item in detected:
        if item not in unique:
            unique.append(item)
    return unique[:20]


def _extract_languages(section_lines: list[str], all_text: str) -> list[str]:
    pool = "\n".join(section_lines) + "\n" + all_text
    languages = [lang for lang in ["中文", "普通话", "英语", "英文", "日语", "韩语", "粤语"] if lang in pool]
    return list(dict.fromkeys(languages))


def _extract_certifications(section_lines: list[str], all_text: str) -> list[str]:
    pool = "\n".join(section_lines) + "\n" + all_text
    certifications = re.findall(r"(PMP|CPA|CFA|AWS[^,\n]{0,20}|教师资格证|人力资源管理师)", pool, re.I)
    return list(dict.fromkeys(certifications))


def _extract_current_company(experience: list[ExperienceItem]) -> tuple[str | None, str | None]:
    if not experience:
        return None, None
    return experience[0].company or None, experience[0].title or None


def _extract_summary(lines: list[str], section_lines: list[str]) -> str | None:
    if section_lines:
        return " ".join(section_lines[:6])[:400]
    usable = [line for line in lines if not EMAIL_PATTERN.search(line) and not PHONE_PATTERN.search(line)]
    if usable:
        return " ".join(usable[1:5])[:400]
    return None


def _extract_years_of_experience(text: str) -> float | None:
    years = [float(match.group(1)) for match in YEARS_PATTERN.finditer(text)]
    if not years:
        return None
    return max(years)


def build_candidate_profile(text: str, source_name: str | None = None) -> CandidateProfile:
    """Parse raw resume text into the standard Candidate JSON format."""

    normalized_text = normalize_whitespace(text)
    lines = _clean_lines(normalized_text)
    sections = _extract_section_map(lines)
    experience = _parse_experience(sections["experience"])
    education = _parse_education(sections["education"])
    current_company, current_title = _extract_current_company(experience)
    email = EMAIL_PATTERN.search(normalized_text)
    phone = PHONE_PATTERN.search(normalized_text)
    salary = SALARY_PATTERN.search(normalized_text)
    location = LOCATION_PATTERN.search(normalized_text)

    return CandidateProfile(
        full_name=_extract_name(lines),
        phone=phone.group(0) if phone else None,
        email=email.group(0) if email else None,
        location=location.group(1).strip() if location else None,
        summary=_extract_summary(lines, sections["summary"]),
        education=education,
        work_experience=experience,
        skills=_extract_skills(normalized_text, sections["skills"]),
        expected_salary=salary.group(1).strip() if salary else None,
        current_company=current_company,
        current_title=current_title,
        years_of_experience=_extract_years_of_experience(normalized_text),
        certifications=_extract_certifications(sections["certifications"], normalized_text),
        languages=_extract_languages(sections["languages"], normalized_text),
        raw_resume_text=normalized_text,
        resume_source=source_name,
    )


async def parse_resume(
    file_path: str | None = None,
    base64_content: str | None = None,
    filename: str | None = None,
) -> dict:
    """Parse PDF, DOCX, or DOC resumes and return the normalized Candidate JSON."""

    text, source_name = _extract_text(file_path=file_path, base64_content=base64_content, filename=filename)
    profile = build_candidate_profile(text, source_name=source_name)
    return profile.model_dump(mode="json")

