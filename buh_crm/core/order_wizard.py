from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from buh_crm.core.disambiguation import format_person_label
from buh_crm.core.excel_importer import _parse_date_cell, _parse_money_cell
from buh_crm.core.i18n import Lang, normalize_lang
from buh_crm.core.models import Client, Deal
from buh_crm.core.money import format_money, normalize_currency, normalize_phone

WizardStep = Literal["client", "title", "total_amount", "initial_payment", "contact", "due_date"]


@dataclass
class OrderWizardState:
    user_id: int
    step: WizardStep = "client"
    lang: Lang = "ru"
    default_currency: str = "UZS"
    client_id: int | None = None
    client_name: str | None = None
    client_has_contact: bool = False
    client_phone: str | None = None
    client_username: str | None = None
    title: str | None = None
    total_amount: Decimal | None = None
    currency: str | None = None
    initial_payment: Decimal | None = None
    source: str = "наличные"
    due_date: str | None = None
    created_ts: float = field(default_factory=time.monotonic)


class OrderWizardStore:
    """In-memory per-user state store for button-driven Add Order wizard."""

    def __init__(self, ttl_seconds: int = 900) -> None:
        self._ttl_seconds = ttl_seconds
        self._items: dict[int, OrderWizardState] = {}

    def start(self, user_id: int, *, lang: str = "ru", default_currency: str = "UZS") -> OrderWizardState:
        state = OrderWizardState(
            user_id=user_id,
            step="client",
            lang=normalize_lang(lang),
            default_currency=default_currency,
        )
        self._items[user_id] = state
        return state

    def get(self, user_id: int) -> OrderWizardState | None:
        item = self._items.get(user_id)
        if item is None:
            return None
        if time.monotonic() - item.created_ts > self._ttl_seconds:
            self._items.pop(user_id, None)
            return None
        return item

    def touch(self, user_id: int) -> None:
        item = self._items.get(user_id)
        if item is not None:
            item.created_ts = time.monotonic()

    def clear(self, user_id: int) -> None:
        self._items.pop(user_id, None)


def parse_payment_and_source(raw: str, default_currency: str) -> tuple[Decimal | None, str | None, str | None]:
    """Parse user input like '300$ карта' or '200 ming naqd' into (amount, currency, source)."""
    amt, curr, is_neg = _parse_money_cell(raw, fallback_currency=default_currency)
    if amt is None or is_neg:
        return None, curr, None

    lower = raw.lower()
    source: str | None = None
    if any(k in lower for k in ("карт", "karta", "card", "перевод", "otkazma", "o'tkazma")):
        source = "карта"
    elif any(k in lower for k in ("click", "клик")):
        source = "Click"
    elif any(k in lower for k in ("payme", "пейми", "пайми")):
        source = "Payme"
    elif any(k in lower for k in ("банк", "bank", "счет", "счёт", "перечислен")):
        source = "банк"
    elif any(k in lower for k in ("нал", "naqd", "cash")):
        source = "наличные"
    return amt, normalize_currency(curr, default_currency), source


def parse_contact_input(raw: str) -> tuple[str | None, str | None]:
    """Extract (phone, telegram_username) from a free-text contact message."""
    cleaned = raw.strip()
    username: str | None = None
    phone: str | None = None

    user_m = re.search(r"@([A-Za-z0-9_]{3,})", cleaned)
    if user_m:
        username = user_m.group(1)

    phone_m = re.search(r"(\+?\d[\d\s\-()]{6,}\d)", cleaned)
    if phone_m:
        phone = normalize_phone(phone_m.group(1))
    return phone, username


def parse_due_date_input(raw: str) -> str | None:
    return _parse_date_cell(raw)


