from __future__ import annotations

import html
import logging
import re
import secrets
import shutil
from pathlib import Path
from typing import Any

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from buh_crm.ai.provider import AIProvider, AIProviderError
from buh_crm.config import Settings
from buh_crm.core.clarification import (
    ClarificationStore,
    PendingClarification,
    find_missing_deal_fields,
    find_missing_transaction_fields,
    format_clarification_prompt,
)
from buh_crm.core.disambiguation import (
    DisambiguationOption,
    PendingDisambiguation,
    format_person_label,
    normalize_name,
)
from buh_crm.core.excel_importer import (
    SUPPORTED_EXCEL_EXTENSIONS,
    ExcelImportStore,
    format_excel_preview,
    parse_excel_file,
)
from buh_crm.core.i18n import is_cancel_reply, is_skip_reply, normalize_lang, t
from buh_crm.core.memory import ChatMemoryStore
from buh_crm.core.models import Client, Member
from buh_crm.core.money import format_money
from buh_crm.core.order_wizard import (
    OrderWizardState,
    OrderWizardStore,
    build_charts_keyboard,
    build_clients_list_keyboard,
    build_company_request_admin_keyboard,
    build_company_request_cta_keyboard,
    build_delete_order_confirm_keyboard,
    build_delete_order_list_keyboard,
    build_excel_import_keyboard,
    build_orders_action_keyboard,
    build_wizard_step_keyboard,
    format_wizard_step_prompt,
    parse_contact_input,
    parse_due_date_input,
    parse_payment_and_source,
)
from buh_crm.core.rbac import PermissionErrorCRM, require_company_creator
from buh_crm.core.service import CRMService, ServiceResult
from buh_crm.db.repository import Repository
from buh_crm.messaging.contacts import (
    build_client_card,
    build_contact_keyboard,
    build_debt_sms_template,
    build_general_sms_template,
    build_member_card,
)
from buh_crm.messaging.sms_provider import SmsProvider
from buh_crm.reports.excel_exporter import export_finance_csv, export_finance_excel
from buh_crm.reports.finance_report import build_finance_report, format_finance_report_text
from buh_crm.reports.pdf_exporter import export_finance_pdf
from buh_crm.reports.visual_dashboard import (
    render_client_card_png,
    render_debts_chart_png,
    render_finance_dashboard_png,
)

logger = logging.getLogger("buh-crm.bot")


def _parse_optional_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    cleaned = str(value).strip().lstrip("#").strip()
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except ValueError:
        return None


def _safe_attachment_path(req_dir: Path, raw_name: str | None, fallback_name: str) -> Path:
    base_dir = req_dir.resolve()
    candidate = Path(raw_name).name if raw_name else fallback_name
    candidate = re.sub(r"[^\w.\-]", "_", candidate).strip("._")
    if not candidate or candidate in (".", ".."):
        candidate = fallback_name
    dest = (base_dir / candidate).resolve()
    if not dest.is_relative_to(base_dir) or dest == base_dir:
        dest = (base_dir / fallback_name).resolve()
    return dest


def _parse_join_args(text: str) -> tuple[str | None, str | None]:
    parts = text.strip().split(maxsplit=2)
    if len(parts) < 2:
        return None, None
    code = parts[1].strip()
    phone = parts[2].strip() if len(parts) >= 3 and parts[2].strip() else None
    return code, phone


def _parse_invite_args(text: str) -> tuple[str | None, str | None]:
    parts = text.strip().split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        return None, None
    rest = parts[1].strip()
    phone_match = re.search(r"(\+?\d[\d\s\-()]{6,}\d)\s*$", rest)
    if phone_match:
        phone = phone_match.group(1).strip()
        name = rest[: phone_match.start()].strip(" ,;-") or None
        return name, phone
    return rest, None


def split_message(text: str, max_len: int = 3900) -> list[str]:
    if len(text) <= max_len:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= max_len:
            chunks.append(remaining)
            break
        split_at = remaining.rfind("\n", 0, max_len)
        if split_at <= max_len // 2:
            split_at = max_len
        chunks.append(remaining[:split_at])
        remaining = remaining[split_at:].lstrip("\n")
    return chunks


def build_disambiguation_keyboard(pending: PendingDisambiguation) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=f"{idx}) {opt.label[:56]}",
                callback_data=f"disamb:{idx}",
            )
        ]
        for idx, opt in enumerate(pending.options, start=1)
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


