from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from buh_crm.core.models import Client, Member
from buh_crm.core.money import normalize_phone


def normalize_name(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip()).lower()


def _clean_username(username: str | None) -> str | None:
    if not username:
        return None
    cleaned = username.strip().lstrip("@").lower()
    return cleaned or None


def format_person_label(
    name: str,
    phone: str | None,
    username: str | None,
    *,
    has_duplicate: bool,
) -> str:
    if not has_duplicate:
        return name
    parts: list[str] = []
    if phone:
        parts.append(phone)
    if username:
        parts.append(f"@{username.lstrip('@')}")
    if not parts:
        return name
    return f"{name} ({', '.join(parts)})"


def _extract_contacts(record: Client | Member) -> tuple[str | None, str | None]:
    phone = normalize_phone(record.phone)
    if isinstance(record, Client):
        username = _clean_username(record.telegram_username)
    else:
        username = _clean_username(record.username)
    return phone, username


def check_duplicate_contact_requirement(
    existing: list[Client] | list[Member],
    phone: str | None,
    username: str | None,
) -> str | None:
    """Return an error message if a same-name record requires distinct contact info, else None."""
    if not existing:
        return None

    norm_phone = normalize_phone(phone)
    norm_user = _clean_username(username)

    existing_descriptions = []
    existing_phones: set[str] = set()
    existing_users: set[str] = set()
    for item in existing:
        e_phone, e_user = _extract_contacts(item)
        if e_phone:
            existing_phones.add(e_phone)
        if e_user:
            existing_users.add(e_user)
        name = item.name if isinstance(item, Client) else item.full_name
        existing_descriptions.append(
            format_person_label(name, e_phone, e_user, has_duplicate=True)
        )

    existing_preview = ", ".join(existing_descriptions[:3])
    if not norm_phone and not norm_user:
        return (
            f"В базе уже есть человек с таким именем: {existing_preview}. "
            "Укажите телефон или @username нового человека, чтобы их не путать."
        )

    phone_conflicts = norm_phone is not None and norm_phone in existing_phones
    user_conflicts = norm_user is not None and norm_user in existing_users
    if phone_conflicts or user_conflicts:
        return (
            f"Указанные контакты совпадают с существующей записью ({existing_preview}). "
            "Укажите отличающийся телефон или @username."
        )

    return None


@dataclass(frozen=True)
class DisambiguationOption:
    entity_id: int
    label: str


@dataclass(frozen=True)
class PendingDisambiguation:
    user_id: int
    entity_kind: str  # "client" | "member" | "deal"
    action: str
    payload: dict[str, Any]
    options: list[DisambiguationOption]
    raw_message: str
    created_ts: float = field(default_factory=time.monotonic)


class DisambiguationStore:
    def __init__(self, ttl_seconds: int = 600) -> None:
        self._ttl_seconds = ttl_seconds
        self._items: dict[int, PendingDisambiguation] = {}

    def put(self, pending: PendingDisambiguation) -> None:
        self._items[pending.user_id] = pending

    def get(self, user_id: int) -> PendingDisambiguation | None:
        item = self._items.get(user_id)
        if item is None:
            return None
        if time.monotonic() - item.created_ts > self._ttl_seconds:
            self._items.pop(user_id, None)
            return None
        return item

    def pop(self, user_id: int) -> PendingDisambiguation | None:
        item = self.get(user_id)
        if item is not None:
            self._items.pop(user_id, None)
        return item

    def clear(self, user_id: int) -> None:
        self._items.pop(user_id, None)