def format_wizard_step_prompt(state: OrderWizardState) -> str:
    is_uz = state.lang == "uz"
    if state.step == "client":
        if is_uz:
            return (
                "➕ <b>Yangi buyurtma — 1/4-qadam: Mijoz</b>\n"
                "Pastdagi mijozlardan birini tanlang yoki yangi mijoz ismini yozing:"
            )
        return (
            "➕ <b>Новый заказ — шаг 1/4: Клиент</b>\n"
            "Выберите клиента кнопкой ниже или напишите имя нового клиента:"
        )
    if state.step == "title":
        who = html.escape(state.client_name or "—")
        if is_uz:
            return (
                f"➕ <b>Yangi buyurtma — 2/4-qadam: Buyurtma nomi</b>\n"
                f"Mijoz: <b>{who}</b>\n"
                "Buyurtma nima uchun? (masalan: <i>100 kv. tosh</i> yoki <i>Sayt yaratish</i>):"
            )
        return (
            f"➕ <b>Новый заказ — шаг 2/4: Что за заказ</b>\n"
            f"Клиент: <b>{who}</b>\n"
            "Напишите название товара или услуги (например: <i>100 кв. камня</i> или <i>Разработка сайта</i>):"
        )
    if state.step == "total_amount":
        title_esc = html.escape(state.title or "—")
        if is_uz:
            return (
                f"➕ <b>Yangi buyurtma — 3/4-qadam: Umumiy summa</b>\n"
                f"Buyurtma: <b>{title_esc}</b>\n"
                f"Umumiy summani yozing (masalan: <code>1000$</code> yoki <code>5000000</code>, standart valyuta: {state.default_currency}):"
            )
        return (
            f"➕ <b>Новый заказ — шаг 3/4: Общая сумма</b>\n"
            f"Заказ: <b>{title_esc}</b>\n"
            f"Введите общую сумму (например: <code>1000$</code> или <code>5000000</code>, валюта по умолчанию: {state.default_currency}):"
        )
    if state.step == "initial_payment":
        tot_s = format_money(state.total_amount, state.currency or state.default_currency) if state.total_amount else ""
        if is_uz:
            return (
                f"➕ <b>Yangi buyurtma — 4/4-qadam: Oldindan to'lov (ixtiyoriy)</b>\n"
                f"Jami: <b>{tot_s}</b>\n"
                "Agar oldindan to'lov bo'lsa, summani (va usulini) yozing, masalan <code>300$ karta</code>, "
                "yoki <b>«Oldindan to'lovsiz»</b> tugmasini bosing:"
            )
        return (
            f"➕ <b>Новый заказ — шаг 4/4: Предоплата (необязательно)</b>\n"
            f"Сумма заказа: <b>{tot_s}</b>\n"
            "Если была предоплата — напишите сумму (и способ), например <code>300$ карта</code>, "
            "или нажмите <b>«Без предоплаты»</b>:"
        )
    if state.step == "contact":
        who_esc = html.escape(state.client_name or "—")
        if is_uz:
            return (
                f"📇 <b>Mijoz kontakti (ixtiyoriy)</b>\n"
                f"<b>{who_esc}</b> uchun telefon raqami yoki @username yozing, "
                "yoki <b>«O'tkazib yuborish»</b> tugmasini bosing:"
            )
        return (
            f"📇 <b>Контакт клиента (необязательно)</b>\n"
            f"Введите телефон или @username для <b>{who_esc}</b>, "
            "или нажмите <b>«Пропустить»</b>:"
        )
    if is_uz:
        return (
            "📅 <b>To'lov muddati (ixtiyoriy)</b>\n"
            "Muddatni yozing (masalan: <code>20.12.2026</code>), yoki <b>«O'tkazib yuborish»</b> tugmasini bosing:"
        )
    return (
        "📅 <b>Срок оплаты (необязательно)</b>\n"
        "Введите дату (например: <code>20.12.2026</code>), или нажмите <b>«Пропустить»</b>:"
    )


def build_orders_action_keyboard(lang: str = "ru", *, include_list: bool = False) -> InlineKeyboardMarkup:
    is_uz = normalize_lang(lang) == "uz"
    row1 = [
        InlineKeyboardButton(
            text="➕ Buyurtma qo'shish" if is_uz else "➕ Добавить заказ",
            callback_data="order:add",
        ),
        InlineKeyboardButton(
            text="🗑 Buyurtmani o'chirish" if is_uz else "🗑 Удалить заказ",
            callback_data="order:del_list",
        ),
    ]
    rows = [row1]
    if include_list:
        rows.append(
            [
                InlineKeyboardButton(
                    text="📦 Ochiq buyurtmalar" if is_uz else "📦 Открытые заказы",
                    callback_data="order:list",
                ),
                InlineKeyboardButton(
                    text="👥 Mijozlar ro'yxati" if is_uz else "👥 Список клиентов",
                    callback_data="clients:list:0",
                ),
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text="📈 Vizual grafiklar" if is_uz else "📈 Визуальные графики",
                    callback_data="charts:dashboard",
                ),
                InlineKeyboardButton(
                    text="⏳ Qarzlar grafigi" if is_uz else "⏳ График долгов",
                    callback_data="charts:debts",
                ),
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text="👥 Mijozlar ro'yxati" if is_uz else "👥 Список клиентов",
                    callback_data="clients:list:0",
                ),
                InlineKeyboardButton(
                    text="📈 Grafiklar" if is_uz else "📈 Графики",
                    callback_data="charts:dashboard",
                ),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


