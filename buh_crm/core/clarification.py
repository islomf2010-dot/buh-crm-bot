from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from buh_crm.core.i18n import Lang, normalize_lang
from buh_crm.core.money import parse_decimal

_GENERIC_REASONS = {"", "прочее", "расход", "приход", "оплата", "other", "boshqa", "xarajat", "kirim"}


@dataclass
class PendingClarification:
    user_id: int
    intent: str  # "create_deal" | "record_transaction"
    payload: dict[str, Any]
    missing_required: list[str]
    missing_optional: list[str]
    raw_message: str
    lang: Lang = "ru"
    created_ts: float = field(default_factory=time.monotonic)


class ClarificationStore:
    def __init__(self, ttl_seconds: int = 900) -> None:
        self._ttl_seconds = ttl_seconds
        self._items: dict[int, PendingClarification] = {}

    def put(self, item: PendingClarification) -> None:
        self._items[item.user_id] = item

    def get(self, user_id: int) -> PendingClarification | None:
        item = self._items.get(user_id)
        if item is None:
            return None
        if time.monotonic() - item.created_ts > self._ttl_seconds:
            self._items.pop(user_id, None)
            return None
        return item

    def pop(self, user_id: int) -> PendingClarification | None:
        item = self.get(user_id)
        if item is not None:
            self._items.pop(user_id, None)
        return item

    def clear(self, user_id: int) -> None:
        self._items.pop(user_id, None)


def find_missing_deal_fields(
    payload: dict[str, Any],
    *,
    existing_client_has_contact: bool,
) -> tuple[list[str], list[str]]:
    """Return (missing_required, missing_optional) for a create_deal payload."""
    required: list[str] = []
    optional: list[str] = []

    if not payload.get("client_id") and not str(payload.get("client_name") or "").strip():
        required.append("client_name")
    if not str(payload.get("title") or "").strip():
        required.append("title")
    if not payload.get("total_amount"):
        required.append("total_amount")

    has_payload_contact = bool(
        str(payload.get("client_phone") or "").strip()
        or str(payload.get("client_username") or "").strip()
    )
    if not existing_client_has_contact and not has_payload_contact:
        optional.append("client_contact")

    # Check whether deal has unpaid remainder requiring a due date
    has_debt = True
    try:
        if payload.get("total_amount") and payload.get("initial_payment") not in (None, ""):
            tot = parse_decimal(str(payload["total_amount"]))
            init = parse_decimal(str(payload["initial_payment"]), allow_zero=True)
            if init >= tot:
                has_debt = False
    except ValueError:
        pass

    if has_debt and not str(payload.get("due_date") or "").strip():
        optional.append("due_date")

    if payload.get("initial_payment") not in (None, "") and not str(payload.get("source") or "").strip():
        optional.append("source")

    # Only prompt if a required field is missing OR contact is missing on a new/contactless client
    if required or "client_contact" in optional:
        return required, optional
    return [], []


def find_missing_transaction_fields(payload: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Return (missing_required, missing_optional) for a record_transaction payload."""
    required: list[str] = []
    optional: list[str] = []

    if not payload.get("amount"):
        required.append("amount")

    cat = str(payload.get("category") or "").strip().lower()
    comment = str(payload.get("comment") or "").strip()
    client_name = str(payload.get("client_name") or "").strip()
    has_reason = (cat not in _GENERIC_REASONS) or bool(comment) or bool(client_name)
    if not has_reason:
        required.append("reason")

    if not str(payload.get("source") or "").strip():
        optional.append("source")

    if required:
        return required, optional
    return [], []


_FIELD_QUESTIONS: dict[str, dict[Lang, str]] = {
    "client_name": {
        "ru": "Имя клиента (кто дал заказ)?",
        "uz": "Mijozning ismi (kim buyurtma berdi)?",
    },
    "title": {
        "ru": "За что именно заказ (название услуги/товара)?",
        "uz": "Buyurtma nima uchun (xizmat yoki mahsulot nomi)?",
    },
    "total_amount": {
        "ru": "Общая сумма заказа и валюта?",
        "uz": "Buyurtmaning umumiy summasi va valyutasi?",
    },
    "client_contact": {
        "ru": "Контактная информация клиента (телефон или @username)?",
        "uz": "Mijoz kontakti (telefon raqami yoki @username)?",
    },
    "due_date": {
        "ru": "До какого срока оплата (например, 15.12.2026)?",
        "uz": "To'lov qaysi muddatgacha (masalan, 15.12.2026)?",
    },
    "source": {
        "ru": "Откуда / каким способом деньги (карта, наличные, Click, Payme)?",
        "uz": "Pul qayerdan / qaysi usulda (karta, naqd, Click, Payme)?",
    },
    "amount": {
        "ru": "Какая сумма операции?",
        "uz": "Operatsiya summasi qancha?",
    },
    "reason": {
        "ru": "За что именно (назначение / причина)?",
        "uz": "Nima uchun (sababi / maqsadi)?",
    },
}


def format_clarification_prompt(pending: PendingClarification) -> str:
    lang = normalize_lang(pending.lang)
    p = pending.payload

    if pending.intent == "create_deal":
        who = p.get("client_name") or ("клиента" if lang == "ru" else "mijoz")
        amt = f"{p.get('total_amount')} {p.get('currency') or ''}".strip() if p.get("total_amount") else ""
        if lang == "uz":
            header = f"📝 Buyurtmani tushundim ({who}{', ' + amt if amt else ''}), lekin ma'lumot yetarli emas. Iltimos, aniqlashtiring:"
        else:
            header = f"📝 Понял заказ ({who}{', ' + amt if amt else ''}), но данных пока мало. Уточните, пожалуйста:"
    else:
        amt = f"{p.get('amount')} {p.get('currency') or ''}".strip() if p.get("amount") else ""
        if lang == "uz":
            header = f"📝 Operatsiyani tushundim ({amt}), lekin ma'lumot yetarli emas. Iltimos, aniqlashtiring:"
        else:
            header = f"📝 Понял операцию ({amt}), но данных не хватает. Уточните, пожалуйста:"

    lines = [header]
    all_fields = pending.missing_required + pending.missing_optional
    for key in all_fields:
        q = _FIELD_QUESTIONS.get(key, {}).get(lang, key)
        lines.append(f"• {q}")

    if not pending.missing_required and pending.missing_optional:
        if lang == "uz":
            lines.append("\nBitta xabarda yozing, yoki ixtiyoriy maydonlarsiz saqlash uchun «o'tkazib yuborish» deb yozing.")
        else:
            lines.append("\nОтветьте одним сообщением или напишите «пропустить», чтобы сохранить без необязательных полей.")
    else:
        if lang == "uz":
            lines.append("\nBitta xabarda javob yozing (bekor qilish uchun — «bekor»).")
        else:
            lines.append("\nОтветьте одним сообщением (или напишите «отмена»).")

    return "\n".join(lines)
