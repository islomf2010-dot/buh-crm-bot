from __future__ import annotations

from buh_crm.core.models import Member, Transaction


class PermissionErrorCRM(Exception):
    """Raised when a user lacks permission for an accounting CRM action."""


def require_active_member(member: Member | None) -> Member:
    if member is None or not member.is_active:
        raise PermissionErrorCRM("⛔ Доступ запрещён. Вы не являетесь активным участником компании.")
    return member


def require_owner(member: Member | None) -> Member:
    active = require_active_member(member)
    if active.role != "owner":
        raise PermissionErrorCRM("⛔ Это действие доступно только владельцу компании.")
    return active


def can_access_audit(member: Member | None) -> bool:
    return member is not None and member.is_active and member.role == "owner"


def can_modify_transaction(member: Member | None, tx: Transaction) -> bool:
    if member is None or not member.is_active:
        return False
    if member.role == "owner":
        return True
    return tx.created_by == member.telegram_id


def can_create_company(telegram_id: int, allowed_creator_ids: tuple[int, ...] | set[int] | list[int] | None) -> bool:
    """Return True if telegram_id is allowed to open/create a company in this bot."""
    if not allowed_creator_ids:
        return True
    return telegram_id in allowed_creator_ids


def require_company_creator(
    telegram_id: int,
    allowed_creator_ids: tuple[int, ...] | set[int] | list[int] | None,
) -> None:
    if not can_create_company(telegram_id, allowed_creator_ids):
        raise PermissionErrorCRM(
            "⛔ Открывать компанию может только администратор бота.\n"
            "⛔ Kompaniyani faqat bot administratori ochishi mumkin."
        )