CLIENTS_PAGE_SIZE = 10


def build_clients_list_keyboard(
    clients: list[Client],
    debt_labels: dict[int, str],
    *,
    page: int = 0,
    lang: str = "ru",
) -> tuple[InlineKeyboardMarkup, int, int]:
    """Build paginated clickable client list keyboard. Returns (keyboard, safe_page, total_pages)."""
    from collections import Counter

    is_uz = normalize_lang(lang) == "uz"
    total_pages = max(1, (len(clients) + CLIENTS_PAGE_SIZE - 1) // CLIENTS_PAGE_SIZE)
    safe_page = max(0, min(page, total_pages - 1))
    start = safe_page * CLIENTS_PAGE_SIZE
    page_items = clients[start : start + CLIENTS_PAGE_SIZE]

    name_counts = Counter(c.normalized_name for c in clients)
    rows: list[list[InlineKeyboardButton]] = []
    for c in page_items:
        label = format_person_label(
            c.name,
            c.phone,
            c.telegram_username,
            has_duplicate=name_counts[c.normalized_name] > 1,
        )
        debt_s = debt_labels.get(c.id)
        btn_text = f"👤 {label} — ⏳ {debt_s}" if debt_s else f"👤 {label}"
        if len(btn_text) > 60:
            btn_text = btn_text[:57] + "..."
        rows.append(
            [
                InlineKeyboardButton(
                    text=btn_text,
                    callback_data=f"client:view:{c.id}:{safe_page}",
                )
            ]
        )

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if safe_page > 0:
            nav_row.append(
                InlineKeyboardButton(
                    text="⬅️ Oldingi" if is_uz else "⬅️ Назад",
                    callback_data=f"clients:list:{safe_page - 1}",
                )
            )
        nav_row.append(
            InlineKeyboardButton(
                text=f"{safe_page + 1} / {total_pages}",
                callback_data="clients:noop",
            )
        )
        if safe_page < total_pages - 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="Keyingi ➡️" if is_uz else "Вперёд ➡️",
                    callback_data=f"clients:list:{safe_page + 1}",
                )
            )
        rows.append(nav_row)

    rows.append(
        [
            InlineKeyboardButton(
                text="➕ Buyurtma qo'shish" if is_uz else "➕ Добавить заказ",
                callback_data="order:add",
            ),
            InlineKeyboardButton(
                text="✖️ Yopish" if is_uz else "✖️ Закрыть",
                callback_data="order:close",
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows), safe_page, total_pages


def build_wizard_step_keyboard(
    state: OrderWizardState,
    recent_clients: list[Client] | None = None,
) -> InlineKeyboardMarkup:
    is_uz = state.lang == "uz"
    rows: list[list[InlineKeyboardButton]] = []

    if state.step == "client" and recent_clients:
        pair: list[InlineKeyboardButton] = []
        for c in recent_clients[:6]:
            label = f"👤 {c.name[:24]}"
            pair.append(InlineKeyboardButton(text=label, callback_data=f"ordwiz:client:{c.id}"))
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)

    if state.step == "initial_payment":
        rows.append(
            [
                InlineKeyboardButton(
                    text="⏭ Oldindan to'lovsiz (0)" if is_uz else "⏭ Без предоплаты (0)",
                    callback_data="ordwiz:skip",
                )
            ]
        )
    elif state.step in ("contact", "due_date"):
        rows.append(
            [
                InlineKeyboardButton(
                    text="⏭ O'tkazib yuborish" if is_uz else "⏭ Пропустить",
                    callback_data="ordwiz:skip",
                )
            ]
        )

    rows.append(
        [
            InlineKeyboardButton(
                text="❌ Bekor qilish" if is_uz else "❌ Отмена",
                callback_data="ordwiz:cancel",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_delete_order_list_keyboard(
    deals: list[Deal],
    clients_map: dict[int, str],
    lang: str = "ru",
) -> InlineKeyboardMarkup:
    is_uz = normalize_lang(lang) == "uz"
    rows: list[list[InlineKeyboardButton]] = []
    for d in deals[:15]:
        c_name = clients_map.get(d.client_id, f"#{d.client_id}")
        rem_s = format_money(d.remaining_amount, d.currency)
        btn_text = f"🗑 #{d.id} {c_name} — {d.title} ({rem_s})"
        if len(btn_text) > 60:
            btn_text = btn_text[:57] + "..."
        rows.append([InlineKeyboardButton(text=btn_text, callback_data=f"order:del_ask:{d.id}")])

    rows.append(
        [
            InlineKeyboardButton(
                text="➕ Buyurtma qo'shish" if is_uz else "➕ Добавить заказ",
                callback_data="order:add",
            ),
            InlineKeyboardButton(
                text="✖️ Yopish" if is_uz else "✖️ Закрыть",
                callback_data="order:close",
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_delete_order_confirm_keyboard(deal_id: int, lang: str = "ru") -> InlineKeyboardMarkup:
    is_uz = normalize_lang(lang) == "uz"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"✅ Ha, #{deal_id} ni o'chirish" if is_uz else f"✅ Да, удалить #{deal_id}",
                    callback_data=f"order:del_confirm:{deal_id}",
                ),
                InlineKeyboardButton(
                    text="↩️ Orqaga" if is_uz else "↩️ Назад",
                    callback_data="order:del_list",
                ),
            ]
        ]
    )


def build_excel_import_keyboard(token: str, lang: str = "ru") -> InlineKeyboardMarkup:
    is_uz = normalize_lang(lang) == "uz"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ CRM bazasiga yuklash" if is_uz else "✅ Импортировать в CRM",
                    callback_data=f"xlimport:confirm:{token}",
                ),
                InlineKeyboardButton(
                    text="❌ Bekor qilish" if is_uz else "❌ Отмена",
                    callback_data=f"xlimport:cancel:{token}",
                ),
            ]
        ]
    )


