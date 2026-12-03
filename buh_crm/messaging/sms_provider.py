from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class SmsResult:
    ok: bool
    provider: str
    message: str


class SmsProvider(Protocol):
    @property
    def enabled(self) -> bool: ...

    async def send_sms(self, phone: str, text: str) -> SmsResult: ...


class DisabledSmsProvider:
    """Default Stage-1 provider; swap for Eskiz / PlayMobile / Twilio on Stage 2."""

    @property
    def enabled(self) -> bool:
        return False

    async def send_sms(self, phone: str, text: str) -> SmsResult:
        return SmsResult(
            ok=False,
            provider="disabled",
            message="SMS-шлюз пока не подключён. Используйте кнопку «📇 Контакт (звонок / SMS)» и готовый шаблон текста.",
        )
