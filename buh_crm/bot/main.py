from __future__ import annotations

import asyncio
import logging
import socket

from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.types import BotCommand, InlineKeyboardMarkup

from buh_crm.ai.agy_provider import AgyCliProvider
from buh_crm.ai.api_provider import OpenAICompatibleProvider
from buh_crm.ai.provider import AIProvider
from buh_crm.bot.app import BuhCRMApp
from buh_crm.config import Settings, load_settings
from buh_crm.core.disambiguation import DisambiguationStore
from buh_crm.core.service import CRMService
from buh_crm.db.repository import Repository
from buh_crm.messaging.sms_provider import DisabledSmsProvider, SmsProvider
from buh_crm.reports.audit_writer import AuditFileWriter
from buh_crm.scheduler.reminders import DebtReminderScheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("buh-crm")


class IPv4Session(AiohttpSession):
    """Force IPv4 connections so broken IPv6 routes do not stall Telegram polling."""

    def __init__(self, timeout: float = 60) -> None:
        super().__init__(timeout=timeout)
        self._connector_init["family"] = socket.AF_INET


def build_ai_provider(settings: Settings) -> AIProvider:
    if settings.ai_provider == "api":
        return OpenAICompatibleProvider(
            api_url=settings.llm_api_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            timeout_seconds=settings.agy_timeout_seconds,
        )
    return AgyCliProvider(
        agy_bin=settings.agy_bin,
        sandbox_dir=settings.sandbox_dir,
        timeout_seconds=settings.agy_timeout_seconds,
    )


def build_sms_provider(settings: Settings) -> SmsProvider:
    return DisabledSmsProvider()


async def main() -> None:
    settings = load_settings()
    if not settings.bot_token:
        raise RuntimeError("BOT_TOKEN не задан в .env или переменных окружения.")

    repo = Repository(settings.db_path)
    audit_writer = AuditFileWriter(settings.audit_dir)
    disamb = DisambiguationStore(ttl_seconds=600)
    service = CRMService(
        repo,
        audit_writer,
        disamb,
        allowed_company_creator_ids=settings.allowed_company_creator_ids,
    )
    if settings.allowed_company_creator_ids:
        logger.info("Company creation locked to Telegram IDs: %s", settings.allowed_company_creator_ids)
    else:
        logger.warning("ALLOWED_COMPANY_CREATOR_IDS is not set; first /start on an empty DB can create a company.")
    ai_provider = build_ai_provider(settings)
    sms_provider = build_sms_provider(settings)

    bot = Bot(token=settings.bot_token, session=IPv4Session())
    app = BuhCRMApp(
        bot=bot,
        settings=settings,
        repo=repo,
        service=service,
        ai_provider=ai_provider,
        sms_provider=sms_provider,
    )

    async def send_reminder(chat_id: int, text: str, kb: InlineKeyboardMarkup) -> None:
        await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=kb)

    scheduler = DebtReminderScheduler(
        repo=repo,
        send_fn=send_reminder,
        sms_enabled=sms_provider.enabled,
    )

    dp = Dispatcher()
    dp.include_router(app.router)

    me = await bot.get_me()
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="🏢 Открыть компанию / статус"),
            BotCommand(command="charts", description="📈 Визуальные графики и аналитика"),
            BotCommand(command="clients", description="👥 Список клиентов (карточки)"),
            BotCommand(command="orders", description="📦 Заказы (добавить / удалить кнопками)"),
            BotCommand(command="me", description="👤 Личный кабинет (мои операции и долги)"),
            BotCommand(command="report", description="📊 Общий финансовый отчёт"),
            BotCommand(command="debts", description="⏳ Список открытых долгов"),
            BotCommand(command="audit", description="🔒 Ежемесячный аудит (только владелец)"),
            BotCommand(command="invite", description="🎟 Пригласить участника (только владелец)"),
            BotCommand(command="lang", description="🌐 Сменить язык / Tilni almashtirish (ru / uz)"),
            BotCommand(command="help", description="📘 Справка / Qo'llanma"),
        ]
    )

    scheduler.start()
    logger.info("Started buh-crm-bot @%s (ai=%s)", me.username, settings.ai_provider)
    try:
        await dp.start_polling(bot, allowed_updates=["message", "callback_query"])
    finally:
        scheduler.stop()
        await bot.session.close()


def run() -> None:
    asyncio.run(main())


if __name__ == "__main__":
    run()