def build_charts_keyboard(
    lang: str = "ru",
    *,
    currencies: list[str] | None = None,
    active_currency: str | None = None,
) -> InlineKeyboardMarkup:
    is_uz = normalize_lang(lang) == "uz"
    rows: list[list[InlineKeyboardButton]] = []
    if currencies and len(currencies) > 1:
        curr_row = []
        for curr in currencies[:4]:
            mark = "• " if curr == active_currency else ""
            curr_row.append(
                InlineKeyboardButton(
                    text=f"{mark}💱 {curr}",
                    callback_data=f"charts:dashboard:{curr}",
                )
            )
        rows.append(curr_row)

    rows.append(
        [
            InlineKeyboardButton(
                text="📊 Moliyaviy grafik" if is_uz else "📊 Фин. дашборд",
                callback_data="charts:dashboard",
            ),
            InlineKeyboardButton(
                text="⏳ Qarzlar grafigi" if is_uz else "⏳ График долгов",
                callback_data="charts:debts",
            ),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text="📄 PDF yuklash" if is_uz else "📄 Скачать PDF",
                callback_data="charts:export:pdf",
            ),
            InlineKeyboardButton(
                text="📗 Excel yuklash" if is_uz else "📗 Скачать Excel",
                callback_data="charts:export:xlsx",
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_company_request_cta_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🏢 Запросить открытие компании / Kompaniya ochish",
                    callback_data="compreq:start",
                )
            ]
        ]
    )


def build_company_request_admin_keyboard(request_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Разрешить открыть",
                    callback_data=f"compreq:approve:{request_id}",
                ),
                InlineKeyboardButton(
                    text="❌ Отклонить",
                    callback_data=f"compreq:reject:{request_id}",
                ),
            ]
        ]
    )
