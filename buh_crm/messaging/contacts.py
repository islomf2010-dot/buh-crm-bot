from __future__ import annotations

import html
import re
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from buh_crm.core.disambiguation import format_person_label
from buh_crm.core.i18n import normalize_lang, t
from buh_crm.core.models import Client, Deal, Member, Transaction
from buh_crm.core.money import format_money


def _digits_only(phone: str | None) -> str | None:
    if not phone:
        return None
    digits = re.sub(r"\D", "", phone)
    return digits or None


def build_debt_sms_template(
    client_name: str,
    deal_title: str,
    remaining_formatted: str,
    lang: str = "ru",
) -> str:
    if normalize_lang(lang) == "uz":
        return (
            f"Assalomu alaykum, {client_name}! «{deal_title}» buyurtmasi bo'yicha to'lovni eslatib o'tamiz. "
            f"Qolgan summa: {remaining_formatted}. Rahmat!"
        )
    return (
        f"Здравствуйте, {client_name}! Напоминаем об оплате по заказу «{deal_title}». "
        f"Остаток к оплате: {remaining_formatted}. Спасибо!"
    )


def build_general_sms_template(person_name: str, lang: str = "ru") -> str:
    if normalize_lang(lang) == "uz":
        return f"Assalomu alaykum, {person_name}! Buxgalteriya masalasi bo'yicha yozayapman."
    return f"Здравствуйте, {person_name}! Пишу вам по рабочему вопросу из бухгалтерии."


def build_contact_keyboard(
    *,
    target_kind: str,
    target_id: int,
    phone: str | None,
    username: str | None,
    whatsapp_phone: str | None = None,
    prefill_text: str | None = None,
    sms_enabled: bool = False,
    lang: str = "ru",
) -> InlineKeyboardMarkup:
    """Build 1-click contact buttons using strictly Telegram-allowed https:// URLs and callbacks."""
    row1: list[InlineKeyboardButton] = []

    clean_user = username.strip().lstrip("@") if username else None
    phone_digits = _digits_only(phone)
    wa_digits = _digits_only(whatsapp_phone) or phone_digits

    if clean_user:
        row1.append(
            InlineKeyboardButton(text="💬 Telegram", url=f"https://t.me/{clean_user}")
        )
    elif phone_digits:
        row1.append(
            InlineKeyboardButton(text="💬 Telegram", url=f"https://t.me/+{phone_digits}")
        )

    if wa_digits:
        wa_url = f"https://wa.me/{wa_digits}"
        if prefill_text:
            wa_url += f"?text={quote(prefill_text)}"
        row1.append(InlineKeyboardButton(text="💚 WhatsApp", url=wa_url))

    rows: list[list[InlineKeyboardButton]] = []
    if row1:
        rows.append(row1)

    row2: list[InlineKeyboardButton] = []
    if phone_digits:
        row2.append(
            InlineKeyboardButton(
                text=t("contact_btn", lang),
                callback_data=f"contact:{target_kind}:{target_id}",
            )
        )
        if sms_enabled:
            row2.append(
                InlineKeyboardButton(
                    text=t("sms_btn", lang),
                    callback_data=f"sms:{target_kind}:{target_id}",
                )
            )
    if row2:
        rows.append(row2)

    return InlineKeyboardMarkup(inline_keyboard=rows)


def _format_currency_map(values: dict[str, Decimal]) -> str:
    if not values:
        return "0"
    return ", ".join(format_money(amount, curr) for curr, amount in sorted(values.items()))


