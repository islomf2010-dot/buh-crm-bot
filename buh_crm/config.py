from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_env_file(env_path: Path) -> None:
    """Load key=value pairs from .env without overriding existing environment variables."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class Settings:
    base_dir: Path
    db_path: Path
    audit_dir: Path
    finance_reports_dir: Path
    sandbox_dir: Path
    bot_token: str
    ai_provider: str
    agy_bin: str
    agy_timeout_seconds: int
    llm_api_url: str
    llm_api_key: str
    llm_model: str
    sms_provider: str
    pdf_font_dir: str | None
    allowed_company_creator_ids: tuple[int, ...] = ()


def _parse_id_list(raw: str) -> tuple[int, ...]:
    ids: list[int] = []
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            val = int(cleaned)
            if val > 0 and val not in ids:
                ids.append(val)
        except ValueError:
            continue
    return tuple(ids)


def load_settings(base_dir: Path | None = None) -> Settings:
    root = (base_dir or Path.cwd()).resolve()
    load_env_file(root / ".env")

    data_dir = root / "data"
    audit_dir = root / "reports" / "audit"
    finance_dir = root / "reports" / "finance"
    sandbox_dir = root / "sandbox_inbox"

    timeout_raw = os.environ.get("AGY_TIMEOUT_SECONDS", "90").strip()
    try:
        timeout_seconds = max(10, int(timeout_raw))
    except ValueError:
        timeout_seconds = 90

    pdf_font_dir = os.environ.get("PDF_FONT_DIR", "").strip() or None
    allowed_creators = _parse_id_list(os.environ.get("ALLOWED_COMPANY_CREATOR_IDS", ""))

    return Settings(
        base_dir=root,
        db_path=data_dir / "buh_crm.db",
        audit_dir=audit_dir,
        finance_reports_dir=finance_dir,
        sandbox_dir=sandbox_dir,
        bot_token=os.environ.get("BOT_TOKEN", "").strip(),
        ai_provider=os.environ.get("AI_PROVIDER", "agy").strip().lower() or "agy",
        agy_bin=os.environ.get("AGY_BIN", "agy").strip() or "agy",
        agy_timeout_seconds=timeout_seconds,
        llm_api_url=os.environ.get("LLM_API_URL", "").strip(),
        llm_api_key=os.environ.get("LLM_API_KEY", "").strip(),
        llm_model=os.environ.get("LLM_MODEL", "").strip(),
        sms_provider=os.environ.get("SMS_PROVIDER", "disabled").strip().lower() or "disabled",
        pdf_font_dir=pdf_font_dir,
        allowed_company_creator_ids=allowed_creators,
    )
