from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from buh_crm.bot.app import BuhCRMApp
from buh_crm.config import load_settings
from buh_crm.core.disambiguation import DisambiguationStore
from buh_crm.core.service import CRMService
from buh_crm.db.repository import Repository
from buh_crm.messaging.sms_provider import DisabledSmsProvider
from buh_crm.reports.audit_writer import AuditFileWriter
from buh_crm.reports.finance_report import build_finance_report
from buh_crm.scheduler.reminders import DebtReminderScheduler


class _RecordingBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str, object]] = []

    async def send_message(self, chat_id: int, text: str, parse_mode=None, reply_markup=None):
        self.sent.append((chat_id, text, reply_markup))


def _setup_multi(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ALLOWED_COMPANY_CREATOR_IDS", "100001")
    settings = load_settings(base_dir=tmp_path)
    repo = Repository(settings.db_path)
    audit = AuditFileWriter(settings.audit_dir)
    service = CRMService(
        repo,
        audit,
        DisambiguationStore(),
        allowed_company_creator_ids=settings.allowed_company_creator_ids,
    )
    bot = _RecordingBot()
    app = BuhCRMApp(
        bot=bot,  # type: ignore[arg-type]
        settings=settings,
        repo=repo,
        service=service,
        ai_provider=None,  # type: ignore[arg-type]
        sms_provider=DisabledSmsProvider(),
    )
    return settings, repo, service, bot, app


def test_legacy_single_company_db_migrates_cleanly_to_multi_company(tmp_path):
    db_path = tmp_path / "legacy_single.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE company (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            name TEXT NOT NULL,
            owner_id INTEGER NOT NULL,
            default_currency TEXT NOT NULL DEFAULT 'UZS',
            timezone TEXT NOT NULL DEFAULT 'Asia/Tashkent',
            reminder_time TEXT NOT NULL DEFAULT '10:00',
            created_at TEXT NOT NULL
        );
        CREATE TABLE members (
            telegram_id INTEGER PRIMARY KEY,
            full_name TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            username TEXT,
            phone TEXT,
            position TEXT,
            role TEXT NOT NULL CHECK (role IN ('owner', 'member')),
            is_active INTEGER NOT NULL DEFAULT 1,
            added_by INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            language TEXT NOT NULL DEFAULT 'ru'
        );
        CREATE TABLE invites (
            code TEXT PRIMARY KEY,
            full_name TEXT,
            phone TEXT,
            position TEXT,
            created_by INTEGER NOT NULL,
            used_by INTEGER,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE clients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            company_name TEXT,
            phone TEXT,
            telegram_username TEXT,
            whatsapp_phone TEXT,
            notes TEXT,
            created_by INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE deals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER NOT NULL REFERENCES clients(id),
            title TEXT NOT NULL,
            total_amount TEXT NOT NULL,
            paid_amount TEXT NOT NULL DEFAULT '0.00',
            currency TEXT NOT NULL,
            due_date TEXT,
            status TEXT NOT NULL CHECK (status IN ('open', 'partial', 'paid', 'cancelled')),
            reported_by INTEGER NOT NULL REFERENCES members(telegram_id),
            notes TEXT,
            created_at TEXT NOT NULL,
            closed_at TEXT
        );
        CREATE TABLE transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK (kind IN ('income', 'expense')),
            amount TEXT NOT NULL,
            currency TEXT NOT NULL,
            source TEXT NOT NULL,
            category TEXT NOT NULL,
            client_id INTEGER REFERENCES clients(id),
            deal_id INTEGER REFERENCES deals(id),
            comment TEXT,
            tx_date TEXT NOT NULL,
            month TEXT NOT NULL,
            created_by INTEGER NOT NULL REFERENCES members(telegram_id),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            is_deleted INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            month TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            user_name TEXT NOT NULL,
            event_type TEXT NOT NULL,
            raw_message TEXT NOT NULL,
            intent TEXT,
            action_summary TEXT NOT NULL,
            before_json TEXT,
            after_json TEXT,
            created_at TEXT NOT NULL
        );
        INSERT INTO company VALUES (1, 'Старая Компания', 100001, 'UZS', 'Asia/Tashkent', '10:00', '2026-12-01');
        INSERT INTO members VALUES (100001, 'Босс', 'босс', 'boss', NULL, 'Владелец', 'owner', 1, 100001, '2026-12-01', 'ru');
        INSERT INTO clients VALUES (1, 'Старый Клиент', 'старый клиент', NULL, '+998901111111', NULL, NULL, NULL, 100001, '2026-12-01', '2026-12-01');
        """
    )
    conn.commit()
    conn.close()

    repo = Repository(db_path)
    c1 = repo.get_company(1)
    assert c1 is not None and c1.name == "Старая Компания"
    assert repo.get_client(1, company_id=1) is not None

    # Now creating a second company works without CHECK(id=1) error!
    c2 = repo.create_company(name="Вторая Компания", owner_id=2001, owner_name="Али")
    assert c2.id == 2
    assert len(repo.list_companies()) == 2
    assert repo.list_clients(company_id=1)[0].name == "Старый Клиент"
    assert repo.list_clients(company_id=2) == []


async def test_super_admin_company_request_approve_reject_and_permits(tmp_path, monkeypatch):
    _, repo, service, bot, app = _setup_multi(tmp_path, monkeypatch)

    # Admin opens own Company #1
    r_admin = app.handle_start(user_id=100001, full_name="Админ", username="admin", text="/start Главная")
    assert r_admin.ok is True
    assert repo.get_company(1).owner_id == 100001

    # Outsider 2001 gets CTA button to request company opening
    r_new = app.handle_start(user_id=2001, full_name="Тимур", username="timur", text="/start")
    assert r_new.ok is False and r_new.reply_markup is not None
    cbs = [b.callback_data for row in r_new.reply_markup.inline_keyboard for b in row]
    assert "compreq:start" in cbs

    # Outsider submits company opening request -> super-admin notified with Approve/Reject buttons
    sub = await app.handle_company_request_submit(
        user_id=2001,
        full_name="Тимур",
        username="timur",
        company_name="ООО Гранит Плюс",
    )
    assert sub.ok is True
    assert any(chat_id == 100001 and "ООО Гранит Плюс" in txt for chat_id, txt, _ in bot.sent)
    pending = repo.list_company_requests(status="pending")
    assert len(pending) == 1
    req_id = pending[0].id

    # Non-admin CANNOT approve!
    non_admin_try = await app.handle_company_request_decision(admin_id=2001, request_id=req_id, approve=True)
    assert non_admin_try.ok is False
    assert len(repo.list_companies()) == 1

    # Super-admin approves -> Company #2 opens & requester 2001 is notified!
    approved = await app.handle_company_request_decision(admin_id=100001, request_id=req_id, approve=True)
    assert approved.ok is True
    assert len(repo.list_companies()) == 2
    m2 = repo.get_member(2001)
    assert m2 is not None and m2.role == "owner" and m2.company_id == 2
    assert any(chat_id == 2001 and "одобрил" in txt.lower() for chat_id, txt, _ in bot.sent)

    # Another user 3001 requests and gets rejected
    await app.handle_company_request_submit(
        user_id=3001, full_name="Спам", username=None, company_name="Фейк"
    )
    req2 = repo.list_company_requests(status="pending")[0]
    rej = await app.handle_company_request_decision(admin_id=100001, request_id=req2.id, approve=False)
    assert rej.ok is True
    assert repo.get_member(3001) is None
    assert any(chat_id == 3001 and "отклонена" in txt.lower() for chat_id, txt, _ in bot.sent)

    # Proactive one-time permit via /allow_company & /revoke_company
    perm_res = service.grant_company_permit(admin_id=100001, target_user_id=4001)
    assert perm_res.ok is True
    assert repo.has_company_permit(4001) is True
    r_open = app.handle_start(user_id=4001, full_name="Бехзод", username="behzod", text="/start Бехзод Трейд")
    assert r_open.ok is True
    assert repo.get_member(4001).company_id == 3
    assert repo.has_company_permit(4001) is False  # one-time permit consumed!

    service.grant_company_permit(admin_id=100001, target_user_id=5001)
    assert service.revoke_company_permit(admin_id=100001, target_user_id=5001).ok is True
    assert repo.has_company_permit(5001) is False


async def test_strict_tenant_isolation_across_two_companies(tmp_path, monkeypatch):
    settings, repo, service, _, app = _setup_multi(tmp_path, monkeypatch)

    # Company 1: Owner 100001
    app.handle_start(user_id=100001, full_name="Админ", username="admin", text="/start Компания Один")
    # Company 2: Owner 2001 (approved by admin)
    await app.handle_company_request_submit(user_id=2001, full_name="Тимур", username="timur", company_name="Компания Два")
    req_id = repo.list_company_requests(status="pending")[0].id
    await app.handle_company_request_decision(admin_id=100001, request_id=req_id, approve=True)

    # Company 2 invites employee 2002 -> joins strictly Company 2
    inv_res = service.create_invite(owner_id=2001, full_name="Сотрудник 2")
    assert inv_res.ok is True
    code = [tok.strip("`") for tok in inv_res.text.split() if "JOIN-" in tok][0]
    join_res = service.join_by_invite(2002, "Сотрудник 2", "emp2", "+998901110022", code)
    assert join_res.ok is True
    assert repo.get_member(2002).company_id == 2

    # Company 1 creates secret client, deal, and expense
    d1 = service.create_deal(
        user_id=100001,
        client_name="Секретный Клиент 1",
        client_phone="+998901000001",
        title="Секретный Заказ 1",
        total_amount="5000",
        initial_payment="1000",
        currency="USD",
        source="карта",
    )
    assert d1.ok is True and d1.deal is not None and d1.client_card is not None
    c1_client_id = d1.client_card.id
    c1_deal_id = d1.deal.id
    c1_tx_id = repo.list_transactions(company_id=1)[0].id

    # Company 2 creates its own client and deal
    d2 = service.create_deal(
        user_id=2002,
        client_name="Клиент Компании 2",
        client_phone="+998902000002",
        title="Заказ Компании 2",
        total_amount="900",
        initial_payment="200",
        currency="USD",
        source="наличные",
    )
    assert d2.ok is True and d2.deal is not None

    # 1. Clients list & AI context are strictly isolated
    list_c1 = app.build_clients_list_result(100001)
    list_c2 = app.build_clients_list_result(2001)
    assert "Секретный Клиент 1" in str(list_c1.reply_markup)
    assert "Клиент Компании 2" not in str(list_c1.reply_markup)
    assert "Клиент Компании 2" in str(list_c2.reply_markup)
    assert "Секретный Клиент 1" not in str(list_c2.reply_markup)

    c_ctx_2, d_ctx_2, m_ctx_2, tx_ctx_2 = app._build_safe_ai_context(company_id=2)
    assert all(c["name"] != "Секретный Клиент 1" for c in c_ctx_2)
    assert all(d["title"] != "Секретный Заказ 1" for d in d_ctx_2)
    assert all(m["id"] != 100001 for m in m_ctx_2)
    assert len(tx_ctx_2) == 1

    # 2. Cross-tenant direct ID access blocked!
    assert app.show_client_card_from_list(2001, c1_client_id).ok is False
    assert service.cancel_deal(user_id=2001, deal_id=c1_deal_id).ok is False
    assert service.cancel_transaction(user_id=2001, tx_id=c1_tx_id).ok is False
    assert app.build_delete_order_confirm(2001, c1_deal_id).ok is False
    assert repo.get_deal(c1_deal_id).status == "partial"

    # 3. Finance reports & audit files are completely separate per company!
    month = service.current_month(company_id=1)
    rep1 = build_finance_report(repo, scope="general", period_label=month, month=month, company_id=1)
    rep2 = build_finance_report(repo, scope="general", period_label=month, month=month, company_id=2)
    assert rep1.company_name == "Компания Один"
    assert rep1.income_by_currency == {"USD": Decimal("1000.00")}
    assert rep2.company_name == "Компания Два"
    assert rep2.income_by_currency == {"USD": Decimal("200.00")}

    aud1 = service.get_audit_files(user_id=100001, month=month)
    aud2 = service.get_audit_files(user_id=2001, month=month)
    assert aud1.ok is True and aud2.ok is True
    assert aud1.export_paths[0] != aud2.export_paths[0]
    assert "company_2" in str(aud2.export_paths[0])
    assert "Секретный Заказ 1" not in aud2.export_paths[0].read_text(encoding="utf-8")

    # 4. DebtReminderScheduler notifies each company's responsible member independently
    sent_reminders: list[tuple[int, str, object]] = []

    async def fake_send(chat_id: int, text: str, kb) -> None:
        sent_reminders.append((chat_id, text, kb))

    sched = DebtReminderScheduler(repo, fake_send, sms_enabled=False)
    tz = ZoneInfo("Asia/Tashkent")
    next_day = datetime(2026, 12, 5, 10, 5, tzinfo=tz).astimezone(timezone.utc)
    count = await sched.run_once(now_utc=next_day)
    assert count == 2
    recipients = {cid for cid, _, _ in sent_reminders}
    assert recipients == {100001, 2002}
