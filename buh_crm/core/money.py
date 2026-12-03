from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

TWO_PLACES = Decimal("0.01")

_CURRENCY_ALIASES: dict[str, str] = {
    "$": "USD",
    "usd": "USD",
    "долл": "USD",
    "доллар": "USD",
    "долларов": "USD",
    "доллара": "USD",
    "бакс": "USD",
    "баксов": "USD",
    "сум": "UZS",
    "сумов": "UZS",
    "сума": "UZS",
    "uzs": "UZS",
    "so'm": "UZS",
    "som": "UZS",
    "сўм": "UZS",
    "руб": "RUB",
    "рубль": "RUB",
    "рублей": "RUB",
    "рубля": "RUB",
    "rub": "RUB",
    "₽": "RUB",
    "€": "EUR",
    "eur": "EUR",
    "евро": "EUR",
}


def parse_decimal(value: str | int | Decimal, *, allow_zero: bool = False) -> Decimal:
    """Parse a positive monetary value into a quantized 2-decimal Decimal."""
    if isinstance(value, bool):
        raise ValueError("Сумма не может быть булевым значением.")
    if isinstance(value, float):
        raise ValueError("Используйте строку или Decimal вместо float для точных расчётов.")

    if isinstance(value, Decimal):
        raw = value
    else:
        cleaned = str(value).strip()
        cleaned = cleaned.replace(" ", "").replace("\u00a0", "").replace("_", "").replace(",", ".")
        if not cleaned:
            raise ValueError("Сумма не указана.")
        try:
            raw = Decimal(cleaned)
        except InvalidOperation as exc:
            raise ValueError(f"Некорректная сумма: {value!r}") from exc

    if not raw.is_finite():
        raise ValueError("Сумма должна быть конечным числом.")

    quantized = raw.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    if allow_zero:
        if quantized < Decimal("0.00"):
            raise ValueError("Сумма не может быть отрицательной.")
    else:
        if quantized <= Decimal("0.00"):
            raise ValueError("Сумма должна быть больше нуля.")
    return quantized


def format_decimal(value: Decimal) -> str:
    """Canonical 2-decimal string for SQLite storage."""
    return f"{value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP):.2f}"


def normalize_currency(raw: str | None, default: str = "UZS") -> str:
    if not raw or not raw.strip():
        return default.upper()
    cleaned = raw.strip().lower().rstrip(".")
    if cleaned in _CURRENCY_ALIASES:
        return _CURRENCY_ALIASES[cleaned]
    for alias, code in _CURRENCY_ALIASES.items():
        if cleaned.startswith(alias) and len(alias) >= 3:
            return code
    code_only = re.sub(r"[^a-zA-Z]", "", raw).upper()
    if 2 <= len(code_only) <= 5:
        return code_only
    return default.upper()


def format_money(value: Decimal, currency: str) -> str:
    """Human-readable money formatting with thin space thousands separators."""
    quantized = value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    sign = "-" if quantized < 0 else ""
    abs_val = abs(quantized)
    whole, frac = f"{abs_val:.2f}".split(".")
    whole_spaced = f"{int(whole):,}".replace(",", " ")
    curr = currency.upper()
    if frac == "00" and curr == "UZS":
        return f"{sign}{whole_spaced} {curr}"
    return f"{sign}{whole_spaced}.{frac} {curr}"


def normalize_phone(raw: str | None) -> str | None:
    """Normalize a phone string to E.164-like '+<digits>' format, or None if empty."""
    if not raw or not raw.strip():
        return None
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return None
    return f"+{digits}"
