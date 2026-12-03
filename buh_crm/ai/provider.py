from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from buh_crm.ai.schema import AIDispatchResponse


class AIProviderError(Exception):
    """Raised when the AI provider fails, times out, or returns invalid JSON after retry."""


class AIProvider(Protocol):
    async def dispatch(
        self,
        *,
        user_text: str,
        today_iso: str,
        default_currency: str,
        clients_ctx: list[dict[str, Any]],
        deals_ctx: list[dict[str, Any]],
        members_ctx: list[dict[str, Any]],
        recent_transactions: list[dict[str, Any]] | None = None,
        recent_history: list[dict[str, str]] | None = None,
        attachment_path: Path | None = None,
        user_lang: str = "ru",
        pending_draft: dict[str, Any] | None = None,
    ) -> AIDispatchResponse: ...
