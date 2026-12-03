from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

IntentName = Literal[
    "record_transaction",
    "create_deal",
    "cancel_deal",
    "record_deal_payment",
    "edit_or_cancel_transaction",
    "upsert_client",
    "list_clients",
    "show_client_card",
    "show_member_card",
    "list_debts",
    "general_report",
    "personal_report",
    "visual_dashboard",
    "audit_report",
    "export_document",
    "manage_member",
    "update_company_settings",
    "set_language",
    "clarify",
]


class AIDispatchResponse(BaseModel):
    decision: Literal["allow", "reject"]
    intent: IntentName | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    clarify_question: str | None = None


def write_json_schema_file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    schema = AIDispatchResponse.model_json_schema()
    path.write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
