from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from buh_crm.ai.prompts import build_dispatch_prompt
from buh_crm.ai.provider import AIProviderError
from buh_crm.ai.schema import AIDispatchResponse, write_json_schema_file


def _extract_json_payload(raw_output: str) -> dict[str, Any]:
    text = raw_output.strip()
    if not text:
        raise ValueError("Пустой ответ от ИИ")

    # Strip optional markdown fences
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fence_match:
        text = fence_match.group(1).strip()

    outer = json.loads(text)
    if not isinstance(outer, dict):
        raise ValueError("Корневой JSON не является объектом")

    # Direct AIDispatchResponse object
    if "decision" in outer:
        return outer

    # agy --output-format json envelope: {"response": "..."} or {"result": {"response": "..."}}
    inner = outer.get("response")
    if inner is None and isinstance(outer.get("result"), dict):
        inner = outer["result"].get("response")

    if isinstance(inner, dict):
        return inner
    if isinstance(inner, str):
        cleaned = inner.strip()
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
        if m:
            cleaned = m.group(1).strip()
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("В ответе agy отсутствует поле decision/response")


class AgyCliProvider:
    """Sandboxed local `agy` CLI dispatcher (Stage 1)."""

    def __init__(
        self,
        agy_bin: str,
        sandbox_dir: Path,
        timeout_seconds: int = 90,
    ) -> None:
        self.agy_bin = agy_bin
        self.sandbox_dir = sandbox_dir
        self.timeout_seconds = timeout_seconds
        self._hard_timeout_override: float | None = None
        self._terminate_grace_override: float | None = None
        self._lock = asyncio.Lock()

    async def _invoke_once(self, prompt: str, schema_path: Path) -> str:
        cmd = [
            self.agy_bin,
            "-p",
            prompt,
            "--output-format",
            "json",
            "--json-schema",
            str(schema_path),
            "--effort",
            "low",
            "--sandbox",
            "--disable-slash-commands",
            "--print-timeout",
            f"{self.timeout_seconds}s",
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(self.sandbox_dir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except Exception as exc:
            raise AIProviderError(f"Не удалось запустить agy: {exc}") from exc

        hard_timeout = (
            self._hard_timeout_override
            if self._hard_timeout_override is not None
            else float(self.timeout_seconds + 5)
        )
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(),
                timeout=hard_timeout,
            )
        except asyncio.TimeoutError as exc:
            grace = (
                self._terminate_grace_override
                if self._terminate_grace_override is not None
                else 2.0
            )
            try:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=grace)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
            except Exception:
                pass
            raise AIProviderError("Превышено время ожидания ответа от agy.") from exc

        stdout_text = stdout_bytes.decode("utf-8", errors="replace").strip()
        stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
        if proc.returncode not in (0, None) and not stdout_text:
            raise AIProviderError(f"Ошибка agy (код {proc.returncode}): {stderr_text[:400]}")
        return stdout_text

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
        self.sandbox_dir.mkdir(parents=True, exist_ok=True)

        async with self._lock:
            schema_path = write_json_schema_file(self.sandbox_dir / "dispatch_schema.json")
            last_error: str | None = None
            try:
                for attempt in range(2):
                    prompt = build_dispatch_prompt(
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
                    raw_out = await self._invoke_once(prompt, schema_path)
                    try:
                        data = _extract_json_payload(raw_out)
                        return AIDispatchResponse.model_validate(data)
                    except (ValueError, json.JSONDecodeError, ValidationError) as exc:
                        last_error = str(exc)
                raise AIProviderError(f"ИИ вернул некорректный формат после повтора: {last_error}")
            finally:
                if attachment_path is not None:
                    req_dir = attachment_path.parent
                    try:
                        if req_dir.resolve().parent == self.sandbox_dir.resolve():
                            shutil.rmtree(req_dir, ignore_errors=True)
                        elif attachment_path.exists():
                            attachment_path.unlink(missing_ok=True)
                    except Exception:
                        pass
