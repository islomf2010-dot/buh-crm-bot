from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime, timezone
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

from aiogram.types import InlineKeyboardMarkup

from buh_crm.core.money import format_money
from buh_crm.db.repository import Repository
from buh_crm.messaging.contacts import build_contact_keyboard, build_debt_sms_template

logger = logging.getLogger("buh-crm.reminders")

SendReminderFn = Callable[[int, str, InlineKeyboardMarkup], Awaitable[None]]


def _parse_hhmm(raw: str) -> tuple[int, int]:
    try:
        h_str, m_str = raw.strip().split(":", 1)
        return max(0, min(23, int(h_str))), max(0, min(59, int(m_str)))
    except Exception:
        return 10, 0


class DebtReminderScheduler:
    """Checks unpaid deals daily and notifies each deal's reporter until paid."""

    def __init__(
        self,
        repo: Repository,
        send_fn: SendReminderFn,
        *,
        sms_enabled: bool = False,
        poll_interval_seconds: int = 60,
    ) -> None:
        self.repo = repo
        self.send_fn = send_fn
        self.sms_enabled = sms_enabled
        self.poll_interval_seconds = poll_interval_seconds
        self._task: asyncio.Task[None] | None = None

    async def run_once(self, now_utc: datetime | None = None) -> int:
        companies = self.repo.list_companies()
        if not companies:
            return 0

        utc_now = now_utc or datetime.now(timezone.utc)
        sent_count = 0

        for company in companies:
            try:
                tz = ZoneInfo(company.timezone)
            except Exception:
                tz = timezone.utc

            local_now = utc_now.astimezone(tz)
            target_hour, target_min = _parse_hhmm(company.reminder_time)
            if (local_now.hour, local_now.minute) < (target_hour, target_min):
                continue

            today_str = local_now.strftime("%Y-%m-%d")
            open_deals = self.repo.list_deals(only_open=True, company_id=company.id)

            for deal in open_deals:
                if deal.remaining_amount <= 0:
                    continue

                # Spec Section 7 trigger rule:
                # - If due_date is set: remind starting on due_date and every day after.
                # - If due_date is not set: remind starting the day after creation and every day after.
                if deal.due_date:
                    if today_str < deal.due_date:
                        continue
                else:
                    created_day = deal.created_at[:10]
                    if today_str <= created_day:
                        continue

                recipient_id = deal.reported_by
                recipient = self.repo.get_member(recipient_id)
                if recipient is None or not recipient.is_active or recipient.company_id != company.id:
                    recipient_id = company.owner_id
                    recipient = self.repo.get_member(recipient_id)

                if self.repo.was_reminder_sent(deal.id, today_str, recipient_id):
                    continue

                lang = recipient.language if recipient else "ru"
                client = self.repo.get_client(deal.client_id, company_id=company.id)
                client_name = client.name if client else f"Клиент #{deal.client_id}"
                rem_str = format_money(deal.remaining_amount, deal.currency)
                paid_str = format_money(deal.paid_amount, deal.currency)
                total_str = format_money(deal.total_amount, deal.currency)
                sms_template = build_debt_sms_template(client_name, deal.title, rem_str, lang=lang)

                if lang == "uz":
                    due_part = f"\n📅 To'lov muddati: <b>{html.escape(deal.due_date)}</b>" if deal.due_date else ""
                    text = (
                        f"⏰ <b>To'lanmagan qarz haqida eslatma</b>\n\n"
                        f"👤 Mijoz: <b>{html.escape(client_name)}</b>\n"
                        f"📦 Buyurtma #{deal.id}: «{html.escape(deal.title)}»\n"
                        f"💵 To'langan: {html.escape(paid_str)} / {html.escape(total_str)}\n"
                        f"🔴 Qolgan qarz: <b>{html.escape(rem_str)}</b>{due_part}\n\n"
                        f"📝 Tayyor SMS matni (nusxalash uchun bosing):\n"
                        f"<code>{html.escape(sms_template)}</code>"
                    )
                else:
                    due_part = f"\n📅 Срок оплаты: <b>{html.escape(deal.due_date)}</b>" if deal.due_date else ""
                    text = (
                        f"⏰ <b>Напоминание о непогашенном долге</b>\n\n"
                        f"👤 Клиент: <b>{html.escape(client_name)}</b>\n"
                        f"📦 Заказ #{deal.id}: «{html.escape(deal.title)}»\n"
                        f"💵 Оплачено: {html.escape(paid_str)} из {html.escape(total_str)}\n"
                        f"🔴 Остаток долга: <b>{html.escape(rem_str)}</b>{due_part}\n\n"
                        f"📝 Готовый текст напоминания (нажмите, чтобы скопировать):\n"
                        f"<code>{html.escape(sms_template)}</code>"
                    )
                kb = build_contact_keyboard(
                    target_kind="client",
                    target_id=deal.client_id,
                    phone=client.phone if client else None,
                    username=client.telegram_username if client else None,
                    whatsapp_phone=client.whatsapp_phone if client else None,
                    prefill_text=sms_template,
                    sms_enabled=self.sms_enabled,
                    lang=lang,
                )

                try:
                    await self.send_fn(recipient_id, text, kb)
                    self.repo.record_reminder_sent(deal.id, today_str, recipient_id)
                    sent_count += 1
                except Exception:
                    logger.exception("Failed to send debt reminder for deal #%s to %s", deal.id, recipient_id)

        return sent_count

    def start(self) -> None:
        if self._task and not self._task.done():
            return

        async def _loop() -> None:
            while True:
                try:
                    await self.run_once()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Error in DebtReminderScheduler loop")
                await asyncio.sleep(self.poll_interval_seconds)

        self._task = asyncio.create_task(_loop())

    def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            self._task = None
