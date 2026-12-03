from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo

from buh_crm.core.models import (
    AuditEntry,
    Client,
    Company,
    CompanyRequest,
    Deal,
    Invite,
    Member,
    Role,
    Transaction,
    TxKind,
)
from buh_crm.core.money import format_decimal, normalize_phone
from buh_crm.db.schema import init_db


def _norm_name(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip()).lower()


def _clean_username(username: str | None) -> str | None:
    if not username:
        return None
    cleaned = username.strip().lstrip("@")
    return cleaned or None


def _now_iso(tz_name: str = "Asia/Tashkent") -> str:
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = timezone.utc
    return datetime.now(tz).isoformat(timespec="seconds")


class Repository:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        conn = init_db(db_path)
        conn.close()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _tz_name(self, conn: sqlite3.Connection, company_id: int | None = None) -> str:
        if company_id is not None:
            row = conn.execute("SELECT timezone FROM company WHERE id = ?", (company_id,)).fetchone()
        else:
            row = conn.execute("SELECT timezone FROM company ORDER BY id ASC LIMIT 1").fetchone()
        return str(row["timezone"]) if row else "Asia/Tashkent"

    @staticmethod
    def _resolve_company_id(
        conn: sqlite3.Connection,
        company_id: int | None = None,
        *,
        member_id: int | None = None,
        client_id: int | None = None,
    ) -> int:
        if company_id is not None:
            return company_id
        if member_id is not None:
            row = conn.execute("SELECT company_id FROM members WHERE telegram_id = ?", (member_id,)).fetchone()
            if row is not None and row["company_id"] is not None:
                return int(row["company_id"])
        if client_id is not None:
            row = conn.execute("SELECT company_id FROM clients WHERE id = ?", (client_id,)).fetchone()
            if row is not None and row["company_id"] is not None:
                return int(row["company_id"])
        row = conn.execute("SELECT id FROM company ORDER BY id ASC LIMIT 1").fetchone()
        return int(row["id"]) if row else 1

    # ---- Row mappers ----

    @staticmethod
    def _row_to_company(row: sqlite3.Row) -> Company:
        return Company(
            id=int(row["id"]),
            name=str(row["name"]),
            owner_id=int(row["owner_id"]),
            default_currency=str(row["default_currency"]),
            timezone=str(row["timezone"]),
            reminder_time=str(row["reminder_time"]),
            created_at=str(row["created_at"]),
        )

    @staticmethod
    def _row_to_member(row: sqlite3.Row) -> Member:
        keys = row.keys()
        lang = str(row["language"]) if "language" in keys and row["language"] else "ru"
        cid = int(row["company_id"]) if "company_id" in keys and row["company_id"] is not None else 1
        return Member(
            telegram_id=int(row["telegram_id"]),
            full_name=str(row["full_name"]),
            normalized_name=str(row["normalized_name"]),
            username=row["username"],
            phone=row["phone"],
            position=row["position"],
            role=row["role"],
            is_active=bool(row["is_active"]),
            added_by=int(row["added_by"]),
            created_at=str(row["created_at"]),
            language=lang,
            company_id=cid,
        )

    @staticmethod
    def _row_to_invite(row: sqlite3.Row) -> Invite:
        keys = row.keys()
        cid = int(row["company_id"]) if "company_id" in keys and row["company_id"] is not None else 1
        return Invite(
            code=str(row["code"]),
            full_name=row["full_name"],
            phone=row["phone"],
            position=row["position"],
            created_by=int(row["created_by"]),
            used_by=int(row["used_by"]) if row["used_by"] is not None else None,
            expires_at=str(row["expires_at"]),
            created_at=str(row["created_at"]),
            company_id=cid,
        )

    @staticmethod
    def _row_to_client(row: sqlite3.Row) -> Client:
        keys = row.keys()
        cid = int(row["company_id"]) if "company_id" in keys and row["company_id"] is not None else 1
        return Client(
            id=int(row["id"]),
            name=str(row["name"]),
            normalized_name=str(row["normalized_name"]),
            company_name=row["company_name"],
            phone=row["phone"],
            telegram_username=row["telegram_username"],
            whatsapp_phone=row["whatsapp_phone"],
            notes=row["notes"],
            created_by=int(row["created_by"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            company_id=cid,
        )

    @staticmethod
    def _row_to_deal(row: sqlite3.Row) -> Deal:
        keys = row.keys()
        cid = int(row["company_id"]) if "company_id" in keys and row["company_id"] is not None else 1
        return Deal(
            id=int(row["id"]),
            client_id=int(row["client_id"]),
            title=str(row["title"]),
            total_amount=Decimal(str(row["total_amount"])),
            paid_amount=Decimal(str(row["paid_amount"])),
            currency=str(row["currency"]),
            due_date=row["due_date"],
            status=row["status"],
            reported_by=int(row["reported_by"]),
            notes=row["notes"],
            created_at=str(row["created_at"]),
            closed_at=row["closed_at"],
            company_id=cid,
        )

    @staticmethod
    def _row_to_tx(row: sqlite3.Row) -> Transaction:
        keys = row.keys()
        cid = int(row["company_id"]) if "company_id" in keys and row["company_id"] is not None else 1
        return Transaction(
            id=int(row["id"]),
            kind=row["kind"],
            amount=Decimal(str(row["amount"])),
            currency=str(row["currency"]),
            source=str(row["source"]),
            category=str(row["category"]),
            client_id=int(row["client_id"]) if row["client_id"] is not None else None,
            deal_id=int(row["deal_id"]) if row["deal_id"] is not None else None,
            comment=row["comment"],
            tx_date=str(row["tx_date"]),
            month=str(row["month"]),
            created_by=int(row["created_by"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            is_deleted=bool(row["is_deleted"]),
            company_id=cid,
        )

    @staticmethod
    def _row_to_audit(row: sqlite3.Row) -> AuditEntry:
        keys = row.keys()
        cid = int(row["company_id"]) if "company_id" in keys and row["company_id"] is not None else 1
        return AuditEntry(
            id=int(row["id"]),
            month=str(row["month"]),
            user_id=int(row["user_id"]),
            user_name=str(row["user_name"]),
            event_type=str(row["event_type"]),
            raw_message=str(row["raw_message"]),
            intent=row["intent"],
            action_summary=str(row["action_summary"]),
            before_json=row["before_json"],
            after_json=row["after_json"],
            created_at=str(row["created_at"]),
            company_id=cid,
        )

    @staticmethod
    def _row_to_company_request(row: sqlite3.Row) -> CompanyRequest:
        return CompanyRequest(
            id=int(row["id"]),
            requester_id=int(row["requester_id"]),
            requester_name=str(row["requester_name"]),
            requester_username=row["requester_username"],
            company_name=str(row["company_name"]),
            status=row["status"],
            reviewed_by=int(row["reviewed_by"]) if row["reviewed_by"] is not None else None,
            company_id=int(row["company_id"]) if row["company_id"] is not None else None,
            created_at=str(row["created_at"]),
            reviewed_at=row["reviewed_at"],
        )

    # ---- Company ----

    def get_company(self, company_id: int | None = None) -> Company | None:
        with self._connect() as conn:
            if company_id is not None:
                row = conn.execute("SELECT * FROM company WHERE id = ?", (company_id,)).fetchone()
            else:
                row = conn.execute("SELECT * FROM company ORDER BY id ASC LIMIT 1").fetchone()
            return self._row_to_company(row) if row else None

    def list_companies(self) -> list[Company]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM company ORDER BY id ASC").fetchall()
            return [self._row_to_company(r) for r in rows]

    def get_company_for_user(self, telegram_id: int) -> Company | None:
        member = self.get_member(telegram_id)
        if member is None:
            return None
        return self.get_company(member.company_id)

    def create_company(
        self,
        name: str,
        owner_id: int,
        owner_name: str,
        owner_username: str | None = None,
        owner_phone: str | None = None,
        default_currency: str = "UZS",
        timezone_name: str = "Asia/Tashkent",
        reminder_time: str = "10:00",
    ) -> Company:
        now = _now_iso(timezone_name)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO company (name, owner_id, default_currency, timezone, reminder_time, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (name.strip(), owner_id, default_currency.upper(), timezone_name, reminder_time, now),
            )
            company_id = int(cur.lastrowid)
            existing_member = conn.execute(
                "SELECT telegram_id FROM members WHERE telegram_id = ?", (owner_id,)
            ).fetchone()
            if existing_member is None:
                conn.execute(
                    """
                    INSERT INTO members (telegram_id, company_id, full_name, normalized_name, username, phone, position, role, is_active, added_by, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'owner', 1, ?, ?)
                    """,
                    (
                        owner_id,
                        company_id,
                        owner_name.strip(),
                        _norm_name(owner_name),
                        _clean_username(owner_username),
                        normalize_phone(owner_phone),
                        "Владелец",
                        owner_id,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE members
                    SET company_id = ?, full_name = ?, normalized_name = ?, username = ?, phone = ?, position = ?, role = 'owner', is_active = 1
                    WHERE telegram_id = ?
                    """,
                    (
                        company_id,
                        owner_name.strip(),
                        _norm_name(owner_name),
                        _clean_username(owner_username),
                        normalize_phone(owner_phone),
                        "Владелец",
                        owner_id,
                    ),
                )
            row = conn.execute("SELECT * FROM company WHERE id = ?", (company_id,)).fetchone()
            assert row is not None
            return self._row_to_company(row)

    def update_company(
        self,
        *,
        company_id: int | None = None,
        name: str | None = None,
        default_currency: str | None = None,
        timezone_name: str | None = None,
        reminder_time: str | None = None,
    ) -> Company:
        with self._connect() as conn:
            target_id = company_id if company_id is not None else self._resolve_company_id(conn)
            current = conn.execute("SELECT * FROM company WHERE id = ?", (target_id,)).fetchone()
            if current is None:
                raise ValueError("Компания ещё не создана.")
            conn.execute(
                """
                UPDATE company
                SET name = ?, default_currency = ?, timezone = ?, reminder_time = ?
                WHERE id = ?
                """,
                (
                    name.strip() if name else current["name"],
                    default_currency.upper() if default_currency else current["default_currency"],
                    timezone_name.strip() if timezone_name else current["timezone"],
                    reminder_time.strip() if reminder_time else current["reminder_time"],
                    target_id,
                ),
            )
            row = conn.execute("SELECT * FROM company WHERE id = ?", (target_id,)).fetchone()
            assert row is not None
            return self._row_to_company(row)

    # ---- Members ----

    def get_member(self, telegram_id: int, *, company_id: int | None = None) -> Member | None:
        with self._connect() as conn:
            if company_id is not None:
                row = conn.execute(
                    "SELECT * FROM members WHERE telegram_id = ? AND company_id = ?",
                    (telegram_id, company_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM members WHERE telegram_id = ?", (telegram_id,)
                ).fetchone()
            return self._row_to_member(row) if row else None

    def list_members(self, active_only: bool = True, *, company_id: int | None = None) -> list[Member]:
        clauses: list[str] = []
        params: list[object] = []
        if active_only:
            clauses.append("is_active = 1")
        if company_id is not None:
            clauses.append("company_id = ?")
            params.append(company_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order = "role DESC, full_name ASC" if active_only else "is_active DESC, role DESC, full_name ASC"
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM members {where} ORDER BY {order}",
                tuple(params),
            ).fetchall()
            return [self._row_to_member(r) for r in rows]

    def find_members_by_normalized_name(
        self,
        norm_name: str,
        active_only: bool = True,
        *,
        company_id: int | None = None,
    ) -> list[Member]:
        clauses = ["normalized_name = ?"]
        params: list[object] = [norm_name]
        if active_only:
            clauses.append("is_active = 1")
        if company_id is not None:
            clauses.append("company_id = ?")
            params.append(company_id)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM members WHERE {' AND '.join(clauses)} ORDER BY telegram_id ASC",
                tuple(params),
            ).fetchall()
            return [self._row_to_member(r) for r in rows]

    def upsert_member(
        self,
        telegram_id: int,
        full_name: str,
        username: str | None = None,
        phone: str | None = None,
        position: str | None = None,
        role: Role = "member",
        added_by: int = 0,
        is_active: bool = True,
        company_id: int | None = None,
    ) -> Member:
        with self._connect() as conn:
            cid = self._resolve_company_id(conn, company_id, member_id=added_by or None)
            now = _now_iso(self._tz_name(conn, cid))
            existing = conn.execute(
                "SELECT * FROM members WHERE telegram_id = ?", (telegram_id,)
            ).fetchone()
            clean_user = _clean_username(username)
            clean_phone = normalize_phone(phone)
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO members (telegram_id, company_id, full_name, normalized_name, username, phone, position, role, is_active, added_by, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        telegram_id,
                        cid,
                        full_name.strip(),
                        _norm_name(full_name),
                        clean_user,
                        clean_phone,
                        position.strip() if position else None,
                        role,
                        1 if is_active else 0,
                        added_by,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE members
                    SET company_id = ?, full_name = ?, normalized_name = ?, username = ?, phone = ?, position = ?, role = ?, is_active = ?
                    WHERE telegram_id = ?
                    """,
                    (
                        cid if company_id is not None else int(existing["company_id"]),
                        full_name.strip(),
                        _norm_name(full_name),
                        clean_user if clean_user is not None else existing["username"],
                        clean_phone if clean_phone is not None else existing["phone"],
                        position.strip() if position is not None else existing["position"],
                        role,
                        1 if is_active else 0,
                        telegram_id,
                    ),
                )
            row = conn.execute(
                "SELECT * FROM members WHERE telegram_id = ?", (telegram_id,)
            ).fetchone()
            assert row is not None
            return self._row_to_member(row)

    def deactivate_member(self, telegram_id: int) -> Member | None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE members SET is_active = 0 WHERE telegram_id = ?", (telegram_id,)
            )
            row = conn.execute(
                "SELECT * FROM members WHERE telegram_id = ?", (telegram_id,)
            ).fetchone()
            return self._row_to_member(row) if row else None

    def set_member_language(self, telegram_id: int, language: str) -> Member | None:
        norm = "uz" if language.strip().lower() == "uz" else "ru"
        with self._connect() as conn:
            conn.execute(
                "UPDATE members SET language = ? WHERE telegram_id = ?",
                (norm, telegram_id),
            )
            row = conn.execute(
                "SELECT * FROM members WHERE telegram_id = ?", (telegram_id,)
            ).fetchone()
            return self._row_to_member(row) if row else None

    # ---- Invites ----

    def create_invite(
        self,
        code: str,
        created_by: int,
        expires_at: str,
        full_name: str | None = None,
        phone: str | None = None,
        position: str | None = None,
        company_id: int | None = None,
    ) -> Invite:
        with self._connect() as conn:
            cid = self._resolve_company_id(conn, company_id, member_id=created_by)
            now = _now_iso(self._tz_name(conn, cid))
            conn.execute(
                """
                INSERT INTO invites (code, company_id, full_name, phone, position, created_by, used_by, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    code.strip().upper(),
                    cid,
                    full_name.strip() if full_name else None,
                    normalize_phone(phone),
                    position.strip() if position else None,
                    created_by,
                    expires_at,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM invites WHERE code = ?", (code.strip().upper(),)).fetchone()
            assert row is not None
            return self._row_to_invite(row)

    def get_invite(self, code: str) -> Invite | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM invites WHERE code = ?", (code.strip().upper(),)
            ).fetchone()
            return self._row_to_invite(row) if row else None

    def mark_invite_used(self, code: str, telegram_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE invites SET used_by = ? WHERE code = ?",
                (telegram_id, code.strip().upper()),
            )

    # ---- Clients ----

    def get_client(self, client_id: int, *, company_id: int | None = None) -> Client | None:
        with self._connect() as conn:
            if company_id is not None:
                row = conn.execute(
                    "SELECT * FROM clients WHERE id = ? AND company_id = ?", (client_id, company_id)
                ).fetchone()
            else:
                row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
            return self._row_to_client(row) if row else None

    def list_clients(self, *, company_id: int | None = None) -> list[Client]:
        with self._connect() as conn:
            if company_id is not None:
                rows = conn.execute(
                    "SELECT * FROM clients WHERE company_id = ? ORDER BY name ASC, id ASC",
                    (company_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM clients ORDER BY name ASC, id ASC").fetchall()
            return [self._row_to_client(r) for r in rows]

    def find_clients_by_normalized_name(
        self, norm_name: str, *, company_id: int | None = None
    ) -> list[Client]:
        with self._connect() as conn:
            if company_id is not None:
                rows = conn.execute(
                    "SELECT * FROM clients WHERE normalized_name = ? AND company_id = ? ORDER BY id ASC",
                    (norm_name, company_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM clients WHERE normalized_name = ? ORDER BY id ASC", (norm_name,)
                ).fetchall()
            return [self._row_to_client(r) for r in rows]

    def search_clients(self, query: str, *, company_id: int | None = None) -> list[Client]:
        q = query.strip().lower()
        if not q:
            return []
        like = f"%{q}%"
        digits = re.sub(r"\D", "", q)
        c_filter = "company_id = ? AND " if company_id is not None else ""
        c_prefix: tuple[object, ...] = (company_id,) if company_id is not None else ()
        with self._connect() as conn:
            if digits:
                rows = conn.execute(
                    f"""
                    SELECT * FROM clients
                    WHERE {c_filter}(normalized_name LIKE ?
                       OR LOWER(COALESCE(company_name, '')) LIKE ?
                       OR LOWER(COALESCE(telegram_username, '')) LIKE ?
                       OR COALESCE(phone, '') LIKE ?
                       OR COALESCE(whatsapp_phone, '') LIKE ?)
                    ORDER BY id ASC
                    """,
                    c_prefix + (like, like, like, f"%{digits}%", f"%{digits}%"),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT * FROM clients
                    WHERE {c_filter}(normalized_name LIKE ?
                       OR LOWER(COALESCE(company_name, '')) LIKE ?
                       OR LOWER(COALESCE(telegram_username, '')) LIKE ?)
                    ORDER BY id ASC
                    """,
                    c_prefix + (like, like, like),
                ).fetchall()
            return [self._row_to_client(r) for r in rows]

    def create_client(
        self,
        name: str,
        created_by: int,
        company_name: str | None = None,
        phone: str | None = None,
        telegram_username: str | None = None,
        whatsapp_phone: str | None = None,
        notes: str | None = None,
        company_id: int | None = None,
    ) -> Client:
        with self._connect() as conn:
            cid = self._resolve_company_id(conn, company_id, member_id=created_by)
            now = _now_iso(self._tz_name(conn, cid))
            cur = conn.execute(
                """
                INSERT INTO clients (company_id, name, normalized_name, company_name, phone, telegram_username, whatsapp_phone, notes, created_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cid,
                    name.strip(),
                    _norm_name(name),
                    company_name.strip() if company_name else None,
                    normalize_phone(phone),
                    _clean_username(telegram_username),
                    normalize_phone(whatsapp_phone),
                    notes.strip() if notes else None,
                    created_by,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM clients WHERE id = ?", (cur.lastrowid,)).fetchone()
            assert row is not None
            return self._row_to_client(row)

    def update_client(
        self,
        client_id: int,
        *,
        name: str | None = None,
        company_name: str | None = None,
        phone: str | None = None,
        telegram_username: str | None = None,
        whatsapp_phone: str | None = None,
        notes: str | None = None,
    ) -> Client:
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
            if existing is None:
                raise ValueError(f"Клиент #{client_id} не найден.")
            now = _now_iso(self._tz_name(conn))
            new_name = name.strip() if name and name.strip() else str(existing["name"])
            new_company = (
                company_name.strip()
                if company_name is not None and company_name.strip()
                else existing["company_name"]
            )
            new_phone = normalize_phone(phone) if phone is not None else None
            new_user = _clean_username(telegram_username) if telegram_username is not None else None
            new_wa = normalize_phone(whatsapp_phone) if whatsapp_phone is not None else None
            new_notes = (
                notes.strip()
                if notes is not None and notes.strip()
                else existing["notes"]
            )
            conn.execute(
                """
                UPDATE clients
                SET name = ?, normalized_name = ?, company_name = ?, phone = ?, telegram_username = ?, whatsapp_phone = ?, notes = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_name,
                    _norm_name(new_name),
                    new_company,
                    new_phone if new_phone is not None else existing["phone"],
                    new_user if new_user is not None else existing["telegram_username"],
                    new_wa if new_wa is not None else existing["whatsapp_phone"],
                    new_notes,
                    now,
                    client_id,
                ),
            )
            row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
            assert row is not None
            return self._row_to_client(row)

    # ---- Deals ----

    def recalculate_deal(self, conn: sqlite3.Connection, deal_id: int, now_iso: str) -> Deal:
        deal_row = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
        if deal_row is None:
            raise ValueError(f"Заказ #{deal_id} не найден.")
        tx_rows = conn.execute(
            """
            SELECT amount FROM transactions
            WHERE deal_id = ? AND kind = 'income' AND is_deleted = 0
            """,
            (deal_id,),
        ).fetchall()
        paid_total = sum((Decimal(str(r["amount"])) for r in tx_rows), Decimal("0.00"))
        total_amount = Decimal(str(deal_row["total_amount"]))
        current_status = str(deal_row["status"])
        closed_at = deal_row["closed_at"]

        if current_status != "cancelled":
            if paid_total >= total_amount:
                new_status = "paid"
                closed_at = closed_at or now_iso
            elif paid_total > Decimal("0.00"):
                new_status = "partial"
                closed_at = None
            else:
                new_status = "open"
                closed_at = None
        else:
            new_status = "cancelled"

        conn.execute(
            """
            UPDATE deals SET paid_amount = ?, status = ?, closed_at = ?
            WHERE id = ?
            """,
            (format_decimal(paid_total), new_status, closed_at, deal_id),
        )
        updated = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
        assert updated is not None
        return self._row_to_deal(updated)

    def create_deal_with_initial_payment(
        self,
        *,
        client_id: int,
        title: str,
        total_amount: Decimal,
        currency: str,
        reported_by: int,
        initial_payment: Decimal = Decimal("0.00"),
        source: str = "наличные",
        due_date: str | None = None,
        notes: str | None = None,
        tx_date: str | None = None,
        company_id: int | None = None,
    ) -> Deal:
        """Atomically create a deal and optional initial payment transaction in one SQLite transaction."""
        with self._connect() as conn:
            cid = self._resolve_company_id(conn, company_id, member_id=reported_by, client_id=client_id)
            tz_name = self._tz_name(conn, cid)
            now = _now_iso(tz_name)
            date_str = tx_date or now[:10]
            month_str = date_str[:7]
            cur = conn.execute(
                """
                INSERT INTO deals (company_id, client_id, title, total_amount, paid_amount, currency, due_date, status, reported_by, notes, created_at, closed_at)
                VALUES (?, ?, ?, ?, '0.00', ?, ?, 'open', ?, ?, ?, NULL)
                """,
                (
                    cid,
                    client_id,
                    title.strip(),
                    format_decimal(total_amount),
                    currency.upper(),
                    due_date,
                    reported_by,
                    notes.strip() if notes else None,
                    now,
                ),
            )
            deal_id = int(cur.lastrowid)
            if initial_payment > Decimal("0.00"):
                conn.execute(
                    """
                    INSERT INTO transactions (company_id, kind, amount, currency, source, category, client_id, deal_id, comment, tx_date, month, created_by, created_at, updated_at, is_deleted)
                    VALUES (?, 'income', ?, ?, ?, 'оплата заказа', ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        cid,
                        format_decimal(initial_payment),
                        currency.upper(),
                        source.strip() or "наличные",
                        client_id,
                        deal_id,
                        f"Первичная оплата по заказу #{deal_id}: {title.strip()}",
                        date_str,
                        month_str,
                        reported_by,
                        now,
                        now,
                    ),
                )
                return self.recalculate_deal(conn, deal_id, now)
            row = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
            assert row is not None
            return self._row_to_deal(row)

    def create_deal(
        self,
        client_id: int,
        title: str,
        total_amount: Decimal,
        currency: str,
        reported_by: int,
        due_date: str | None = None,
        notes: str | None = None,
        created_at: str | None = None,
        company_id: int | None = None,
    ) -> Deal:
        with self._connect() as conn:
            cid = self._resolve_company_id(conn, company_id, member_id=reported_by, client_id=client_id)
            now = created_at or _now_iso(self._tz_name(conn, cid))
            cur = conn.execute(
                """
                INSERT INTO deals (company_id, client_id, title, total_amount, paid_amount, currency, due_date, status, reported_by, notes, created_at, closed_at)
                VALUES (?, ?, ?, ?, '0.00', ?, ?, 'open', ?, ?, ?, NULL)
                """,
                (
                    cid,
                    client_id,
                    title.strip(),
                    format_decimal(total_amount),
                    currency.upper(),
                    due_date,
                    reported_by,
                    notes.strip() if notes else None,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM deals WHERE id = ?", (cur.lastrowid,)).fetchone()
            assert row is not None
            return self._row_to_deal(row)

    def get_deal(self, deal_id: int, *, company_id: int | None = None) -> Deal | None:
        with self._connect() as conn:
            if company_id is not None:
                row = conn.execute(
                    "SELECT * FROM deals WHERE id = ? AND company_id = ?", (deal_id, company_id)
                ).fetchone()
            else:
                row = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
            return self._row_to_deal(row) if row else None

    def cancel_deal(self, deal_id: int, now_iso: str | None = None) -> Deal:
        """Atomically cancel a deal and soft-delete any active transactions linked to it."""
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
            if existing is None:
                raise ValueError(f"Заказ #{deal_id} не найден.")
            now = now_iso or _now_iso(self._tz_name(conn))
            conn.execute(
                "UPDATE transactions SET is_deleted = 1, updated_at = ? WHERE deal_id = ? AND is_deleted = 0",
                (now, deal_id),
            )
            conn.execute(
                "UPDATE deals SET status = 'cancelled', paid_amount = '0.00', closed_at = ? WHERE id = ?",
                (now, deal_id),
            )
            row = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
            assert row is not None
            return self._row_to_deal(row)

    def list_deals(
        self,
        *,
        client_id: int | None = None,
        reported_by: int | None = None,
        only_open: bool = False,
        company_id: int | None = None,
    ) -> list[Deal]:
        clauses: list[str] = []
        params: list[object] = []
        if company_id is not None:
            clauses.append("company_id = ?")
            params.append(company_id)
        if client_id is not None:
            clauses.append("client_id = ?")
            params.append(client_id)
        if reported_by is not None:
            clauses.append("reported_by = ?")
            params.append(reported_by)
        if only_open:
            clauses.append("status IN ('open', 'partial')")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM deals {where} ORDER BY created_at DESC, id DESC",
                tuple(params),
            ).fetchall()
            return [self._row_to_deal(r) for r in rows]

    # ---- Transactions ----

    def create_transaction(
        self,
        kind: TxKind,
        amount: Decimal,
        currency: str,
        source: str,
        category: str,
        created_by: int,
        *,
        client_id: int | None = None,
        deal_id: int | None = None,
        comment: str | None = None,
        tx_date: str | None = None,
        company_id: int | None = None,
    ) -> Transaction:
        with self._connect() as conn:
            cid = self._resolve_company_id(conn, company_id, member_id=created_by, client_id=client_id)
            tz_name = self._tz_name(conn, cid)
            now = _now_iso(tz_name)
            date_str = tx_date or now[:10]
            month_str = date_str[:7]
            cur = conn.execute(
                """
                INSERT INTO transactions (company_id, kind, amount, currency, source, category, client_id, deal_id, comment, tx_date, month, created_by, created_at, updated_at, is_deleted)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    cid,
                    kind,
                    format_decimal(amount),
                    currency.upper(),
                    source.strip(),
                    category.strip(),
                    client_id,
                    deal_id,
                    comment.strip() if comment else None,
                    date_str,
                    month_str,
                    created_by,
                    now,
                    now,
                ),
            )
            tx_id = int(cur.lastrowid)
            if deal_id is not None:
                self.recalculate_deal(conn, deal_id, now)
            row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
            assert row is not None
            return self._row_to_tx(row)

    def get_transaction(self, tx_id: int, *, company_id: int | None = None) -> Transaction | None:
        with self._connect() as conn:
            if company_id is not None:
                row = conn.execute(
                    "SELECT * FROM transactions WHERE id = ? AND company_id = ?", (tx_id, company_id)
                ).fetchone()
            else:
                row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
            return self._row_to_tx(row) if row else None

    def update_transaction(
        self,
        tx_id: int,
        *,
        amount: Decimal | None = None,
        currency: str | None = None,
        source: str | None = None,
        category: str | None = None,
        comment: str | None = None,
        tx_date: str | None = None,
    ) -> Transaction:
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
            if existing is None:
                raise ValueError(f"Операция #{tx_id} не найдена.")
            now = _now_iso(self._tz_name(conn))
            new_date = tx_date or str(existing["tx_date"])
            conn.execute(
                """
                UPDATE transactions
                SET amount = ?, currency = ?, source = ?, category = ?, comment = ?, tx_date = ?, month = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    format_decimal(amount) if amount is not None else existing["amount"],
                    currency.upper() if currency is not None else existing["currency"],
                    source.strip() if source is not None else existing["source"],
                    category.strip() if category is not None else existing["category"],
                    comment.strip() if comment is not None else existing["comment"],
                    new_date,
                    new_date[:7],
                    now,
                    tx_id,
                ),
            )
            if existing["deal_id"] is not None:
                self.recalculate_deal(conn, int(existing["deal_id"]), now)
            row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
            assert row is not None
            return self._row_to_tx(row)

    def soft_delete_transaction(self, tx_id: int, now_iso: str | None = None) -> Transaction:
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
            if existing is None:
                raise ValueError(f"Операция #{tx_id} не найдена.")
            now = now_iso or _now_iso(self._tz_name(conn))
            conn.execute(
                "UPDATE transactions SET is_deleted = 1, updated_at = ? WHERE id = ?",
                (now, tx_id),
            )
            if existing["deal_id"] is not None:
                self.recalculate_deal(conn, int(existing["deal_id"]), now)
            row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
            assert row is not None
            return self._row_to_tx(row)

    def list_transactions(
        self,
        *,
        month: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        created_by: int | None = None,
        client_id: int | None = None,
        include_deleted: bool = False,
        company_id: int | None = None,
    ) -> list[Transaction]:
        clauses: list[str] = []
        params: list[object] = []
        if company_id is not None:
            clauses.append("company_id = ?")
            params.append(company_id)
        if not include_deleted:
            clauses.append("is_deleted = 0")
        if month:
            clauses.append("month = ?")
            params.append(month)
        if date_from:
            clauses.append("tx_date >= ?")
            params.append(date_from)
        if date_to:
            clauses.append("tx_date <= ?")
            params.append(date_to)
        if created_by is not None:
            clauses.append("created_by = ?")
            params.append(created_by)
        if client_id is not None:
            clauses.append("client_id = ?")
            params.append(client_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM transactions {where} ORDER BY tx_date DESC, id DESC",
                tuple(params),
            ).fetchall()
            return [self._row_to_tx(r) for r in rows]

    # ---- Audit Log ----

    def add_audit_entry(
        self,
        *,
        user_id: int,
        user_name: str,
        event_type: str,
        raw_message: str,
        action_summary: str,
        intent: str | None = None,
        before_json: str | None = None,
        after_json: str | None = None,
        created_at: str | None = None,
        company_id: int | None = None,
    ) -> AuditEntry:
        with self._connect() as conn:
            cid = self._resolve_company_id(conn, company_id, member_id=user_id)
            now = created_at or _now_iso(self._tz_name(conn, cid))
            month_str = now[:7]
            cur = conn.execute(
                """
                INSERT INTO audit_log (company_id, month, user_id, user_name, event_type, raw_message, intent, action_summary, before_json, after_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cid,
                    month_str,
                    user_id,
                    user_name,
                    event_type,
                    raw_message,
                    intent,
                    action_summary,
                    before_json,
                    after_json,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM audit_log WHERE id = ?", (cur.lastrowid,)).fetchone()
            assert row is not None
            return self._row_to_audit(row)

    def list_audit_entries(self, month: str, *, company_id: int | None = None) -> list[AuditEntry]:
        with self._connect() as conn:
            if company_id is not None:
                rows = conn.execute(
                    "SELECT * FROM audit_log WHERE month = ? AND company_id = ? ORDER BY id ASC",
                    (month, company_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM audit_log WHERE month = ? ORDER BY id ASC", (month,)
                ).fetchall()
            return [self._row_to_audit(r) for r in rows]

    # ---- Company Creation Requests & Permits ----

    def create_company_request(
        self,
        *,
        requester_id: int,
        requester_name: str,
        requester_username: str | None,
        company_name: str,
    ) -> CompanyRequest:
        with self._connect() as conn:
            now = _now_iso(self._tz_name(conn))
            cur = conn.execute(
                """
                INSERT INTO company_requests (requester_id, requester_name, requester_username, company_name, status, reviewed_by, company_id, created_at, reviewed_at)
                VALUES (?, ?, ?, ?, 'pending', NULL, NULL, ?, NULL)
                """,
                (
                    requester_id,
                    requester_name.strip(),
                    _clean_username(requester_username),
                    company_name.strip(),
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM company_requests WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            assert row is not None
            return self._row_to_company_request(row)

    def get_company_request(self, request_id: int) -> CompanyRequest | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM company_requests WHERE id = ?", (request_id,)
            ).fetchone()
            return self._row_to_company_request(row) if row else None

    def get_pending_company_request_for_user(self, requester_id: int) -> CompanyRequest | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM company_requests
                WHERE requester_id = ? AND status = 'pending'
                ORDER BY id DESC LIMIT 1
                """,
                (requester_id,),
            ).fetchone()
            return self._row_to_company_request(row) if row else None

    def list_company_requests(self, status: str | None = "pending") -> list[CompanyRequest]:
        with self._connect() as conn:
            if status is not None:
                rows = conn.execute(
                    "SELECT * FROM company_requests WHERE status = ? ORDER BY id ASC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM company_requests ORDER BY id DESC"
                ).fetchall()
            return [self._row_to_company_request(r) for r in rows]

    def resolve_company_request(
        self,
        request_id: int,
        *,
        status: str,
        reviewed_by: int,
        company_id: int | None = None,
    ) -> CompanyRequest:
        with self._connect() as conn:
            now = _now_iso(self._tz_name(conn))
            conn.execute(
                """
                UPDATE company_requests
                SET status = ?, reviewed_by = ?, company_id = ?, reviewed_at = ?
                WHERE id = ?
                """,
                (status, reviewed_by, company_id, now, request_id),
            )
            row = conn.execute(
                "SELECT * FROM company_requests WHERE id = ?", (request_id,)
            ).fetchone()
            assert row is not None
            return self._row_to_company_request(row)

    def grant_company_permit(self, telegram_id: int, granted_by: int) -> None:
        with self._connect() as conn:
            now = _now_iso(self._tz_name(conn))
            conn.execute(
                """
                INSERT OR REPLACE INTO company_permits (telegram_id, granted_by, created_at)
                VALUES (?, ?, ?)
                """,
                (telegram_id, granted_by, now),
            )

    def revoke_company_permit(self, telegram_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM company_permits WHERE telegram_id = ?", (telegram_id,)
            )
            return cur.rowcount > 0

    def has_company_permit(self, telegram_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM company_permits WHERE telegram_id = ?", (telegram_id,)
            ).fetchone()
            return row is not None

    # ---- Reminder Log ----

    def was_reminder_sent(self, deal_id: int, sent_date: str, recipient_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM reminder_log
                WHERE deal_id = ? AND sent_date = ? AND recipient_id = ?
                """,
                (deal_id, sent_date, recipient_id),
            ).fetchone()
            return row is not None

    def record_reminder_sent(self, deal_id: int, sent_date: str, recipient_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO reminder_log (deal_id, sent_date, recipient_id)
                VALUES (?, ?, ?)
                """,
                (deal_id, sent_date, recipient_id),
            )
