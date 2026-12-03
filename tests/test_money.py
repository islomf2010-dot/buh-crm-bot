from decimal import Decimal
import pytest

from buh_crm.core.money import (
    format_decimal,
    format_money,
    normalize_currency,
    normalize_phone,
    parse_decimal,
)
from buh_crm.core.models import Deal


def test_parse_decimal_exact_and_rejects_non_positive():
    assert parse_decimal("500") == Decimal("500.00")
    assert parse_decimal("200 000,5") == Decimal("200000.50")
    assert parse_decimal("1_500_000.255") == Decimal("1500000.26")
    assert format_decimal(Decimal("12.5")) == "12.50"
    with pytest.raises(ValueError):
        parse_decimal("0")
    with pytest.raises(ValueError):
        parse_decimal("-100")


def test_currency_normalization_and_formatting():
    assert normalize_currency("$") == "USD"
    assert normalize_currency("сум") == "UZS"
    assert normalize_currency("руб") == "RUB"
    assert normalize_currency("€") == "EUR"
    assert normalize_currency(None, default="UZS") == "UZS"
    assert format_money(Decimal("1250000.00"), "UZS") == "1 250 000 UZS"
    assert format_money(Decimal("500.50"), "USD") == "500.50 USD"


def test_normalize_phone_and_deal_remaining():
    assert normalize_phone("998 (90) 123-45-67") == "+998901234567"
    assert normalize_phone("+998 99 111 22 33") == "+998991112233"
    assert normalize_phone("   ") is None
    deal = Deal(
        id=1,
        client_id=1,
        title="Сайт",
        total_amount=Decimal("1000.00"),
        paid_amount=Decimal("300.00"),
        currency="USD",
        due_date=None,
        status="partial",
        reported_by=10,
        notes=None,
        created_at="2026-12-02T10:00:00+05:00",
        closed_at=None,
    )
    assert deal.remaining_amount == Decimal("700.00")