def build_client_card(
    client: Client,
    stats: dict[str, Any],
    open_deals: list[Deal],
    recent_txs: list[Transaction],
    has_duplicate_name: bool = False,
    lang: str = "ru",
) -> str:
    is_uz = normalize_lang(lang) == "uz"
    title = format_person_label(
        client.name, client.phone, client.telegram_username, has_duplicate=has_duplicate_name
    )
    if is_uz:
        lines = [f"👤 <b>Mijoz kartochkasi #{client.id}: {html.escape(title)}</b>"]
        if client.company_name:
            lines.append(f"🏢 Tashkilot: {html.escape(client.company_name)}")
        if client.phone:
            lines.append(f"📞 Telefon: <code>{html.escape(client.phone)}</code>")
        if client.telegram_username:
            lines.append(f"💬 Telegram: @{html.escape(client.telegram_username)}")
        if client.whatsapp_phone and client.whatsapp_phone != client.phone:
            lines.append(f"💚 WhatsApp: <code>{html.escape(client.whatsapp_phone)}</code>")
        if client.notes:
            lines.append(f"📝 Izohlar: {html.escape(client.notes)}")
    else:
        lines = [f"👤 <b>Инфокарточка клиента #{client.id}: {html.escape(title)}</b>"]
        if client.company_name:
            lines.append(f"🏢 Организация: {html.escape(client.company_name)}")
        if client.phone:
            lines.append(f"📞 Телефон: <code>{html.escape(client.phone)}</code>")
        if client.telegram_username:
            lines.append(f"💬 Telegram: @{html.escape(client.telegram_username)}")
        if client.whatsapp_phone and client.whatsapp_phone != client.phone:
            lines.append(f"💚 WhatsApp: <code>{html.escape(client.whatsapp_phone)}</code>")
        if client.notes:
            lines.append(f"📝 Заметки: {html.escape(client.notes)}")

    paid_map: dict[str, Decimal] = stats.get("paid_by_currency", {})
    debt_map: dict[str, Decimal] = stats.get("debt_by_currency", {})
    total_deals = int(stats.get("total_deals", 0))
    lines.append("")
    if is_uz:
        lines.append(f"📦 Jami buyurtmalar: <b>{total_deals}</b>")
        lines.append(f"💰 Jami to'langan: <b>{html.escape(_format_currency_map(paid_map))}</b>")
        lines.append(f"⏳ Joriy qarz: <b>{html.escape(_format_currency_map(debt_map))}</b>")
    else:
        lines.append(f"📦 Всего заказов: <b>{total_deals}</b>")
        lines.append(f"💰 Всего оплачено: <b>{html.escape(_format_currency_map(paid_map))}</b>")
        lines.append(f"⏳ Текущий долг: <b>{html.escape(_format_currency_map(debt_map))}</b>")

    if open_deals:
        lines.append("")
        lines.append("📌 <b>Ochiq buyurtmalar:</b>" if is_uz else "📌 <b>Открытые заказы:</b>")
        for d in open_deals[:5]:
            if is_uz:
                due_part = f" ({d.due_date} gacha)" if d.due_date else ""
                lines.append(
                    f"• #{d.id} «{html.escape(d.title)}»: "
                    f"to'langan {html.escape(format_money(d.paid_amount, d.currency))} / "
                    f"{html.escape(format_money(d.total_amount, d.currency))}, "
                    f"qarz <b>{html.escape(format_money(d.remaining_amount, d.currency))}</b>{html.escape(due_part)}"
                )
            else:
                due_part = f" (до {d.due_date})" if d.due_date else ""
                lines.append(
                    f"• #{d.id} «{html.escape(d.title)}»: "
                    f"оплачено {html.escape(format_money(d.paid_amount, d.currency))} / "
                    f"{html.escape(format_money(d.total_amount, d.currency))}, "
                    f"долг <b>{html.escape(format_money(d.remaining_amount, d.currency))}</b>{html.escape(due_part)}"
                )

    if recent_txs:
        lines.append("")
        lines.append("🧾 <b>So'nggi operatsiyalar:</b>" if is_uz else "🧾 <b>Последние операции:</b>")
        for t in recent_txs[:5]:
            sign = "+" if t.kind == "income" else "-"
            lines.append(
                f"• {t.tx_date} | {sign}{html.escape(format_money(t.amount, t.currency))} "
                f"({html.escape(t.source)}, {html.escape(t.category)})"
            )

    return "\n".join(lines)


def build_member_card(
    member: Member,
    stats: dict[str, Any],
    open_deals: list[Deal],
    has_duplicate_name: bool = False,
    lang: str = "ru",
) -> str:
    is_uz = normalize_lang(lang) == "uz"
    title = format_person_label(
        member.full_name, member.phone, member.username, has_duplicate=has_duplicate_name
    )
    if is_uz:
        role_lbl = "👑 Kompaniya egasi" if member.role == "owner" else "👤 Xodim"
        lines = [f"🪪 <b>Xodim kartochkasi: {html.escape(title)}</b>"]
        lines.append(f"🔑 Lavozim / Rol: {role_lbl}")
        if member.position:
            lines.append(f"💼 Vazifasi: {html.escape(member.position)}")
        if member.phone:
            lines.append(f"📞 Telefon: <code>{html.escape(member.phone)}</code>")
        if member.username:
            lines.append(f"💬 Telegram: @{html.escape(member.username)}")
        lines.append(f"🆔 Telegram ID: <code>{member.telegram_id}</code>")
        lines.append("")
        lines.append(f"📊 Kiritgan operatsiyalar: <b>{stats.get('tx_count', 0)}</b>")
        lines.append(
            f"📥 Kirimlar: <b>{html.escape(_format_currency_map(stats.get('income_by_currency', {})))}</b>"
        )
        lines.append(
            f"📤 Chiqimlar: <b>{html.escape(_format_currency_map(stats.get('expense_by_currency', {})))}</b>"
        )
        lines.append(f"⏰ Nazoratdagi ochiq qarzlar: <b>{len(open_deals)}</b>")
    else:
        role_ru = "👑 Владелец" if member.role == "owner" else "👤 Участник"
        lines = [f"🪪 <b>Инфокарточка участника: {html.escape(title)}</b>"]
        lines.append(f"🔑 Роль: {role_ru}")
        if member.position:
            lines.append(f"💼 Должность: {html.escape(member.position)}")
        if member.phone:
            lines.append(f"📞 Телефон: <code>{html.escape(member.phone)}</code>")
        if member.username:
            lines.append(f"💬 Telegram: @{html.escape(member.username)}")
        lines.append(f"🆔 Telegram ID: <code>{member.telegram_id}</code>")
        lines.append("")
        lines.append(f"📊 Внесено операций: <b>{stats.get('tx_count', 0)}</b>")
        lines.append(
            f"📥 Приходы: <b>{html.escape(_format_currency_map(stats.get('income_by_currency', {})))}</b>"
        )
        lines.append(
            f"📤 Расходы: <b>{html.escape(_format_currency_map(stats.get('expense_by_currency', {})))}</b>"
        )
        lines.append(f"⏰ Активных долгов на контроле: <b>{len(open_deals)}</b>")

    return "\n".join(lines)