class BuhCRMApp:
    def __init__(
        self,
        bot: Bot,
        settings: Settings,
        repo: Repository,
        service: CRMService,
        ai_provider: AIProvider,
        sms_provider: SmsProvider,
    ) -> None:
        self.bot = bot
        self.settings = settings
        self.repo = repo
        self.service = service
        self.ai_provider = ai_provider
        self.sms_provider = sms_provider
        self.clarifications = ClarificationStore(ttl_seconds=900)
        self.memory = ChatMemoryStore(max_turns=10, ttl_seconds=1800)
        self.excel_imports = ExcelImportStore(ttl_seconds=1800)
        self.order_wizards = OrderWizardStore(ttl_seconds=900)
        self._awaiting_company_name: set[int] = set()
        self.router = Router()
        self._register_handlers()

    def _build_safe_ai_context(
        self,
        *,
        company_id: int,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        clients = self.repo.list_clients(company_id=company_id)
        clients_ctx = [
            {
                "id": c.id,
                "name": c.name,
                "phone": c.phone,
                "username": c.telegram_username,
                "company": c.company_name,
            }
            for c in clients[:80]
        ]
        client_map = {c.id: c.name for c in clients}
        open_deals = self.repo.list_deals(only_open=True, company_id=company_id)
        deals_ctx = [
            {
                "id": d.id,
                "client_id": d.client_id,
                "client": client_map.get(d.client_id, f"#{d.client_id}"),
                "title": d.title,
                "total": f"{d.total_amount:.2f} {d.currency}",
                "remaining": f"{d.remaining_amount:.2f} {d.currency}",
            }
            for d in open_deals[:50]
        ]
        recent_txs = self.repo.list_transactions(company_id=company_id)[:20]
        txs_ctx = [
            {
                "id": tx.id,
                "kind": tx.kind,
                "amount": f"{tx.amount:.2f} {tx.currency}",
                "source": tx.source,
                "category": tx.category,
                "client": client_map.get(tx.client_id, "") if tx.client_id else "",
                "deal_id": tx.deal_id,
                "date": tx.tx_date,
            }
            for tx in recent_txs
        ]
        members = self.repo.list_members(active_only=True, company_id=company_id)
        members_ctx = [
            {"id": m.telegram_id, "name": m.full_name, "role": m.role, "username": m.username}
            for m in members[:50]
        ]
        return clients_ctx, deals_ctx, members_ctx, txs_ctx

    def _user_lang(self, user_id: int) -> str:
        m = self.repo.get_member(user_id)
        return normalize_lang(m.language) if m else "ru"

    async def _sync_chat_commands(self, chat_id: int, lang: str) -> None:
        if self.bot is None:
            return
        if normalize_lang(lang) == "uz":
            cmds = [
                BotCommand(command="start", description="🏢 Kompaniya holati"),
                BotCommand(command="charts", description="📈 Vizual grafiklar va analitika"),
                BotCommand(command="clients", description="👥 Mijozlar ro'yxati (kartochkalar)"),
                BotCommand(command="orders", description="📦 Buyurtmalar (qo'shish / o'chirish)"),
                BotCommand(command="me", description="👤 Shaxsiy kabinet (mening ma'lumotlarim)"),
                BotCommand(command="report", description="📊 Umumiy moliyaviy hisobot"),
                BotCommand(command="debts", description="⏳ Ochiq qarzlar ro'yxati"),
                BotCommand(command="audit", description="🔒 Oylik audit (faqat egasi uchun)"),
                BotCommand(command="invite", description="🎟 Xodim qo'shish (faqat egasi uchun)"),
                BotCommand(command="lang", description="🌐 Tilni almashtirish (uz / ru)"),
                BotCommand(command="help", description="📘 Qo'llanma va misollar"),
            ]
        else:
            cmds = [
                BotCommand(command="start", description="🏢 Открыть компанию / статус"),
                BotCommand(command="charts", description="📈 Визуальные графики и аналитика"),
                BotCommand(command="clients", description="👥 Список клиентов (карточки)"),
                BotCommand(command="orders", description="📦 Заказы (добавить / удалить кнопками)"),
                BotCommand(command="me", description="👤 Личный кабинет (мои операции и долги)"),
                BotCommand(command="report", description="📊 Общий финансовый отчёт"),
                BotCommand(command="debts", description="⏳ Список открытых долгов"),
                BotCommand(command="audit", description="🔒 Ежемесячный аудит (только владелец)"),
                BotCommand(command="invite", description="🎟 Пригласить участника (только владелец)"),
                BotCommand(command="lang", description="🌐 Сменить язык (ru / uz)"),
                BotCommand(command="help", description="📘 Справка и примеры запросов"),
            ]
        try:
            await self.bot.set_my_commands(cmds, scope=BotCommandScopeChat(chat_id=chat_id))
        except Exception:
            pass

    def _render_client_card_result(self, user_id: int, client: Client, prefix: str = "") -> ServiceResult:
        lang = self._user_lang(user_id)
        summary = self.service.get_client_summary(user_id, client.id)
        card_html = build_client_card(
            client=client,
            stats=summary,
            open_deals=summary["open_deals"],
            recent_txs=summary["recent_txs"],
            has_duplicate_name=summary["has_duplicate_name"],
            lang=lang,
        )
        full_text = f"{html.escape(prefix)}\n\n{card_html}" if prefix else card_html
        return ServiceResult(text=full_text, client_card=client, ok=True, parse_mode="HTML")

    def _render_member_card_result(self, user_id: int, member: Member, prefix: str = "") -> ServiceResult:
        lang = self._user_lang(user_id)
        summary = self.service.get_member_summary(user_id, member.telegram_id)
        card_html = build_member_card(
            member=member,
            stats=summary,
            open_deals=summary["open_deals"],
            has_duplicate_name=summary["has_duplicate_name"],
            lang=lang,
        )
        full_text = f"{html.escape(prefix)}\n\n{card_html}" if prefix else card_html
        return ServiceResult(text=full_text, member_card=member, ok=True, parse_mode="HTML")

    def _resolve_user_disambiguation(self, user_id: int, choice_index: int) -> ServiceResult:
        pending = self.service.disambiguation.get(user_id)
        if pending is None:
            return ServiceResult(text="ℹ️ Нет активного выбора. Напишите запрос заново.", ok=False)
        if choice_index < 1 or choice_index > len(pending.options):
            return ServiceResult(
                text=f"❌ Введите номер от 1 до {len(pending.options)}.",
                disambiguation=pending,
                ok=False,
            )

        if pending.action in ("export_client_statement", "list_debts_client", "show_client_card", "show_member_card"):
            self.service.disambiguation.pop(user_id)
            chosen = pending.options[choice_index - 1]
            actor = self.repo.get_member(user_id)
            cid = actor.company_id if actor else 1
            if pending.action == "export_client_statement":
                payload = dict(pending.payload)
                payload["client_id"] = chosen.entity_id
                return self._handle_export(user_id, payload, pending.raw_message)
            if pending.action == "list_debts_client":
                deals = self.repo.list_deals(client_id=chosen.entity_id, only_open=True, company_id=cid)
                self.service.log_query(user_id, pending.raw_message, "list_debts", f"Долги клиента #{chosen.entity_id}: {len(deals)}")
                return self._format_debts_result(deals, company_id=cid, lang=self._user_lang(user_id))
            if pending.action == "show_client_card":
                client = self.repo.get_client(chosen.entity_id, company_id=cid)
                if not client:
                    return ServiceResult(text="❌ Клиент не найден.", ok=False)
                self.service.log_query(user_id, pending.raw_message, "show_client_card", f"Карточка клиента #{client.id}")
                return self._render_client_card_result(user_id, client)
            member = self.repo.get_member(chosen.entity_id, company_id=cid)
            if not member:
                return ServiceResult(text="❌ Участник не найден.", ok=False)
            self.service.log_query(user_id, pending.raw_message, "show_member_card", f"Карточка участника {member.full_name}")
            return self._render_member_card_result(user_id, member)

        return self.service.resolve_disambiguation(user_id, choice_index)

    def _format_debts_result(self, deals: list, *, company_id: int | None = None, lang: str = "ru") -> ServiceResult:
        is_uz = normalize_lang(lang) == "uz"
        if not deals:
            return ServiceResult(
                text=t("no_debts", lang),
                ok=True,
                reply_markup=build_orders_action_keyboard(lang),
            )
        clients = self.repo.list_clients(company_id=company_id)
        members = self.repo.list_members(active_only=False, company_id=company_id)
        from collections import Counter

        c_counts = Counter(c.normalized_name for c in clients)
        m_counts = Counter(m.normalized_name for m in members if m.is_active)
        clients_map = {
            c.id: format_person_label(c.name, c.phone, c.telegram_username, has_duplicate=c_counts[c.normalized_name] > 1)
            for c in clients
        }
        members_map = {
            m.telegram_id: format_person_label(m.full_name, m.phone, m.username, has_duplicate=m_counts[m.normalized_name] > 1)
            for m in members
        }
        lines = [
            f"⏳ Ochiq qarzlar ({len(deals)}):" if is_uz else f"⏳ Открытые долги ({len(deals)}):"
        ]
        for d in deals:
            c_name = clients_map.get(d.client_id, f"#{d.client_id}")
            m_name = members_map.get(d.reported_by, f"#{d.reported_by}")
            if is_uz:
                lines.append(
                    f"• #{d.id} {c_name} — «{d.title}»: qoldiq {format_money(d.remaining_amount, d.currency)} "
                    f"(to'langan {format_money(d.paid_amount, d.currency)} / {format_money(d.total_amount, d.currency)}, mas'ul: {m_name})"
                )
            else:
                lines.append(
                    f"• #{d.id} {c_name} — «{d.title}»: остаток {format_money(d.remaining_amount, d.currency)} "
                    f"(оплачено {format_money(d.paid_amount, d.currency)} / {format_money(d.total_amount, d.currency)}, ведёт: {m_name})"
                )
        return ServiceResult(
            text="\n".join(lines),
            ok=True,
            reply_markup=build_orders_action_keyboard(lang),
        )

    # ---- Excel / CSV Study & Import ----

    def handle_excel_attachment(self, user_id: int, file_path: Path, caption: str = "") -> ServiceResult:
        member = self.repo.get_member(user_id)
        if member is None or not member.is_active:
            return ServiceResult(text=t("access_denied", "ru"), ok=False)

        lang = normalize_lang(member.language)
        ext = file_path.suffix.lower()
        if ext == ".xls":
            return ServiceResult(
                text=(
                    "⚠️ Eski <code>.xls</code> formati qo'llab-quvvatlanmaydi. "
                    "Faylni <b>.xlsx</b> yoki <b>.csv</b> formatida saqlab yuboring."
                    if lang == "uz"
                    else "⚠️ Старый формат <code>.xls</code> не поддерживается. "
                    "Сохраните таблицу как <b>.xlsx</b> или <b>.csv</b> и отправьте снова."
                ),
                ok=False,
                parse_mode="HTML",
            )

        company = self.repo.get_company(company_id=member.company_id)
        default_curr = company.default_currency if company else "UZS"
        try:
            parsed = parse_excel_file(file_path, default_currency=default_curr)
        except Exception as exc:
            self.service.log_query(user_id, caption or file_path.name, "analyze_excel", f"Ошибка чтения Excel: {exc}")
            return ServiceResult(
                text=(
                    f"❌ Excel faylini o'qib bo'lmadi: {html.escape(str(exc))}"
                    if lang == "uz"
                    else f"❌ Не удалось прочитать Excel-файл: {html.escape(str(exc))}"
                ),
                ok=False,
                parse_mode="HTML",
            )

        self.service.log_query(
            user_id,
            caption or f"[Excel] {file_path.name}",
            "analyze_excel",
            f"Изучен Excel «{file_path.name}»: заказов={len(parsed.deals)}, операций={len(parsed.transactions)}, клиентов={len(parsed.clients)}",
        )

        preview_text = format_excel_preview(parsed, lang=lang)
        kb = None
        if parsed.total_items > 0:
            pending = self.excel_imports.put(user_id=user_id, parsed=parsed, lang=lang)
            kb = build_excel_import_keyboard(pending.token, lang=lang)
        return ServiceResult(text=preview_text, ok=True, parse_mode="HTML", reply_markup=kb)

    def confirm_excel_import(self, user_id: int, token: str) -> ServiceResult:
        member = self.repo.get_member(user_id)
        if member is None or not member.is_active:
            return ServiceResult(text=t("access_denied", "ru"), ok=False)
        lang = normalize_lang(member.language)
        pending = self.excel_imports.pop(token, user_id)
        if pending is None:
            return ServiceResult(
                text=(
                    "ℹ️ Bu Excel importi muddati tugagan yoki allaqachon bajarilgan. Faylni qayta yuboring."
                    if lang == "uz"
                    else "ℹ️ Этот импорт Excel уже выполнен или устарел. Отправьте файл заново."
                ),
                ok=False,
            )
        res = self.service.import_excel_data(
            user_id=user_id,
            parsed=pending.parsed,
            raw_message=f"[Excel import] {pending.parsed.file_name}",
        )
        res.reply_markup = build_orders_action_keyboard(lang, include_list=True)
        return res

    def cancel_excel_import(self, user_id: int, token: str) -> ServiceResult:
        lang = self._user_lang(user_id)
        self.excel_imports.pop(token, user_id)
        return ServiceResult(
            text=(
                "❌ Excel faylini yuklash bekor qilindi."
                if lang == "uz"
                else "❌ Импорт Excel-файла отменён."
            ),
            ok=True,
        )

    # ---- Button-driven Order Wizard & Delete Flow ----

    def start_order_wizard(self, user_id: int) -> ServiceResult:
        member = self.repo.get_member(user_id)
        if member is None or not member.is_active:
            return ServiceResult(text=t("access_denied", "ru"), ok=False)
        lang = normalize_lang(member.language)
        cid = member.company_id
        company = self.repo.get_company(company_id=cid)
        default_curr = company.default_currency if company else "UZS"
        self.clarifications.clear(user_id)
        state = self.order_wizards.start(user_id, lang=lang, default_currency=default_curr)
        recent_clients = self.repo.list_clients(company_id=cid)[:6]
        return ServiceResult(
            text=format_wizard_step_prompt(state),
            ok=True,
            parse_mode="HTML",
            reply_markup=build_wizard_step_keyboard(state, recent_clients),
        )

    def _finalize_order_wizard(self, user_id: int, state: OrderWizardState) -> ServiceResult:
        self.order_wizards.clear(user_id)
        assert state.title is not None and state.total_amount is not None
        init_pay_str = (
            f"{state.initial_payment:.2f}"
            if state.initial_payment is not None and state.initial_payment > 0
            else None
        )
        return self.service.create_deal(
            user_id=user_id,
            title=state.title,
            total_amount=f"{state.total_amount:.2f}",
            currency=state.currency or state.default_currency,
            client_id=state.client_id,
            client_name=state.client_name,
            client_phone=state.client_phone,
            client_username=state.client_username,
            initial_payment=init_pay_str,
            source=state.source or "наличные",
            due_date=state.due_date,
            raw_message=f"[button] Новый заказ: {state.client_name} — {state.title} ({state.total_amount} {state.currency})",
        )

    def _next_step_after_initial_payment(self, user_id: int, state: OrderWizardState) -> ServiceResult:
        has_debt = state.initial_payment is None or (
            state.total_amount is not None and state.initial_payment < state.total_amount
        )
        if not state.client_has_contact and not state.client_phone and not state.client_username:
            state.step = "contact"
            return ServiceResult(
                text=format_wizard_step_prompt(state),
                ok=True,
                parse_mode="HTML",
                reply_markup=build_wizard_step_keyboard(state),
            )
        if has_debt:
            state.step = "due_date"
            return ServiceResult(
                text=format_wizard_step_prompt(state),
                ok=True,
                parse_mode="HTML",
                reply_markup=build_wizard_step_keyboard(state),
            )
        return self._finalize_order_wizard(user_id, state)

    def _next_step_after_contact(self, user_id: int, state: OrderWizardState) -> ServiceResult:
        has_debt = state.initial_payment is None or (
            state.total_amount is not None and state.initial_payment < state.total_amount
        )
        if has_debt:
            state.step = "due_date"
            return ServiceResult(
                text=format_wizard_step_prompt(state),
                ok=True,
                parse_mode="HTML",
                reply_markup=build_wizard_step_keyboard(state),
            )
        return self._finalize_order_wizard(user_id, state)

    def handle_order_wizard_client_pick(self, user_id: int, client_id: int) -> ServiceResult:
        state = self.order_wizards.get(user_id)
        if state is None:
            return self.start_order_wizard(user_id)
        member = self.repo.get_member(user_id)
        cid = member.company_id if member else 1
        client = self.repo.get_client(client_id, company_id=cid)
        if client is None:
            return ServiceResult(
                text="❌ Mijoz topilmadi." if state.lang == "uz" else "❌ Клиент не найден.",
                ok=False,
            )
        state.client_id = client.id
        state.client_name = client.name
        state.client_has_contact = bool(client.phone or client.telegram_username)
        state.step = "title"
        self.order_wizards.touch(user_id)
        return ServiceResult(
            text=format_wizard_step_prompt(state),
            ok=True,
            parse_mode="HTML",
            reply_markup=build_wizard_step_keyboard(state),
        )

    def handle_order_wizard_skip(self, user_id: int) -> ServiceResult:
        state = self.order_wizards.get(user_id)
        if state is None:
            lang = self._user_lang(user_id)
            return ServiceResult(
                text="ℹ️ Faol buyurtma yaratish jarayoni yo'q." if lang == "uz" else "ℹ️ Нет активного создания заказа.",
                ok=False,
            )
        self.order_wizards.touch(user_id)
        if state.step == "initial_payment":
            state.initial_payment = None
            return self._next_step_after_initial_payment(user_id, state)
        if state.step == "contact":
            return self._next_step_after_contact(user_id, state)
        if state.step == "due_date":
            state.due_date = None
            return self._finalize_order_wizard(user_id, state)
        return ServiceResult(
            text=(
                "⚠️ Bu maydon majburiy, iltimos qiymatini yozing."
                if state.lang == "uz"
                else "⚠️ Это обязательное поле, введите значение."
            ),
            ok=False,
            reply_markup=build_wizard_step_keyboard(state),
        )

    def handle_order_wizard_cancel(self, user_id: int) -> ServiceResult:
        lang = self._user_lang(user_id)
        self.order_wizards.clear(user_id)
        return ServiceResult(
            text=(
                "❌ Buyurtma qo'shish bekor qilindi."
                if lang == "uz"
                else "❌ Добавление заказа отменено."
            ),
            ok=True,
            reply_markup=build_orders_action_keyboard(lang),
        )

    def _advance_order_wizard_text(self, user_id: int, stripped: str) -> ServiceResult:
        state = self.order_wizards.get(user_id)
        assert state is not None
        is_uz = state.lang == "uz"
        if is_cancel_reply(stripped):
            return self.handle_order_wizard_cancel(user_id)

        self.order_wizards.touch(user_id)

        if state.step == "client":
            member = self.repo.get_member(user_id)
            cid = member.company_id if member else 1
            if not stripped:
                return ServiceResult(
                    text="❓ Mijoz ismini yozing." if is_uz else "❓ Напишите имя клиента.",
                    ok=False,
                    reply_markup=build_wizard_step_keyboard(state, self.repo.list_clients(company_id=cid)[:6]),
                )
            matches = self.service._find_client_matches(client_name=stripped, company_id=cid)
            if len(matches) == 1:
                state.client_id = matches[0].id
                state.client_name = matches[0].name
                state.client_has_contact = bool(matches[0].phone or matches[0].telegram_username)
            else:
                state.client_id = None
                state.client_name = stripped
                state.client_has_contact = False
            state.step = "title"
            return ServiceResult(
                text=format_wizard_step_prompt(state),
                ok=True,
                parse_mode="HTML",
                reply_markup=build_wizard_step_keyboard(state),
            )

        if state.step == "title":
            if not stripped:
                return ServiceResult(
                    text="❓ Buyurtma nomini yozing." if is_uz else "❓ Укажите название заказа.",
                    ok=False,
                    reply_markup=build_wizard_step_keyboard(state),
                )
            state.title = stripped
            state.step = "total_amount"
            return ServiceResult(
                text=format_wizard_step_prompt(state),
                ok=True,
                parse_mode="HTML",
                reply_markup=build_wizard_step_keyboard(state),
            )

        if state.step == "total_amount":
            amt, curr, _ = parse_payment_and_source(stripped, state.default_currency)
            if amt is None or amt <= 0:
                return ServiceResult(
                    text=(
                        "❌ Summani tushunmadim. Masalan: <code>1000$</code> yoki <code>5000000</code>"
                        if is_uz
                        else "❌ Не удалось распознать сумму. Например: <code>1000$</code> или <code>5000000</code>"
                    ),
                    ok=False,
                    parse_mode="HTML",
                    reply_markup=build_wizard_step_keyboard(state),
                )
            state.total_amount = amt
            state.currency = curr or state.default_currency
            state.step = "initial_payment"
            return ServiceResult(
                text=format_wizard_step_prompt(state),
                ok=True,
                parse_mode="HTML",
                reply_markup=build_wizard_step_keyboard(state),
            )

        if state.step == "initial_payment":
            if is_skip_reply(stripped) or stripped in ("0", "0.00"):
                state.initial_payment = None
                return self._next_step_after_initial_payment(user_id, state)
            amt, _, src = parse_payment_and_source(stripped, state.currency or state.default_currency)
            if amt is None:
                return ServiceResult(
                    text=(
                        "❌ Oldindan to'lov summasini tushunmadim (masalan <code>300$ karta</code>) yoki «Oldindan to'lovsiz» tugmasini bosing."
                        if is_uz
                        else "❌ Не понял сумму предоплаты (например <code>300$ карта</code>) или нажмите «Без предоплаты»."
                    ),
                    ok=False,
                    parse_mode="HTML",
                    reply_markup=build_wizard_step_keyboard(state),
                )
            if state.total_amount is not None and amt > state.total_amount:
                return ServiceResult(
                    text=(
                        "❌ Oldindan to'lov umumiy summadan katta bo'lishi mumkin emas."
                        if is_uz
                        else "❌ Предоплата не может быть больше общей суммы заказа."
                    ),
                    ok=False,
                    reply_markup=build_wizard_step_keyboard(state),
                )
            state.initial_payment = amt if amt > 0 else None
            if src:
                state.source = src
            return self._next_step_after_initial_payment(user_id, state)

        if state.step == "contact":
            if is_skip_reply(stripped):
                return self._next_step_after_contact(user_id, state)
            phone, username = parse_contact_input(stripped)
            if not phone and not username:
                return ServiceResult(
                    text=(
                        "❌ Telefon raqami (masalan <code>+998901234567</code>) yoki <code>@username</code> yozing, yoki «O'tkazib yuborish» tugmasini bosing."
                        if is_uz
                        else "❌ Введите телефон (например <code>+998901234567</code>) или <code>@username</code>, либо нажмите «Пропустить»."
                    ),
                    ok=False,
                    parse_mode="HTML",
                    reply_markup=build_wizard_step_keyboard(state),
                )
            state.client_phone = phone
            state.client_username = username
            return self._next_step_after_contact(user_id, state)

        # due_date
        if is_skip_reply(stripped):
            state.due_date = None
            return self._finalize_order_wizard(user_id, state)
        due = parse_due_date_input(stripped)
        if not due:
            return ServiceResult(
                text=(
                    "❌ Sanani tushunmadim. Masalan: <code>20.12.2026</code> yoki «O'tkazib yuborish» tugmasini bosing."
                    if is_uz
                    else "❌ Не понял дату. Например: <code>20.12.2026</code> или нажмите «Пропустить»."
                ),
                ok=False,
                parse_mode="HTML",
                reply_markup=build_wizard_step_keyboard(state),
            )
        state.due_date = due
        return self._finalize_order_wizard(user_id, state)

    def build_delete_order_menu(self, user_id: int) -> ServiceResult:
        member = self.repo.get_member(user_id)
        if member is None or not member.is_active:
            return ServiceResult(text=t("access_denied", "ru"), ok=False)
        lang = normalize_lang(member.language)
        is_uz = lang == "uz"
        cid = member.company_id
        if member.role == "owner":
            deals = self.repo.list_deals(only_open=True, company_id=cid)
        else:
            deals = self.repo.list_deals(reported_by=user_id, only_open=True, company_id=cid)
        if not deals:
            return ServiceResult(
                text=(
                    "ℹ️ O'chirish uchun ochiq buyurtmalar yo'q."
                    if is_uz
                    else "ℹ️ Нет открытых заказов, доступных для удаления."
                ),
                ok=True,
                reply_markup=build_orders_action_keyboard(lang),
            )
        clients_map = {c.id: c.name for c in self.repo.list_clients(company_id=cid)}
        return ServiceResult(
            text=(
                "🗑 <b>Qaysi buyurtmani o'chirmoqchisiz?</b>\nTugmani bosing:"
                if is_uz
                else "🗑 <b>Какой заказ удалить?</b>\nНажмите на нужный заказ:"
            ),
            ok=True,
            parse_mode="HTML",
            reply_markup=build_delete_order_list_keyboard(deals, clients_map, lang=lang),
        )

    def build_delete_order_confirm(self, user_id: int, deal_id: int) -> ServiceResult:
        member = self.repo.get_member(user_id)
        if member is None or not member.is_active:
            return ServiceResult(text=t("access_denied", "ru"), ok=False)
        lang = normalize_lang(member.language)
        is_uz = lang == "uz"
        cid = member.company_id
        deal = self.repo.get_deal(deal_id, company_id=cid)
        if deal is None or deal.status == "cancelled":
            return ServiceResult(
                text=(
                    f"❌ Faol buyurtma #{deal_id} topilmadi."
                    if is_uz
                    else f"❌ Активный заказ #{deal_id} не найден."
                ),
                ok=False,
                reply_markup=build_orders_action_keyboard(lang),
            )
        if member.role != "owner" and deal.reported_by != member.telegram_id:
            return ServiceResult(
                text=(
                    "⛔ Siz faqat o'zingiz kiritgan buyurtmalarni o'chira olasiz."
                    if is_uz
                    else "⛔ Вы можете удалять только собственные заказы."
                ),
                ok=False,
            )
        client = self.repo.get_client(deal.client_id, company_id=cid)
        c_name = html.escape(client.name if client else f"#{deal.client_id}")
        title_esc = html.escape(deal.title)
        tot_s = format_money(deal.total_amount, deal.currency)
        rem_s = format_money(deal.remaining_amount, deal.currency)
        text = (
            f"⚠️ <b>Buyurtma #{deal.id} ni o'chirishni tasdiqlang</b>\n"
            f"• Mijoz: <b>{c_name}</b>\n"
            f"• Buyurtma: «{title_esc}»\n"
            f"• Summa: {tot_s} (qoldiq: {rem_s})\n\n"
            "Bog'langan to'lovlar ham bekor qilinadi."
            if is_uz
            else f"⚠️ <b>Подтвердите удаление заказа #{deal.id}</b>\n"
            f"• Клиент: <b>{c_name}</b>\n"
            f"• Заказ: «{title_esc}»\n"
            f"• Сумма: {tot_s} (остаток: {rem_s})\n\n"
            "Привязанные оплаты тоже будут отменены."
        )
        return ServiceResult(
            text=text,
            ok=True,
            parse_mode="HTML",
            reply_markup=build_delete_order_confirm_keyboard(deal.id, lang=lang),
        )

    def execute_delete_order_button(self, user_id: int, deal_id: int) -> ServiceResult:
        lang = self._user_lang(user_id)
        res = self.service.cancel_deal(
            user_id=user_id,
            deal_id=deal_id,
            raw_message=f"[button] cancel_deal #{deal_id}",
        )
        res.reply_markup = build_orders_action_keyboard(lang, include_list=True)
        return res

    # ---- Interactive Clickable Clients List ----

    def build_clients_list_result(self, user_id: int, page: int = 0) -> ServiceResult:
        member = self.repo.get_member(user_id)
        if member is None or not member.is_active:
            return ServiceResult(text=t("access_denied", "ru"), ok=False)
        lang = normalize_lang(member.language)
        is_uz = lang == "uz"
        cid = member.company_id
        clients = self.repo.list_clients(company_id=cid)
        if not clients:
            return ServiceResult(
                text=(
                    "👥 Hozircha mijozlar ro'yxati bo'sh.\n"
                    "Yangi buyurtma qo'shing yoki Excel fayl yuboring."
                    if is_uz
                    else "👥 Список клиентов пока пуст.\n"
                    "Добавьте первый заказ или отправьте Excel-файл."
                ),
                ok=True,
                reply_markup=build_orders_action_keyboard(lang),
            )

        open_deals = self.repo.list_deals(only_open=True, company_id=cid)
        debt_by_client: dict[int, dict[str, Any]] = {}
        for d in open_deals:
            per_curr = debt_by_client.setdefault(d.client_id, {})
            per_curr[d.currency] = per_curr.get(d.currency, 0) + d.remaining_amount
        debt_labels = {
            cid: ", ".join(format_money(val, curr) for curr, val in sorted(cmap.items()) if val > 0)
            for cid, cmap in debt_by_client.items()
        }
        debt_labels = {cid: lbl for cid, lbl in debt_labels.items() if lbl}

        kb, safe_page, total_pages = build_clients_list_keyboard(
            clients,
            debt_labels,
            page=page,
            lang=lang,
        )
        page_note = f" ({safe_page + 1}/{total_pages})" if total_pages > 1 else ""
        text = (
            f"👥 <b>Mijozlar ro'yxati ({len(clients)}){page_note}</b>\n"
            "To'liq ma'lumot va kontaktlarni ko'rish uchun mijoz ustiga bosing:"
            if is_uz
            else f"👥 <b>Список клиентов ({len(clients)}){page_note}</b>\n"
            "Нажмите на любого клиента, чтобы открыть его полную карточку и контакты:"
        )
        return ServiceResult(text=text, ok=True, parse_mode="HTML", reply_markup=kb)

    def show_client_card_from_list(self, user_id: int, client_id: int, back_page: int = 0) -> ServiceResult:
        member = self.repo.get_member(user_id)
        if member is None or not member.is_active:
            return ServiceResult(text=t("access_denied", "ru"), ok=False)
        lang = normalize_lang(member.language)
        is_uz = lang == "uz"
        cid = member.company_id
        client = self.repo.get_client(client_id, company_id=cid)
        if client is None:
            return ServiceResult(
                text=(
                    f"❌ Mijoz #{client_id} topilmadi."
                    if is_uz
                    else f"❌ Клиент #{client_id} не найден."
                ),
                ok=False,
                reply_markup=build_orders_action_keyboard(lang),
            )

        self.service.log_query(user_id, f"[button] client #{client.id}", "show_client_card", f"Карточка клиента #{client.id}")
        res = self._render_client_card_result(user_id, client)
        open_deals = self.repo.list_deals(client_id=client.id, only_open=True, company_id=cid)
        if open_deals:
            prefill = build_debt_sms_template(
                client.name,
                open_deals[0].title,
                format_money(open_deals[0].remaining_amount, open_deals[0].currency),
                lang=lang,
            )
        else:
            prefill = build_general_sms_template(client.name, lang=lang)
        contact_kb = build_contact_keyboard(
            target_kind="client",
            target_id=client.id,
            phone=client.phone,
            username=client.telegram_username,
            whatsapp_phone=client.whatsapp_phone,
            prefill_text=prefill,
            sms_enabled=self.sms_provider.enabled,
            lang=lang,
        )
        rows = list(contact_kb.inline_keyboard) if contact_kb is not None else []
        rows.append(
            [
                InlineKeyboardButton(
                    text="🖼 Rasm kartochka" if is_uz else "🖼 Карточка картинкой",
                    callback_data=f"client:visual:{client.id}",
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text="➕ Shu mijozga buyurtma" if is_uz else "➕ Заказ этому клиенту",
                    callback_data=f"client:add_order:{client.id}",
                ),
                InlineKeyboardButton(
                    text="↩️ Mijozlar ro'yxati" if is_uz else "↩️ К списку клиентов",
                    callback_data=f"clients:list:{back_page}",
                ),
            ]
        )
        res.reply_markup = InlineKeyboardMarkup(inline_keyboard=rows)
        return res

    # ---- Visual Charts & Dashboards (PNG) ----

    def build_visual_dashboard_result(
        self,
        user_id: int,
        *,
        view: str = "dashboard",
        month: str | None = None,
        currency: str | None = None,
    ) -> ServiceResult:
        member = self.repo.get_member(user_id)
        if member is None or not member.is_active:
            return ServiceResult(text=t("access_denied", "ru"), ok=False)
        lang = normalize_lang(member.language)
        is_uz = lang == "uz"
        cid = member.company_id
        target_month = month or self.service.current_month(company_id=cid)
        report = build_finance_report(
            self.repo,
            scope="general",
            period_label=target_month,
            month=target_month,
            company_id=cid,
            lang=lang,
        )
        all_currs = sorted(
            set(report.income_by_currency)
            | set(report.expense_by_currency)
            | {d.currency for d in report.open_deals}
        )
        self.settings.finance_reports_dir.mkdir(parents=True, exist_ok=True)
        stamp = secrets.token_hex(3)

        if view == "debts":
            out_path = render_debts_chart_png(
                company_name=report.company_name,
                open_deals=report.open_deals,
                client_labels=report.client_labels,
                output_path=self.settings.finance_reports_dir / f"{target_month}_debts_{stamp}.png",
                font_dir=self.settings.pdf_font_dir,
                lang=lang,
            )
            self.service.log_query(user_id, "/charts debts", "visual_dashboard", f"Визуальный график долгов ({len(report.open_deals)})")
            caption = (
                f"⏳ <b>Qarzlar va ochiq buyurtmalar grafigi</b> ({report.company_name})"
                if is_uz
                else f"⏳ <b>Визуальный график долгов и заказов</b> ({report.company_name})"
            )
            return ServiceResult(
                text=caption,
                photo_paths=[out_path],
                ok=True,
                parse_mode="HTML",
                reply_markup=build_charts_keyboard(lang=lang, currencies=all_currs),
            )

        active_curr = currency.upper() if currency else (all_currs[0] if len(all_currs) == 1 else None)
        out_path = render_finance_dashboard_png(
            report,
            self.settings.finance_reports_dir / f"{target_month}_dashboard_{stamp}.png",
            font_dir=self.settings.pdf_font_dir,
            lang=lang,
            currency=active_curr,
        )
        self.service.log_query(user_id, "/charts", "visual_dashboard", f"Визуальный финансовый дашборд за {target_month}")
        caption = (
            f"📈 <b>Moliyaviy vizual dashbord</b> — {html.escape(report.company_name)} ({target_month})"
            if is_uz
            else f"📈 <b>Визуальный финансовый дашборд</b> — {html.escape(report.company_name)} ({target_month})"
        )
        return ServiceResult(
            text=caption,
            photo_paths=[out_path],
            ok=True,
            parse_mode="HTML",
            reply_markup=build_charts_keyboard(lang=lang, currencies=all_currs, active_currency=active_curr),
        )

    def build_visual_client_card_result(self, user_id: int, client_id: int) -> ServiceResult:
        member = self.repo.get_member(user_id)
        if member is None or not member.is_active:
            return ServiceResult(text=t("access_denied", "ru"), ok=False)
        lang = normalize_lang(member.language)
        is_uz = lang == "uz"
        cid = member.company_id
        client = self.repo.get_client(client_id, company_id=cid)
        if client is None:
            return ServiceResult(
                text=f"❌ Mijoz #{client_id} topilmadi." if is_uz else f"❌ Клиент #{client_id} не найден.",
                ok=False,
            )
        summary = self.service.get_client_summary(user_id, client.id)
        self.settings.finance_reports_dir.mkdir(parents=True, exist_ok=True)
        out_path = render_client_card_png(
            client=client,
            stats=summary,
            output_path=self.settings.finance_reports_dir / f"client_{client.id}_{secrets.token_hex(3)}.png",
            font_dir=self.settings.pdf_font_dir,
            lang=lang,
        )
        caption = (
            f"🖼 <b>Mijoz kartochkasi: {html.escape(client.name)}</b>"
            if is_uz
            else f"🖼 <b>Визуальная карточка клиента: {html.escape(client.name)}</b>"
        )
        return ServiceResult(
            text=caption,
            client_card=client,
            photo_paths=[out_path],
            ok=True,
            parse_mode="HTML",
        )

    def start_order_wizard_for_client(self, user_id: int, client_id: int) -> ServiceResult:
        member = self.repo.get_member(user_id)
        if member is None or not member.is_active:
            return ServiceResult(text=t("access_denied", "ru"), ok=False)
        self.start_order_wizard(user_id)
        return self.handle_order_wizard_client_pick(user_id, client_id)

    def _handle_export(
        self,
        user_id: int,
        payload: dict[str, Any],
        raw_message: str,
    ) -> ServiceResult:
        actor = self.repo.get_member(user_id)
        cid = actor.company_id if actor else 1
        scope = str(payload.get("scope") or "general").strip().lower()
        fmt = str(payload.get("format") or "pdf").strip().lower()
        month = payload.get("month") or self.service.current_month(company_id=cid)

        if scope == "audit":
            return self.service.get_audit_files(user_id=user_id, month=month, raw_message=raw_message)

        client_id = _parse_optional_int(payload.get("client_id"))
        if scope == "client_statement" and client_id is None:
            c_name = payload.get("client_name")
            if not c_name:
                return ServiceResult(text="❓ Укажите имя клиента для выгрузки акта сверки.", ok=False)
            matches = self.service._find_client_matches(
                client_name=str(c_name),
                client_phone=payload.get("client_phone"),
                client_username=payload.get("client_username"),
                company_id=cid,
            )
            if not matches:
                return ServiceResult(text=f"❌ Клиент «{c_name}» не найден.", ok=False)
            if len(matches) > 1:
                return self.service._build_client_disambiguation(
                    user_id=user_id,
                    action="export_client_statement",
                    payload={"scope": "client_statement", "format": fmt, "month": month},
                    matches=matches,
                    raw_message=raw_message,
                )
            client_id = matches[0].id

        lang = self._user_lang(user_id)
        report_scope = scope if scope in ("general", "personal", "client_statement") else "general"
        report = build_finance_report(
            self.repo,
            scope=report_scope,  # type: ignore[arg-type]
            period_label=month,
            month=month,
            user_id=user_id if report_scope == "personal" else None,
            client_id=client_id,
            company_id=cid,
            lang=lang,
        )

        self.settings.finance_reports_dir.mkdir(parents=True, exist_ok=True)
        stamp = secrets.token_hex(3)
        base_name = f"{month}_{report_scope}_{stamp}"
        if fmt in ("xlsx", "excel"):
            out_path = export_finance_excel(report, self.settings.finance_reports_dir / f"{base_name}.xlsx", lang=lang)
        elif fmt == "csv":
            out_path = export_finance_csv(report, self.settings.finance_reports_dir / f"{base_name}.csv", lang=lang)
        else:
            out_path = export_finance_pdf(
                report,
                self.settings.finance_reports_dir / f"{base_name}.pdf",
                font_dir=self.settings.pdf_font_dir,
                lang=lang,
            )

        self.service.log_query(
            user_id=user_id,
            raw_message=raw_message,
            intent="export_document",
            summary=f"Экспорт {report_scope} ({fmt}) за {month} → {out_path.name}",
        )
        ready_msg = (
            f"📄 Tayyor! Faylni yuborayapman: {report.title} ({month})."
            if lang == "uz"
            else f"📄 Готово! Отправляю файл: {report.title} ({month})."
        )
        return ServiceResult(
            text=ready_msg,
            export_paths=[out_path],
            ok=True,
        )

    def _client_exists_with_contact(self, payload: dict[str, Any], *, company_id: int | None = None) -> bool:
        c_id = _parse_optional_int(payload.get("client_id"))
        if c_id is not None:
            c = self.repo.get_client(c_id, company_id=company_id)
            return bool(c and (c.phone or c.telegram_username))
        c_name = str(payload.get("client_name") or "").strip()
        if not c_name:
            return False
        matches = self.service._find_client_matches(
            client_name=c_name,
            client_phone=payload.get("client_phone"),
            client_username=payload.get("client_username"),
            company_id=company_id,
        )
        return len(matches) == 1 and bool(matches[0].phone or matches[0].telegram_username)

    def _execute_deal(self, user_id: int, p: dict[str, Any], raw_message: str) -> ServiceResult:
        return self.service.create_deal(
            user_id=user_id,
            title=str(p["title"]),
            total_amount=str(p["total_amount"]),
            currency=p.get("currency"),
            client_id=_parse_optional_int(p.get("client_id")),
            client_name=p.get("client_name"),
            client_phone=p.get("client_phone"),
            client_username=p.get("client_username"),
            initial_payment=str(p["initial_payment"]) if p.get("initial_payment") not in (None, "") else None,
            source=str(p.get("source") or "наличные"),
            due_date=p.get("due_date"),
            notes=p.get("notes"),
            raw_message=raw_message,
        )

    def _execute_transaction(self, user_id: int, p: dict[str, Any], raw_message: str) -> ServiceResult:
        kind = "expense" if str(p.get("kind", "")).lower() == "expense" else "income"
        return self.service.record_transaction(
            user_id=user_id,
            kind=kind,
            amount=str(p["amount"]),
            currency=p.get("currency"),
            source=str(p.get("source") or "наличные"),
            category=str(p.get("category") or ("оплата" if kind == "income" else "расход")),
            client_id=_parse_optional_int(p.get("client_id")),
            client_name=p.get("client_name"),
            client_phone=p.get("client_phone"),
            client_username=p.get("client_username"),
            deal_id=_parse_optional_int(p.get("deal_id")),
            comment=p.get("comment"),
            tx_date=p.get("tx_date"),
            raw_message=raw_message,
        )

    async def handle_user_input(
        self,
        user_id: int,
        full_name: str,
        username: str | None,
        text: str,
        attachment_path: Path | None = None,
    ) -> ServiceResult:
        res = await self._handle_user_input_inner(
            user_id=user_id,
            full_name=full_name,
            username=username,
            text=text,
            attachment_path=attachment_path,
        )
        member = self.repo.get_member(user_id)
        if member is not None and member.is_active:
            self.memory.add(user_id, "user", text.strip() or "(attachment)")
            self.memory.add(user_id, "bot", res.text)
        return res

    async def _handle_user_input_inner(
        self,
        user_id: int,
        full_name: str,
        username: str | None,
        text: str,
        attachment_path: Path | None = None,
    ) -> ServiceResult:
        member = self.repo.get_member(user_id)
        if member is None or not member.is_active:
            return ServiceResult(text=t("access_denied", "ru"), ok=False)

        lang = normalize_lang(member.language)
        cid = member.company_id
        stripped = text.strip()

        # Active button-driven Add Order wizard handles text directly (zero AI latency)
        if self.order_wizards.get(user_id) is not None:
            return self._advance_order_wizard_text(user_id, stripped)

        # Numeric reply to active disambiguation skips AI entirely
        if stripped.isdigit() and self.service.disambiguation.get(user_id) is not None:
            return self._resolve_user_disambiguation(user_id, int(stripped))

        # Check pending clarification draft (cancel or skip optional fields without extra AI call)
        pending_draft_obj = self.clarifications.get(user_id)
        if pending_draft_obj is not None:
            if is_cancel_reply(stripped):
                self.clarifications.clear(user_id)
                return ServiceResult(text=t("draft_cancelled", lang), ok=True)
            if is_skip_reply(stripped) and not pending_draft_obj.missing_required:
                self.clarifications.pop(user_id)
                if pending_draft_obj.intent == "create_deal":
                    return self._execute_deal(user_id, pending_draft_obj.payload, pending_draft_obj.raw_message)
                if pending_draft_obj.intent == "record_transaction":
                    return self._execute_transaction(user_id, pending_draft_obj.payload, pending_draft_obj.raw_message)

        company = self.repo.get_company(company_id=cid)
        default_curr = company.default_currency if company else "UZS"
        clients_ctx, deals_ctx, members_ctx, txs_ctx = self._build_safe_ai_context(company_id=cid)
        history_ctx = self.memory.get_history(user_id)
        draft_ctx = (
            {
                "intent": pending_draft_obj.intent,
                "payload": pending_draft_obj.payload,
                "missing_fields": pending_draft_obj.missing_required + pending_draft_obj.missing_optional,
            }
            if pending_draft_obj is not None
            else None
        )

        try:
            dispatch = await self.ai_provider.dispatch(
                user_text=stripped or "(Вложение без текста)",
                today_iso=self.service.current_date(company_id=cid),
                default_currency=default_curr,
                clients_ctx=clients_ctx,
                deals_ctx=deals_ctx,
                members_ctx=members_ctx,
                recent_transactions=txs_ctx,
                recent_history=history_ctx,
                attachment_path=attachment_path,
                user_lang=lang,
                pending_draft=draft_ctx,
            )
        except AIProviderError as exc:
            self.service.log_query(user_id, stripped, "ai_error", f"Ошибка ИИ: {exc}")
            return ServiceResult(
                text=f"⚠️ Не удалось разобрать сообщение ({exc}). Попробуйте сформулировать короче или текстом.",
                ok=False,
            )

        if dispatch.decision == "reject":
            return self.service.record_blocked_offtopic(user_id, stripped)

        intent = dispatch.intent
        p = dispatch.payload or {}

        if intent == "set_language":
            new_lang = normalize_lang(str(p.get("language") or "ru"))
            self.repo.set_member_language(user_id, new_lang)
            await self._sync_chat_commands(user_id, new_lang)
            self.service.log_query(user_id, stripped, "set_language", f"Язык изменён на {new_lang}")
            return ServiceResult(text=t("lang_switched", new_lang), ok=True)

        if intent == "clarify" or intent is None:
            q = dispatch.clarify_question or (
                "Iltimos, summa va operatsiya mazmunini aniqlashtiring."
                if lang == "uz"
                else "Уточните, пожалуйста, сумму и суть операции."
            )
            self.service.log_query(user_id, stripped, "clarify", f"Запрошено уточнение: {q}")
            return ServiceResult(text=f"❓ {q}", ok=True)

        if intent == "record_transaction":
            missing_req, missing_opt = find_missing_transaction_fields(p)
            if missing_req:
                pending = PendingClarification(
                    user_id=user_id,
                    intent="record_transaction",
                    payload=dict(p),
                    missing_required=missing_req,
                    missing_optional=missing_opt,
                    raw_message=(
                        f"{pending_draft_obj.raw_message} | {stripped}"
                        if pending_draft_obj is not None
                        else stripped
                    ),
                    lang=lang,
                )
                self.clarifications.put(pending)
                self.service.log_query(user_id, stripped, "clarify", f"Уточнение операции: {missing_req + missing_opt}")
                return ServiceResult(text=format_clarification_prompt(pending), ok=True)
            self.clarifications.clear(user_id)
            return self._execute_transaction(user_id, p, stripped)

        if intent == "create_deal":
            missing_req, missing_opt = find_missing_deal_fields(
                p,
                existing_client_has_contact=self._client_exists_with_contact(p, company_id=cid),
            )
            if missing_req or missing_opt:
                pending = PendingClarification(
                    user_id=user_id,
                    intent="create_deal",
                    payload=dict(p),
                    missing_required=missing_req,
                    missing_optional=missing_opt,
                    raw_message=(
                        f"{pending_draft_obj.raw_message} | {stripped}"
                        if pending_draft_obj is not None
                        else stripped
                    ),
                    lang=lang,
                )
                self.clarifications.put(pending)
                self.service.log_query(user_id, stripped, "clarify", f"Уточнение заказа: {missing_req + missing_opt}")
                return ServiceResult(text=format_clarification_prompt(pending), ok=True)
            self.clarifications.clear(user_id)
            return self._execute_deal(user_id, p, stripped)

        if intent == "cancel_deal":
            deal_id = _parse_optional_int(p.get("deal_id") or p.get("id"))
            if deal_id is None:
                return ServiceResult(
                    text=(
                        "❓ Qaysi buyurtmani bekor qilish kerak? Buyurtma raqamini (#ID) yozing."
                        if lang == "uz"
                        else "❓ Какой заказ отменить? Укажите номер (#ID) заказа."
                    ),
                    ok=False,
                )
            return self.service.cancel_deal(user_id=user_id, deal_id=deal_id, raw_message=stripped)

        if intent == "record_deal_payment":
            if not p.get("amount"):
                return ServiceResult(text="❓ Укажите сумму доплаты.", ok=False)
            return self.service.record_deal_payment(
                user_id=user_id,
                amount=str(p["amount"]),
                currency=p.get("currency"),
                source=str(p.get("source") or "наличные"),
                deal_id=_parse_optional_int(p.get("deal_id")),
                client_id=_parse_optional_int(p.get("client_id")),
                client_name=p.get("client_name"),
                client_phone=p.get("client_phone"),
                client_username=p.get("client_username"),
                comment=p.get("comment"),
                raw_message=stripped,
            )

        if intent == "edit_or_cancel_transaction":
            tx_id = _parse_optional_int(p.get("tx_id"))
            if tx_id is None:
                return ServiceResult(text="❓ Укажите корректный номер (#ID) операции.", ok=False)
            action = str(p.get("action") or "").strip().lower()
            if action in ("cancel", "delete", "remove"):
                return self.service.cancel_transaction(user_id=user_id, tx_id=tx_id, raw_message=stripped)
            if action in ("edit", "update") or any(
                p.get(k) not in (None, "") for k in ("amount", "currency", "source", "category", "comment", "tx_date")
            ):
                return self.service.edit_transaction(
                    user_id=user_id,
                    tx_id=tx_id,
                    amount=p.get("amount"),
                    currency=p.get("currency"),
                    source=p.get("source"),
                    category=p.get("category"),
                    comment=p.get("comment"),
                    tx_date=p.get("tx_date"),
                    raw_message=stripped,
                )
            return ServiceResult(
                text=f"❓ Уточните, что нужно сделать с операцией #{tx_id}: отменить её или изменить сумму/комментарий?",
                ok=False,
            )

        if intent == "upsert_client":
            if not p.get("name"):
                return ServiceResult(text="❓ Укажите имя клиента.", ok=False)
            return self.service.upsert_client(
                user_id=user_id,
                name=str(p["name"]),
                client_id=_parse_optional_int(p.get("client_id")),
                company_name=p.get("company_name"),
                phone=p.get("phone"),
                telegram_username=p.get("telegram_username"),
                whatsapp_phone=p.get("whatsapp_phone"),
                notes=p.get("notes"),
                raw_message=stripped,
            )

        if intent == "list_clients":
            self.service.log_query(user_id, stripped, "list_clients", "Запрошен список клиентов")
            return self.build_clients_list_result(user_id, page=0)

        if intent == "show_client_card":
            c_id = _parse_optional_int(p.get("client_id"))
            c_name = p.get("client_name")
            if c_id is not None:
                client = self.repo.get_client(c_id, company_id=cid)
                if not client:
                    return ServiceResult(text=f"❌ Клиент #{c_id} не найден.", ok=False)
                self.service.log_query(user_id, stripped, intent, f"Просмотр карточки клиента #{client.id}")
                return self._render_client_card_result(user_id, client)
            if not c_name:
                return ServiceResult(text="❓ Укажите имя клиента для поиска карточки.", ok=False)
            matches = self.service._find_client_matches(
                client_name=str(c_name),
                client_phone=p.get("client_phone"),
                client_username=p.get("client_username"),
                company_id=cid,
            )
            if not matches:
                return ServiceResult(text=f"❌ Клиент «{c_name}» не найден.", ok=False)
            if len(matches) > 1:
                return self.service._build_client_disambiguation(
                    user_id=user_id,
                    action="show_client_card",
                    payload={},
                    matches=matches,
                    raw_message=stripped,
                )
            self.service.log_query(user_id, stripped, intent, f"Просмотр карточки клиента #{matches[0].id}")
            return self._render_client_card_result(user_id, matches[0])

        if intent == "show_member_card":
            m_id = _parse_optional_int(p.get("member_id"))
            m_name = p.get("member_name")
            target: Member | None = None
            if m_id is not None:
                target = self.repo.get_member(m_id, company_id=cid)
            elif m_name:
                matches = self.repo.find_members_by_normalized_name(
                    normalize_name(str(m_name)), active_only=True, company_id=cid
                )
                if len(matches) > 1:
                    options = [
                        DisambiguationOption(
                            entity_id=m.telegram_id,
                            label=format_person_label(m.full_name, m.phone, m.username, has_duplicate=True),
                        )
                        for m in matches
                    ]
                    pending = PendingDisambiguation(
                        user_id=user_id,
                        entity_kind="member",
                        action="show_member_card",
                        payload={},
                        options=options,
                        raw_message=stripped,
                    )
                    self.service.disambiguation.put(pending)
                    lines = ["🔎 Найдено несколько участников с таким именем. Выберите нужного:"]
                    for idx, opt in enumerate(options, start=1):
                        lines.append(f"{idx}) {opt.label}")
                    return ServiceResult(text="\n".join(lines), disambiguation=pending, ok=True)
                target = matches[0] if matches else None
            else:
                target = member
            if target is None:
                return ServiceResult(text="❌ Участник не найден.", ok=False)
            self.service.log_query(user_id, stripped, intent, f"Просмотр карточки участника {target.full_name}")
            return self._render_member_card_result(user_id, target)

        if intent == "list_debts":
            scope = str(p.get("scope") or "all").lower()
            if scope == "my":
                deals = self.repo.list_deals(reported_by=user_id, only_open=True, company_id=cid)
            elif scope == "client" and p.get("client_name"):
                matches = self.service._find_client_matches(
                    client_name=str(p["client_name"]),
                    client_phone=p.get("client_phone"),
                    client_username=p.get("client_username"),
                    company_id=cid,
                )
                if len(matches) > 1:
                    return self.service._build_client_disambiguation(
                        user_id=user_id,
                        action="list_debts_client",
                        payload={},
                        matches=matches,
                        raw_message=stripped,
                    )
                deals = self.repo.list_deals(client_id=matches[0].id, only_open=True, company_id=cid) if matches else []
            else:
                deals = self.repo.list_deals(only_open=True, company_id=cid)
            self.service.log_query(user_id, stripped, intent, f"Запрошен список долгов ({scope}): {len(deals)}")
            return self._format_debts_result(deals, company_id=cid, lang=lang)

        if intent in ("general_report", "personal_report"):
            date_from = p.get("date_from") or None
            date_to = p.get("date_to") or None
            has_range = bool(date_from or date_to)
            month = None if has_range else (p.get("month") or self.service.current_month(company_id=cid))
            period_label = (
                f"{date_from or '...'} — {date_to or '...'}"
                if has_range
                else str(month)
            )
            rep_scope = "personal" if intent == "personal_report" else "general"
            report = build_finance_report(
                self.repo,
                scope=rep_scope,  # type: ignore[arg-type]
                period_label=period_label,
                month=month,
                date_from=date_from,
                date_to=date_to,
                user_id=user_id if rep_scope == "personal" else None,
                company_id=cid,
                lang=lang,
            )
            self.service.log_query(user_id, stripped, intent, f"Запрошен {rep_scope} отчёт за {period_label}")
            return ServiceResult(text=format_finance_report_text(report, lang=lang), ok=True)

        if intent == "visual_dashboard":
            view = str(p.get("view") or "dashboard").strip().lower()
            return self.build_visual_dashboard_result(
                user_id=user_id,
                view="debts" if view == "debts" else "dashboard",
                month=p.get("month"),
                currency=p.get("currency"),
            )

        if intent == "audit_report":
            return self.service.get_audit_files(user_id=user_id, month=p.get("month"), raw_message=stripped)

        if intent == "export_document":
            return self._handle_export(user_id, p, stripped)

        if intent == "manage_member":
            action = str(p.get("action") or "").strip().lower()
            if action in ("remove", "delete"):
                target_id = _parse_optional_int(p.get("target_member_id"))
                if target_id is not None:
                    return self.service.remove_member(
                        owner_id=user_id,
                        target_member_id=target_id,
                        raw_message=stripped,
                    )
                full_name_q = p.get("full_name") or p.get("member_name")
                if not full_name_q:
                    return ServiceResult(text="❓ Укажите имя или Telegram ID участника, которого нужно удалить.", ok=False)
                matches = self.repo.find_members_by_normalized_name(
                    normalize_name(str(full_name_q)), active_only=True, company_id=cid
                )
                if not matches:
                    return ServiceResult(text=f"❌ Активный участник «{full_name_q}» не найден.", ok=False)
                if len(matches) > 1:
                    options = [
                        DisambiguationOption(
                            entity_id=m.telegram_id,
                            label=format_person_label(m.full_name, m.phone, m.username, has_duplicate=True),
                        )
                        for m in matches
                    ]
                    pending = PendingDisambiguation(
                        user_id=user_id,
                        entity_kind="member",
                        action="remove_member",
                        payload={},
                        options=options,
                        raw_message=stripped,
                    )
                    self.service.disambiguation.put(pending)
                    lines = ["🔎 Найдено несколько участников с таким именем. Выберите, кого удалить:"]
                    for idx, opt in enumerate(options, start=1):
                        lines.append(f"{idx}) {opt.label}")
                    return ServiceResult(text="\n".join(lines), disambiguation=pending, ok=True)
                return self.service.remove_member(
                    owner_id=user_id,
                    target_member_id=matches[0].telegram_id,
                    raw_message=stripped,
                )
            if action in ("invite", "add", ""):
                return self.service.create_invite(
                    owner_id=user_id,
                    full_name=p.get("full_name"),
                    phone=p.get("phone"),
                    position=p.get("position"),
                    raw_message=stripped,
                )
            return ServiceResult(
                text="❓ Уточните действие с участником: пригласить (`/invite`) или удалить.",
                ok=False,
            )

        if intent == "update_company_settings":
            return self.service.update_company_settings(
                owner_id=user_id,
                name=p.get("name"),
                default_currency=p.get("default_currency"),
                reminder_time=p.get("reminder_time"),
                raw_message=stripped,
            )

        return ServiceResult(text="❓ Не удалось определить действие. Уточните запрос по бухгалтерии.", ok=False)

    async def _send_service_result(self, chat_id: int, user_id: int, res: ServiceResult) -> None:
        kb: InlineKeyboardMarkup | None = None
        parse_mode: str | None = res.parse_mode
        actor = self.repo.get_member(user_id)
        lang = actor.language if actor else "ru"

        if res.reply_markup is not None:
            kb = res.reply_markup
        elif res.disambiguation is not None:
            kb = build_disambiguation_keyboard(res.disambiguation)
        elif res.client_card is not None:
            c = res.client_card
            prefill = None
            if res.deal and res.deal.remaining_amount > 0:
                prefill = build_debt_sms_template(
                    c.name, res.deal.title, format_money(res.deal.remaining_amount, res.deal.currency), lang=lang
                )
            else:
                prefill = build_general_sms_template(c.name, lang=lang)
            kb = build_contact_keyboard(
                target_kind="client",
                target_id=c.id,
                phone=c.phone,
                username=c.telegram_username,
                whatsapp_phone=c.whatsapp_phone,
                prefill_text=prefill,
                sms_enabled=self.sms_provider.enabled,
                lang=lang,
            )
            if res.deal is not None and res.deal.status != "cancelled":
                is_uz = normalize_lang(lang) == "uz"
                order_row = [
                    InlineKeyboardButton(
                        text="➕ Buyurtma qo'shish" if is_uz else "➕ Добавить заказ",
                        callback_data="order:add",
                    ),
                    InlineKeyboardButton(
                        text=f"🗑 #{res.deal.id} ni o'chirish" if is_uz else f"🗑 Удалить #{res.deal.id}",
                        callback_data=f"order:del_ask:{res.deal.id}",
                    ),
                ]
                rows = list(kb.inline_keyboard) if kb is not None else []
                rows.append(order_row)
                kb = InlineKeyboardMarkup(inline_keyboard=rows)
        elif res.member_card is not None:
            m = res.member_card
            kb = build_contact_keyboard(
                target_kind="member",
                target_id=m.telegram_id,
                phone=m.phone,
                username=m.username,
                prefill_text=build_general_sms_template(m.full_name, lang=lang),
                sms_enabled=self.sms_provider.enabled,
                lang=lang,
            )

        existing_photos = [p for p in res.photo_paths if p.exists()]
        if len(existing_photos) == 1 and len(res.text) <= 950:
            await self.bot.send_photo(
                chat_id,
                FSInputFile(str(existing_photos[0])),
                caption=res.text,
                parse_mode=parse_mode,
                reply_markup=kb,
            )
        else:
            for p_idx, p_path in enumerate(existing_photos):
                await self.bot.send_photo(chat_id, FSInputFile(str(p_path)))
            chunks = split_message(res.text)
            for idx, chunk in enumerate(chunks):
                is_last = idx == len(chunks) - 1
                await self.bot.send_message(
                    chat_id,
                    chunk,
                    parse_mode=parse_mode,
                    reply_markup=kb if is_last else None,
                )

        for path in res.export_paths:
            if path.exists():
                await self.bot.send_document(chat_id, FSInputFile(str(path)), caption=f"📄 {path.name}")

    def handle_start(
        self,
        *,
        user_id: int,
        full_name: str,
        username: str | None,
        text: str = "/start",
    ) -> ServiceResult:
        self.order_wizards.clear(user_id)
        self._awaiting_company_name.discard(user_id)

        member = self.repo.get_member(user_id)
        if member is not None and member.is_active:
            company = self.repo.get_company(company_id=member.company_id)
            comp_name = company.name if company else f"Компания #{member.company_id}"
            admin_hint = ""
            if self.service.is_super_admin(user_id):
                pending_cnt = len(self.repo.list_company_requests(status="pending"))
                if member.language == "uz":
                    admin_hint = (
                        f"\n\n🛡 <b>Bot administratori:</b> kutilayotgan kompaniya arizalari: <b>{pending_cnt}</b> (/requests)"
                    )
                else:
                    admin_hint = (
                        f"\n\n🛡 <b>Администратор бота:</b> заявок на открытие компаний: <b>{pending_cnt}</b> (<code>/requests</code>)"
                    )

            if member.language == "uz":
                role_uz = "Kompaniya egasi" if member.role == "owner" else "Xodim"
                return ServiceResult(
                    text=(
                        f"👋 <b>{html.escape(comp_name)}</b> — siz <b>{role_uz}</b> sifatida kirdingiz.\n"
                        "Operatsiyalar, mijozlar/qarzlar bo'yicha savollar yozing, <b>Excel (.xlsx/.csv)</b> fayl yuboring yoki pastdagi tugmalardan foydalaning."
                        + admin_hint
                    ),
                    ok=True,
                    parse_mode="HTML",
                    reply_markup=build_orders_action_keyboard("uz", include_list=True),
                )
            role_ru = "Владелец" if member.role == "owner" else "Участник"
            return ServiceResult(
                text=(
                    f"👋 <b>{html.escape(comp_name)}</b> — вы вошли как <b>{role_ru}</b>.\n"
                    "Пишите операции, отправляйте <b>Excel (.xlsx/.csv)</b> таблицы или управляйте заказами кнопками ниже."
                    + admin_hint
                ),
                ok=True,
                parse_mode="HTML",
                reply_markup=build_orders_action_keyboard("ru", include_list=True),
            )

        # User is NOT in any active company yet:
        # Allowed to open a company directly if super-admin, has an admin-granted permit, or no lock configured
        allowed_ids = self.settings.allowed_company_creator_ids or self.service.allowed_company_creator_ids
        has_permit = self.repo.has_company_permit(user_id)
        can_open_now = (not allowed_ids) or (user_id in allowed_ids) or has_permit

        # Even if no lock is configured in tests, only first company auto-opens; subsequent non-members must join or request
        if can_open_now and (self.repo.get_company() is None or (user_id in allowed_ids) or has_permit):
            parts = (text or "").split(maxsplit=1)
            comp_name = parts[1].strip() if len(parts) > 1 and parts[1].strip() else f"Компания {full_name}"
            try:
                company = self.service.register_owner(
                    telegram_id=user_id,
                    full_name=full_name,
                    username=username,
                    phone=None,
                    company_name=comp_name,
                )
            except PermissionErrorCRM as exc:
                return ServiceResult(text=str(exc), ok=False)
            return ServiceResult(
                text=(
                    f"🏢 <b>Компания «{html.escape(company.name)}» открыта!</b>\n"
                    "Вы закреплены как <b>Владелец</b> (только у вас есть доступ к ежемесячным аудит-файлам).\n\n"
                    "Просто пишите обычным текстом, голосовым, кидайте фото чеков или <b>Excel-файлы (.xlsx/.csv)</b>:\n"
                    "• <i>«Алишер положил 500$ на карту за сайт»</i>\n"
                    "• <i>«Взял 200 000 на бензин»</i>\n"
                    "• <i>«Сделай PDF общего отчёта»</i>\n\n"
                    "Добавить сотрудника: <code>/invite Имя +998901234567</code>"
                ),
                ok=True,
                parse_mode="HTML",
                reply_markup=build_orders_action_keyboard("ru", include_list=True),
            )

        # Regular user without company and without permit -> offer /join OR request company opening from admin
        pending = self.repo.get_pending_company_request_for_user(user_id)
        if pending is not None:
            return ServiceResult(
                text=(
                    f"⏳ Ваша заявка #{pending.id} на открытие компании <b>«{html.escape(pending.company_name)}»</b> "
                    "уже отправлена администратору и ждёт разрешения.\n\n"
                    "Если вас пригласили сотрудником в существующую компанию — введите:\n"
                    "<code>/join КОД</code>"
                ),
                ok=False,
                parse_mode="HTML",
            )

        return ServiceResult(
            text=(
                "⛔ <b>Доступ закрыт.</b>\n\n"
                "• Если вы сотрудник — введите инвайт-код от владельца:\n"
                "<code>/join КОД</code>\n\n"
                "• Если хотите открыть <b>свою компанию</b> в этом боте — нажмите кнопку ниже, чтобы запросить разрешение у администратора:"
            ),
            ok=False,
            parse_mode="HTML",
            reply_markup=build_company_request_cta_keyboard(),
        )

    async def handle_company_request_submit(
        self,
        *,
        user_id: int,
        full_name: str,
        username: str | None,
        company_name: str,
    ) -> ServiceResult:
        self._awaiting_company_name.discard(user_id)
        res, req = self.service.request_company_creation(
            user_id=user_id,
            full_name=full_name,
            username=username,
            company_name=company_name,
        )
        if req is not None and self.bot is not None:
            admin_ids = self.settings.allowed_company_creator_ids or self.service.allowed_company_creator_ids
            u_handle = f" (@{req.requester_username})" if req.requester_username else ""
            admin_text = (
                f"📩 <b>Новая заявка #{req.id} на открытие компании!</b>\n\n"
                f"👤 Пользователь: <b>{html.escape(req.requester_name)}</b>{html.escape(u_handle)}\n"
                f"🆔 Telegram ID: <code>{req.requester_id}</code>\n"
                f"🏢 Название компании: <b>{html.escape(req.company_name)}</b>\n\n"
                "Дать разрешение открыть отдельную компанию?"
            )
            kb = build_company_request_admin_keyboard(req.id)
            for admin_id in admin_ids:
                try:
                    await self.bot.send_message(admin_id, admin_text, parse_mode="HTML", reply_markup=kb)
                except Exception:
                    logger.exception("Failed to notify super-admin %s about company request #%s", admin_id, req.id)
        return res

    async def handle_company_request_decision(
        self,
        *,
        admin_id: int,
        request_id: int,
        approve: bool,
    ) -> ServiceResult:
        if approve:
            res, company, req = self.service.approve_company_request(admin_id=admin_id, request_id=request_id)
            if company is not None and req is not None and self.bot is not None:
                try:
                    await self.bot.send_message(
                        req.requester_id,
                        (
                            f"🎉 <b>Администратор одобрил вашу заявку!</b>\n\n"
                            f"🏢 Ваша компания <b>«{html.escape(company.name)}»</b> открыта — вы назначены <b>Владельцем</b>.\n"
                            "Ваши клиенты, заказы, финансы и аудит полностью изолированы.\n\n"
                            "Добавить сотрудника: <code>/invite Имя +998901234567</code>"
                        ),
                        parse_mode="HTML",
                        reply_markup=build_orders_action_keyboard("ru", include_list=True),
                    )
                except Exception:
                    logger.exception("Failed to notify requester %s about approval", req.requester_id)
            return res

        res, req = self.service.reject_company_request(admin_id=admin_id, request_id=request_id)
        if req is not None and res.ok and self.bot is not None:
            try:
                await self.bot.send_message(
                    req.requester_id,
                    (
                        f"❌ Ваша заявка #{req.id} на открытие компании <b>«{html.escape(req.company_name)}»</b> "
                        "отклонена администратором."
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                logger.exception("Failed to notify requester %s about rejection", req.requester_id)
        return res

    def _register_handlers(self) -> None:
        @self.router.message(Command("start"))
        async def cmd_start(message: Message) -> None:
            if not message.from_user:
                return
            user = message.from_user
            res = self.handle_start(
                user_id=user.id,
                full_name=user.full_name,
                username=user.username,
                text=message.text or "/start",
            )
            await self._send_service_result(message.chat.id, user.id, res)

        @self.router.message(Command("requests"))
        async def cmd_requests(message: Message) -> None:
            if not message.from_user:
                return
            if not self.service.is_super_admin(message.from_user.id):
                await message.answer("⛔ Эта команда доступна только администратору бота.")
                return
            companies = self.repo.list_companies()
            pending = self.repo.list_company_requests(status="pending")
            lines = [f"🏢 <b>Активные компании в боте ({len(companies)}):</b>"]
            for comp in companies:
                lines.append(f"• #{comp.id} <b>{html.escape(comp.name)}</b> (owner: <code>{comp.owner_id}</code>)")
            if not pending:
                lines.append("\n✅ Новых заявок на открытие компаний нет.")
                await message.answer("\n".join(lines), parse_mode="HTML")
                return
            lines.append(f"\n📩 <b>Ожидают вашего решения ({len(pending)}):</b>")
            await message.answer("\n".join(lines), parse_mode="HTML")
            for req in pending:
                u_handle = f" (@{req.requester_username})" if req.requester_username else ""
                req_text = (
                    f"📩 <b>Заявка #{req.id}</b>\n"
                    f"👤 {html.escape(req.requester_name)}{html.escape(u_handle)} (<code>{req.requester_id}</code>)\n"
                    f"🏢 Компания: <b>{html.escape(req.company_name)}</b>"
                )
                await message.answer(
                    req_text,
                    parse_mode="HTML",
                    reply_markup=build_company_request_admin_keyboard(req.id),
                )

        @self.router.message(Command("allow_company"))
        async def cmd_allow_company(message: Message) -> None:
            if not message.from_user:
                return
            if not self.service.is_super_admin(message.from_user.id):
                await message.answer("⛔ Эта команда доступна только администратору бота.")
                return
            parts = (message.text or "").split()
            target_id = _parse_optional_int(parts[1]) if len(parts) >= 2 else None
            if target_id is None:
                await message.answer("Использование: <code>/allow_company TELEGRAM_ID</code>", parse_mode="HTML")
                return
            res = self.service.grant_company_permit(admin_id=message.from_user.id, target_user_id=target_id)
            if res.ok and self.bot is not None:
                try:
                    await self.bot.send_message(
                        target_id,
                        (
                            "✅ Администратор выдал вам разрешение открыть компанию в этом боте!\n"
                            "Отправьте команду:\n<code>/start Название вашей компании</code>"
                        ),
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
            await self._send_service_result(message.chat.id, message.from_user.id, res)

        @self.router.message(Command("revoke_company"))
        async def cmd_revoke_company(message: Message) -> None:
            if not message.from_user:
                return
            if not self.service.is_super_admin(message.from_user.id):
                await message.answer("⛔ Эта команда доступна только администратору бота.")
                return
            parts = (message.text or "").split()
            target_id = _parse_optional_int(parts[1]) if len(parts) >= 2 else None
            if target_id is None:
                await message.answer("Использование: <code>/revoke_company TELEGRAM_ID</code>", parse_mode="HTML")
                return
            res = self.service.revoke_company_permit(admin_id=message.from_user.id, target_user_id=target_id)
            await self._send_service_result(message.chat.id, message.from_user.id, res)

        @self.router.message(Command("charts"))
        async def cmd_charts(message: Message) -> None:
            if not message.from_user:
                return
            member = self.repo.get_member(message.from_user.id)
            if member is None or not member.is_active:
                await message.answer("⛔ Доступ запрещён.")
                return
            self.order_wizards.clear(member.telegram_id)
            parts = (message.text or "").split()
            arg = parts[1].strip().lower() if len(parts) > 1 else "dashboard"
            view = "debts" if arg in ("debts", "qarz", "долги") else "dashboard"
            res = self.build_visual_dashboard_result(member.telegram_id, view=view)
            await self._send_service_result(message.chat.id, member.telegram_id, res)

        @self.router.message(Command("clients"))
        async def cmd_clients(message: Message) -> None:
            if not message.from_user:
                return
            member = self.repo.get_member(message.from_user.id)
            if member is None or not member.is_active:
                await message.answer("⛔ Доступ запрещён.")
                return
            self.order_wizards.clear(member.telegram_id)
            self.service.log_query(member.telegram_id, "/clients", "list_clients", "Просмотр списка клиентов")
            res = self.build_clients_list_result(member.telegram_id, page=0)
            await self._send_service_result(message.chat.id, member.telegram_id, res)

        @self.router.message(Command("orders"))
        async def cmd_orders(message: Message) -> None:
            if not message.from_user:
                return
            member = self.repo.get_member(message.from_user.id)
            if member is None or not member.is_active:
                await message.answer("⛔ Доступ запрещён.")
                return
            self.order_wizards.clear(member.telegram_id)
            deals = self.repo.list_deals(only_open=True, company_id=member.company_id)
            self.service.log_query(member.telegram_id, "/orders", "list_debts", f"Просмотр заказов: {len(deals)}")
            res = self._format_debts_result(deals, company_id=member.company_id, lang=member.language)
            await self._send_service_result(message.chat.id, member.telegram_id, res)

        @self.router.message(Command("help"))
        async def cmd_help(message: Message) -> None:
            if not message.from_user:
                return
            member = self.repo.get_member(message.from_user.id)
            if member is None or not member.is_active:
                await message.answer("⛔ Доступ запрещён.")
                return
            lang = member.language
            owner_lines = t("help_owner", lang) if member.role == "owner" else ""
            admin_lines = (
                "\n\n🛡 <b>Администратор бота (только вы):</b>\n"
                "• <code>/requests</code> — заявки на открытие компаний и список компаний\n"
                "• <code>/allow_company TELEGRAM_ID</code> — выдать разрешение на открытие компании\n"
                "• <code>/revoke_company TELEGRAM_ID</code> — отозвать разрешение"
                if self.service.is_super_admin(member.telegram_id)
                else ""
            )
            await message.answer(t("help_text", lang) + owner_lines + admin_lines, parse_mode="HTML")

        @self.router.message(Command("lang"))
        async def cmd_lang(message: Message) -> None:
            if not message.from_user:
                return
            member = self.repo.get_member(message.from_user.id)
            if member is None or not member.is_active:
                await message.answer("⛔ Доступ запрещён.")
                return
            parts = (message.text or "").split()
            if len(parts) < 2:
                chosen = "uz" if member.language == "ru" else "ru"
            else:
                chosen = normalize_lang(parts[1])
            self.repo.set_member_language(member.telegram_id, chosen)
            await self._sync_chat_commands(message.chat.id, chosen)
            await message.answer(t("lang_switched", chosen))

        @self.router.message(Command("join"))
        async def cmd_join(message: Message) -> None:
            if not message.from_user:
                return
            code, phone = _parse_join_args(message.text or "")
            if not code:
                await message.answer("Использование: <code>/join JOIN-XXXXXX [+998 90 123 45 67]</code>", parse_mode="HTML")
                return
            res = self.service.join_by_invite(
                telegram_id=message.from_user.id,
                full_name=message.from_user.full_name,
                username=message.from_user.username,
                phone=phone,
                code=code,
            )
            await self._send_service_result(message.chat.id, message.from_user.id, res)

        @self.router.message(Command("invite"))
        async def cmd_invite(message: Message) -> None:
            if not message.from_user:
                return
            name, phone = _parse_invite_args(message.text or "")
            res = self.service.create_invite(
                owner_id=message.from_user.id,
                full_name=name,
                phone=phone,
                raw_message=message.text or "/invite",
            )
            await message.answer(res.text, parse_mode="Markdown")

        @self.router.message(Command("me"))
        async def cmd_me(message: Message) -> None:
            if not message.from_user:
                return
            member = self.repo.get_member(message.from_user.id)
            if member is None or not member.is_active:
                await message.answer("⛔ Доступ запрещён.")
                return
            lang = member.language
            month = self.service.current_month(company_id=member.company_id)
            report = build_finance_report(
                self.repo,
                scope="personal",
                period_label=month,
                month=month,
                user_id=member.telegram_id,
                company_id=member.company_id,
                lang=lang,
            )
            self.service.log_query(member.telegram_id, "/me", "personal_report", f"Личный кабинет за {month}")
            card_res = self._render_member_card_result(member.telegram_id, member)
            await self._send_service_result(message.chat.id, member.telegram_id, card_res)
            for chunk in split_message(format_finance_report_text(report, lang=lang)):
                await message.answer(chunk)

        @self.router.message(Command("report"))
        async def cmd_report(message: Message) -> None:
            if not message.from_user:
                return
            member = self.repo.get_member(message.from_user.id)
            if member is None or not member.is_active:
                await message.answer("⛔ Доступ запрещён.")
                return
            lang = member.language
            parts = (message.text or "").split()
            month = parts[1] if len(parts) > 1 else self.service.current_month(company_id=member.company_id)
            report = build_finance_report(
                self.repo,
                scope="general",
                period_label=month,
                month=month,
                company_id=member.company_id,
                lang=lang,
            )
            self.service.log_query(member.telegram_id, message.text or "/report", "general_report", f"Общий отчёт за {month}")
            chunks = split_message(format_finance_report_text(report, lang=lang))
            for idx, chunk in enumerate(chunks):
                await message.answer(
                    chunk,
                    reply_markup=build_charts_keyboard(lang=lang) if idx == len(chunks) - 1 else None,
                )

        @self.router.message(Command("debts"))
        async def cmd_debts(message: Message) -> None:
            if not message.from_user:
                return
            member = self.repo.get_member(message.from_user.id)
            if member is None or not member.is_active:
                await message.answer("⛔ Доступ запрещён.")
                return
            self.order_wizards.clear(member.telegram_id)
            deals = self.repo.list_deals(only_open=True, company_id=member.company_id)
            self.service.log_query(member.telegram_id, "/debts", "list_debts", f"Просмотр долгов: {len(deals)}")
            res = self._format_debts_result(deals, company_id=member.company_id, lang=member.language)
            await self._send_service_result(message.chat.id, member.telegram_id, res)

        @self.router.message(Command("audit"))
        async def cmd_audit(message: Message) -> None:
            if not message.from_user:
                return
            parts = (message.text or "").split()
            month = parts[1] if len(parts) > 1 else self.service.current_month()
            res = self.service.get_audit_files(
                user_id=message.from_user.id,
                month=month,
                raw_message=message.text or "/audit",
            )
            await self._send_service_result(message.chat.id, message.from_user.id, res)

        @self.router.callback_query()
        async def handle_callback(call: CallbackQuery) -> None:
            if not call.from_user:
                return
            data = call.data or ""
            chat_id = call.message.chat.id if call.message else call.from_user.id

            # Company opening request & super-admin approval callbacks work before membership check
            if data.startswith("compreq:"):
                parts = data.split(":", 2)
                action = parts[1] if len(parts) > 1 else ""
                if action == "start":
                    existing_m = self.repo.get_member(call.from_user.id)
                    if existing_m is not None and existing_m.is_active:
                        await call.answer("Вы уже состоите в компании", show_alert=True)
                        return
                    pending = self.repo.get_pending_company_request_for_user(call.from_user.id)
                    if pending is not None:
                        await call.answer("Заявка уже отправлена и ждёт решения", show_alert=True)
                        return
                    self._awaiting_company_name.add(call.from_user.id)
                    await call.answer()
                    await self.bot.send_message(
                        chat_id,
                        (
                            "🏢 <b>Запрос на открытие компании</b>\n"
                            "Напишите название вашей компании (например: <i>ООО СтройГранит</i>):\n\n"
                            "<i>Для отмены напишите «отмена».</i>"
                        ),
                        parse_mode="HTML",
                    )
                    return
                if action in ("approve", "reject") and len(parts) == 3:
                    req_id = _parse_optional_int(parts[2])
                    if req_id is None:
                        await call.answer("Неверный ID заявки", show_alert=True)
                        return
                    res = await self.handle_company_request_decision(
                        admin_id=call.from_user.id,
                        request_id=req_id,
                        approve=(action == "approve"),
                    )
                    await call.answer("Одобрено" if (action == "approve" and res.ok) else ("Отклонено" if res.ok else res.text[:180]), show_alert=not res.ok)
                    if call.message and res.ok:
                        try:
                            await call.message.edit_text(res.text, parse_mode=res.parse_mode)
                            return
                        except Exception:
                            pass
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return

            member = self.repo.get_member(call.from_user.id)
            if member is None or not member.is_active:
                await call.answer("⛔ Доступ запрещён", show_alert=True)
                return

            if data.startswith("charts:"):
                parts = data.split(":")
                action = parts[1] if len(parts) > 1 else "dashboard"
                if action == "debts":
                    res = self.build_visual_dashboard_result(call.from_user.id, view="debts")
                    await call.answer()
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return
                if action == "export" and len(parts) >= 3:
                    fmt = parts[2]
                    res = self._handle_export(
                        call.from_user.id,
                        {"scope": "general", "format": fmt},
                        f"[button] export {fmt}",
                    )
                    await call.answer()
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return
                curr = parts[2] if len(parts) >= 3 and parts[2] else None
                res = self.build_visual_dashboard_result(call.from_user.id, view="dashboard", currency=curr)
                await call.answer()
                await self._send_service_result(chat_id, call.from_user.id, res)
                return

            if data.startswith("clients:"):
                parts = data.split(":", 2)
                action = parts[1] if len(parts) > 1 else ""
                if action == "noop":
                    await call.answer()
                    return
                if action == "list":
                    page = _parse_optional_int(parts[2]) if len(parts) > 2 else 0
                    self.order_wizards.clear(call.from_user.id)
                    res = self.build_clients_list_result(call.from_user.id, page=page or 0)
                    await call.answer()
                    cur_txt = (call.message.text or "") if call.message else ""
                    is_list_msg = ("Список клиентов" in cur_txt) or ("Mijozlar ro'yxati" in cur_txt)
                    if call.message and is_list_msg and res.reply_markup is not None:
                        try:
                            await call.message.edit_text(
                                res.text,
                                parse_mode=res.parse_mode,
                                reply_markup=res.reply_markup,
                            )
                            return
                        except Exception:
                            pass
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return

            if data.startswith("client:"):
                parts = data.split(":")
                action = parts[1] if len(parts) > 1 else ""
                if action == "view" and len(parts) >= 3:
                    client_id = _parse_optional_int(parts[2])
                    back_page = _parse_optional_int(parts[3]) if len(parts) >= 4 else 0
                    if client_id is None:
                        await call.answer("Неверный ID", show_alert=True)
                        return
                    res = self.show_client_card_from_list(
                        call.from_user.id,
                        client_id,
                        back_page=back_page or 0,
                    )
                    await call.answer()
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return
                if action == "visual" and len(parts) >= 3:
                    client_id = _parse_optional_int(parts[2])
                    if client_id is None:
                        await call.answer("Неверный ID", show_alert=True)
                        return
                    res = self.build_visual_client_card_result(call.from_user.id, client_id)
                    await call.answer()
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return
                if action == "add_order" and len(parts) >= 3:
                    client_id = _parse_optional_int(parts[2])
                    if client_id is None:
                        await call.answer("Неверный ID", show_alert=True)
                        return
                    res = self.start_order_wizard_for_client(call.from_user.id, client_id)
                    await call.answer()
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return

            if data.startswith("xlimport:"):
                parts = data.split(":", 2)
                action = parts[1] if len(parts) > 1 else ""
                token = parts[2] if len(parts) > 2 else ""
                if action == "confirm":
                    res = self.confirm_excel_import(call.from_user.id, token)
                    await call.answer("Yuklandi" if member.language == "uz" else "Импортировано")
                else:
                    res = self.cancel_excel_import(call.from_user.id, token)
                    await call.answer("Bekor qilindi" if member.language == "uz" else "Отменено")
                await self._send_service_result(chat_id, call.from_user.id, res)
                return

            if data.startswith("order:"):
                parts = data.split(":", 2)
                action = parts[1] if len(parts) > 1 else ""
                if action == "add":
                    res = self.start_order_wizard(call.from_user.id)
                    await call.answer()
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return
                if action == "list":
                    self.order_wizards.clear(call.from_user.id)
                    deals = self.repo.list_deals(only_open=True, company_id=member.company_id)
                    res = self._format_debts_result(deals, company_id=member.company_id, lang=member.language)
                    await call.answer()
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return
                if action == "del_list":
                    self.order_wizards.clear(call.from_user.id)
                    res = self.build_delete_order_menu(call.from_user.id)
                    await call.answer()
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return
                if action == "del_ask" and len(parts) == 3:
                    deal_id = _parse_optional_int(parts[2])
                    if deal_id is None:
                        await call.answer("Неверный ID", show_alert=True)
                        return
                    res = self.build_delete_order_confirm(call.from_user.id, deal_id)
                    await call.answer()
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return
                if action == "del_confirm" and len(parts) == 3:
                    deal_id = _parse_optional_int(parts[2])
                    if deal_id is None:
                        await call.answer("Неверный ID", show_alert=True)
                        return
                    res = self.execute_delete_order_button(call.from_user.id, deal_id)
                    await call.answer("O'chirildi" if member.language == "uz" else "Удалено")
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return
                if action == "close":
                    await call.answer()
                    if call.message:
                        try:
                            await call.message.delete()
                        except Exception:
                            pass
                    return

            if data.startswith("ordwiz:"):
                parts = data.split(":", 2)
                action = parts[1] if len(parts) > 1 else ""
                if action == "client" and len(parts) == 3:
                    client_id = _parse_optional_int(parts[2])
                    if client_id is None:
                        await call.answer("Неверный ID", show_alert=True)
                        return
                    res = self.handle_order_wizard_client_pick(call.from_user.id, client_id)
                    await call.answer()
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return
                if action == "skip":
                    res = self.handle_order_wizard_skip(call.from_user.id)
                    await call.answer()
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return
                if action == "cancel":
                    res = self.handle_order_wizard_cancel(call.from_user.id)
                    await call.answer("Bekor qilindi" if member.language == "uz" else "Отменено")
                    await self._send_service_result(chat_id, call.from_user.id, res)
                    return

            if data.startswith("disamb:"):
                try:
                    idx = int(data.split(":", 1)[1])
                except ValueError:
                    await call.answer("Неверный выбор", show_alert=True)
                    return
                res = self._resolve_user_disambiguation(call.from_user.id, idx)
                await call.answer("Выбрано")
                await self._send_service_result(chat_id, call.from_user.id, res)
                return

            if data.startswith("contact:"):
                _, kind, raw_id = data.split(":", 2)
                entity_id = int(raw_id)
                lang = member.language
                if kind == "client":
                    client = self.repo.get_client(entity_id, company_id=member.company_id)
                    if not client or not client.phone:
                        await call.answer("Mijoz telefoni kiritilmagan" if lang == "uz" else "У клиента не указан телефон", show_alert=True)
                        return
                    open_deals = self.repo.list_deals(client_id=client.id, only_open=True, company_id=member.company_id)
                    if open_deals:
                        d = open_deals[0]
                        tpl = build_debt_sms_template(
                            client.name, d.title, format_money(d.remaining_amount, d.currency), lang=lang
                        )
                    else:
                        tpl = build_general_sms_template(client.name, lang=lang)
                    await self.bot.send_contact(chat_id, phone_number=client.phone, first_name=client.name)
                    sms_hdr = (
                        "📝 <b>SMS / xabar matni (nusxalash uchun bosing):</b>"
                        if lang == "uz"
                        else "📝 <b>Текст для SMS / сообщения (нажмите, чтобы скопировать):</b>"
                    )
                    await self.bot.send_message(
                        chat_id,
                        f"{sms_hdr}\n<code>{html.escape(tpl)}</code>",
                        parse_mode="HTML",
                    )
                else:
                    target_m = self.repo.get_member(entity_id, company_id=member.company_id)
                    if not target_m or not target_m.phone:
                        await call.answer("Xodim telefoni kiritilmagan" if lang == "uz" else "У участника не указан телефон", show_alert=True)
                        return
                    tpl = build_general_sms_template(target_m.full_name, lang=lang)
                    await self.bot.send_contact(chat_id, phone_number=target_m.phone, first_name=target_m.full_name)
                    sms_hdr = "📝 <b>SMS matni:</b>" if lang == "uz" else "📝 <b>Текст для SMS:</b>"
                    await self.bot.send_message(
                        chat_id,
                        f"{sms_hdr}\n<code>{html.escape(tpl)}</code>",
                        parse_mode="HTML",
                    )
                await call.answer("Kontakt yuborildi" if lang == "uz" else "Контакт отправлен")
                return

            if data.startswith("sms:"):
                _, kind, raw_id = data.split(":", 2)
                entity_id = int(raw_id)
                phone = None
                text_sms = ""
                if kind == "client":
                    client = self.repo.get_client(entity_id, company_id=member.company_id)
                    if client:
                        phone = client.phone
                        open_deals = self.repo.list_deals(client_id=client.id, only_open=True, company_id=member.company_id)
                        if open_deals:
                            d = open_deals[0]
                            text_sms = build_debt_sms_template(
                                client.name, d.title, format_money(d.remaining_amount, d.currency)
                            )
                        else:
                            text_sms = build_general_sms_template(client.name)
                else:
                    target_m = self.repo.get_member(entity_id, company_id=member.company_id)
                    if target_m:
                        phone = target_m.phone
                        text_sms = build_general_sms_template(target_m.full_name)

                if not phone:
                    await call.answer("Телефон не указан", show_alert=True)
                    return
                sms_res = await self.sms_provider.send_sms(phone, text_sms)
                await call.answer(sms_res.message[:180], show_alert=not sms_res.ok)
                return

            await call.answer()

        @self.router.message(F.voice | F.audio | F.photo | F.document)
        async def handle_media(message: Message) -> None:
            if not message.from_user:
                return
            member = self.repo.get_member(message.from_user.id)
            if member is None or not member.is_active:
                await message.answer("⛔ Доступ запрещён.")
                return

            req_dir = self.settings.sandbox_dir / f"req_{secrets.token_hex(4)}"
            req_dir.mkdir(parents=True, exist_ok=True)
            status_msg = None
            try:
                if message.voice:
                    dest_path = _safe_attachment_path(req_dir, None, f"voice_{message.voice.file_unique_id}.ogg")
                    await self.bot.download(message.voice, destination=dest_path)
                elif message.audio:
                    dest_path = _safe_attachment_path(
                        req_dir, message.audio.file_name, f"audio_{message.audio.file_unique_id}.mp3"
                    )
                    await self.bot.download(message.audio, destination=dest_path)
                elif message.photo:
                    photo = message.photo[-1]
                    dest_path = _safe_attachment_path(req_dir, None, f"photo_{photo.file_unique_id}.jpg")
                    await self.bot.download(photo, destination=dest_path)
                elif message.document:
                    dest_path = _safe_attachment_path(
                        req_dir, message.document.file_name, f"doc_{message.document.file_unique_id}"
                    )
                    await self.bot.download(message.document, destination=dest_path)
                else:
                    return

                status_msg = await message.answer(t("processing_media", member.language))
                if message.document and dest_path.suffix.lower() in (SUPPORTED_EXCEL_EXTENSIONS | {".xls"}):
                    res = self.handle_excel_attachment(
                        user_id=message.from_user.id,
                        file_path=dest_path,
                        caption=message.caption or "",
                    )
                else:
                    res = await self.handle_user_input(
                        user_id=message.from_user.id,
                        full_name=message.from_user.full_name,
                        username=message.from_user.username,
                        text=message.caption or f"[Вложение: {dest_path.name}]",
                        attachment_path=dest_path,
                    )
            finally:
                if status_msg is not None:
                    try:
                        await status_msg.delete()
                    except Exception:
                        pass
                shutil.rmtree(req_dir, ignore_errors=True)
            await self._send_service_result(message.chat.id, message.from_user.id, res)

        @self.router.message(F.text)
        async def handle_text(message: Message) -> None:
            if not message.from_user or not message.text:
                return
            if message.from_user.id in self._awaiting_company_name:
                cleaned = message.text.strip()
                if is_cancel_reply(cleaned):
                    self._awaiting_company_name.discard(message.from_user.id)
                    await message.answer("❌ Запрос на открытие компании отменён.")
                    return
                res = await self.handle_company_request_submit(
                    user_id=message.from_user.id,
                    full_name=message.from_user.full_name,
                    username=message.from_user.username,
                    company_name=cleaned,
                )
                await self._send_service_result(message.chat.id, message.from_user.id, res)
                return

            member = self.repo.get_member(message.from_user.id)
            if member is None or not member.is_active:
                await message.answer(
                    "⛔ Доступ закрыт. Введите <code>/join КОД</code> от владельца компании "
                    "или нажмите кнопку ниже, чтобы запросить открытие своей компании:",
                    parse_mode="HTML",
                    reply_markup=build_company_request_cta_keyboard(),
                )
                return

            wizard_active = self.order_wizards.get(message.from_user.id) is not None
            status_msg = None if wizard_active else await message.answer(t("processing", member.language))
            try:
                res = await self.handle_user_input(
                    user_id=message.from_user.id,
                    full_name=message.from_user.full_name,
                    username=message.from_user.username,
                    text=message.text.strip(),
                )
            finally:
                if status_msg is not None:
                    try:
                        await status_msg.delete()
                    except Exception:
                        pass
            await self._send_service_result(message.chat.id, message.from_user.id, res)
