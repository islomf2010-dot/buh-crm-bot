from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from buh_crm.ai.agy_provider import _extract_json_payload
from buh_crm.ai.prompts import SYSTEM_GUARDRAIL_PROMPT, build_dispatch_prompt
from buh_crm.ai.provider import AIProviderError
from buh_crm.ai.schema import AIDispatchResponse


class OpenAICompatibleProvider:
    """Stage-2 server LLM provider (works with OpenAI, Gemini OpenAI-compat endpoint, etc.)."""

    def __init__(
        self,
        api_url: str,
        api_key: str,
        model: str,
        timeout_seconds: int = 60,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds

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
    ) -> AIDispatchResponse:
        if not self.api_url or not self.api_key or not self.model:
            raise AIProviderError("LLM_API_URL, LLM_API_KEY и LLM_MODEL должны быть заданы в .env.")
        if attachment_path is not None:
            raise AIProviderError(
                "Обработка голосовых и фото-вложений в серверном API-режиме пока не подключена — отправьте запрос текстом."
            )

        endpoint = (
            self.api_url
            if self.api_url.endswith("/chat/completions")
            else f"{self.api_url}/chat/completions"
        )
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        last_error: str | None = None
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            for attempt in range(2):
                user_prompt = build_dispatch_prompt(
                    user_text=user_text,
                    today_iso=today_iso,
                    default_currency=default_currency,
                    clients_ctx=clients_ctx,
                    deals_ctx=deals_ctx,
                    members_ctx=members_ctx,
                    recent_transactions=recent_transactions,
                    recent_history=recent_history,
                    attachment_path=attachment_path,
                    retry_error=last_error if attempt > 0 else None,
                    user_lang=user_lang,
                    pending_draft=pending_draft,
                )
                body = {
                    "model": self.model,
                    "temperature": 0,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": SYSTEM_GUARDRAIL_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                }
                try:
                    resp = await client.post(endpoint, headers=headers, json=body)
                    resp.raise_for_status()
                    data = resp.json()
                    content = data["choices"][0]["message"]["content"]
                    parsed = _extract_json_payload(content)
                    return AIDispatchResponse.model_validate(parsed)
                except (httpx.HTTPError, KeyError, IndexError, ValueError, json.JSONDecodeError, ValidationError) as exc:
                    last_error = str(exc)

        raise AIProviderError(f"Ошибка серверного LLM API после повтора: {last_error}")
