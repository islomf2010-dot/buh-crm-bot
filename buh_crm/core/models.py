from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

Role = Literal["owner", "member"]
DealStatus = Literal["open", "partial", "paid", "cancelled"]
TxKind = Literal["income", "expense"]


@dataclass(frozen=True)
class Company:
    id: int
    name: str
    owner_id: int
    default_currency: str
    timezone: str
    reminder_time: str
    created_at: str


@dataclass(frozen=True)
class Member:
    telegram_id: int
    full_name: str
    normalized_name: str
    username: str | None
    phone: str | None
    position: str | None
    role: Role
    is_active: bool
    added_by: int
    created_at: str
    language: str = "ru"
    company_id: int = 1


@dataclass(frozen=True)
class Invite:
    code: str
    full_name: str | None
    phone: str | None
    position: str | None
    created_by: int
    used_by: int | None
    expires_at: str
    created_at: str
    company_id: int = 1


@dataclass(frozen=True)
class Client:
    id: int
    name: str
    normalized_name: str
    company_name: str | None
    phone: str | None
    telegram_username: str | None
    whatsapp_phone: str | None
    notes: str | None
    created_by: int
    created_at: str
    updated_at: str
    company_id: int = 1


@dataclass(frozen=True)
class Deal:
    id: int
    client_id: int
    title: str
    total_amount: Decimal
    paid_amount: Decimal
    currency: str
    due_date: str | None
    status: DealStatus
    reported_by: int
    notes: str | None
    created_at: str
    closed_at: str | None
    company_id: int = 1

    @property
    def remaining_amount(self) -> Decimal:
        rem = self.total_amount - self.paid_amount
        return rem if rem > Decimal("0.00") else Decimal("0.00")


@dataclass(frozen=True)
class Transaction:
    id: int
    kind: TxKind
    amount: Decimal
    currency: str
    source: str
    category: str
    client_id: int | None
    deal_id: int | None
    comment: str | None
    tx_date: str
    month: str
    created_by: int
    created_at: str
    updated_at: str
    is_deleted: bool
    company_id: int = 1


@dataclass(frozen=True)
class AuditEntry:
    id: int
    month: str
    user_id: int
    user_name: str
    event_type: str
    raw_message: str
    intent: str | None
    action_summary: str
    before_json: str | None
    after_json: str | None
    created_at: str
    company_id: int = 1


CompanyRequestStatus = Literal["pending", "approved", "rejected"]


@dataclass(frozen=True)
class CompanyRequest:
    id: int
    requester_id: int
    requester_name: str
    requester_username: str | None
    company_name: str
    status: CompanyRequestStatus
    reviewed_by: int | None
    company_id: int | None
    created_at: str
    reviewed_at: str | None
