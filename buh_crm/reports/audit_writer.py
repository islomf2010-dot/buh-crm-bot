from __future__ import annotations

import csv
import os
from pathlib import Path

from buh_crm.core.models import AuditEntry

CSV_HEADERS = [
    "id",
    "created_at",
    "user_id",
    "user_name",
    "event_type",
    "intent",
    "raw_message",
    "action_summary",
    "before_json",
    "after_json",
]


class AuditFileWriter:
    """Owner-only monthly audit log writer (Markdown + CSV, directory mode 0o700)."""

    def __init__(self, audit_dir: Path) -> None:
        self.audit_dir = audit_dir
        self._ensure_dir()

    def _ensure_dir(self) -> None:
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.audit_dir, 0o700)
        except OSError:
            pass

    def _dir_for_company(self, company_id: int = 1) -> Path:
        target = self.audit_dir if company_id <= 1 else (self.audit_dir / f"company_{company_id}")
        target.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(target, 0o700)
        except OSError:
            pass
        return target

    def get_month_files(self, month: str, company_id: int = 1) -> tuple[Path, Path]:
        target_dir = self._dir_for_company(company_id)
        safe_month = month.replace("/", "-").replace("\\", "-")[:7]
        return (
            target_dir / f"{safe_month}_audit.md",
            target_dir / f"{safe_month}_audit.csv",
        )

    def append(self, entry: AuditEntry) -> tuple[Path, Path]:
        md_path, csv_path = self.get_month_files(entry.month, company_id=entry.company_id)

        is_new_md = not md_path.exists()
        with md_path.open("a", encoding="utf-8") as mf:
            if is_new_md:
                mf.write(f"# Журнал аудита и изменений — {entry.month}\n\n")
                mf.write("_Доступ строго только для владельца компании._\n\n")
            raw_clean = entry.raw_message.replace("\n", " ").strip()
            summary_clean = entry.action_summary.replace("\n", " ").strip()
            mf.write(
                f"- **{entry.created_at}** | `{entry.event_type.upper()}` | "
                f"**{entry.user_name}** (`id:{entry.user_id}`) | "
                f"Запрос: «{raw_clean}» → {summary_clean}\n"
            )
            if entry.before_json or entry.after_json:
                if entry.before_json:
                    mf.write(f"  - До: `{entry.before_json}`\n")
                if entry.after_json:
                    mf.write(f"  - После: `{entry.after_json}`\n")

        is_new_csv = not csv_path.exists()
        with csv_path.open("a", encoding="utf-8-sig", newline="") as cf:
            writer = csv.writer(cf)
            if is_new_csv:
                writer.writerow(CSV_HEADERS)
            writer.writerow(
                [
                    entry.id,
                    entry.created_at,
                    entry.user_id,
                    entry.user_name,
                    entry.event_type,
                    entry.intent or "",
                    entry.raw_message,
                    entry.action_summary,
                    entry.before_json or "",
                    entry.after_json or "",
                ]
            )

        for path in (md_path, csv_path):
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass

        return md_path, csv_path
