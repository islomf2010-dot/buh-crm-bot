from __future__ import annotations

import asyncio
import json
import sqlite3
from decimal import Decimal
from pathlib import Path

from buh_crm.ai.agy_provider import AgyCliProvider
from buh_crm.ai.schema import AIDispatchResponse
from buh_crm.bot.app import BuhCRMApp
from buh_crm.config import load_settings
from buh_crm.core.disambiguation import DisambiguationStore
from buh_crm.core.i18n import t
from buh_crm.core.service import CRMService, OFFTOPIC_REFUSAL_TEXT
from buh_crm.db.repository import Repository
from buh_crm.messaging.contacts import build_contact_keyboard, build_debt_sms_template
from buh_crm.messaging.sms_provider import DisabledSmsProvider
from buh_crm.reports.audit_writer import AuditFileWriter


class _FakeAI:
    def __init__(self, responses: list[AIDispatchResponse]):
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def dispatch(self, **kwargs) -> AIDispatchResponse:
        self.calls.append(kwargs)
        return self._responses.pop(0)


def _setup(tmp_path: Path, responses: list[AIDispatchResponse]):
    settings = load_settings(base_dir=tmp_path)
    repo = Repository(settings.db_path)
    audit = AuditFileWriter(settings.audit_dir)
    disamb = DisambiguationStore()
    service = CRMService(repo, audit, disamb)
    service.register_owner(1, "Директор", "boss", "+998901111111", "ООО Тест")
    ai = _FakeAI(responses)
    app = BuhCRMApp(
        bot=None,  # type: ignore[arg-type]
        settings=settings,
        repo=repo,
        service=service,
        ai_provider=ai,
        sms_provider=DisabledSmsProvider(),
    )
    return settings, repo, service, ai, app


def test_i18n_uzbek_and_russian_copy_and_templates():
    assert t("offtopic_refusal", "ru") == OFFTOPIC_REFUSAL_TEXT
    uz_refusal = t("offtopic_refusal", "uz")
    assert "buxgalteriya" in uz_refusal.lower() or "moliya" in uz_refusal.lower()

    uz_tpl = build_debt_sms_template("Alisher", "Sayt", "700.00 USD", lang="uz")
    assert "Assalomu alaykum" in uz_tpl
    assert "700.00 USD" in uz_tpl

    kb = build_contact_keyboard(
        target_kind="client",
        target_id=1,
        phone="+998901234567",
        username="alisher",
        lang="uz",
    )
    texts = [b.text for row in kb.inline_keyboard for b in row]
    assert any("Kontakt" in txt for txt in texts)


def test_db_migration_adds_language_column_to_existing_db(tmp_path):
    db_path = tmp_path / "legacy.db"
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
            created_at TEXT NOT NULL
        );
        INSERT INTO company VALUES (1, 'Legacy', 1, 'UZS', 'Asia/Tashkent', '10:00', '2026-12-01');
        INSERT INTO members VALUES (1, 'Boss', 'boss', 'boss', NULL, 'Owner', 'owner', 1, 1, '2026-12-01');
        """
    )
    conn.commit()
    conn.close()

    repo = Repository(db_path)
    owner = repo.get_member(1)
    assert owner is not None
    assert owner.language == "ru"
    updated = repo.set_member_language(1, "uz")
    assert updated is not None
    assert updated.language == "uz"
    assert repo.get_member(1).language == "uz"


async def test_incomplete_deal_prompts_for_missing_title_contact_and_due_date_then_completes(tmp_path):
    _, repo, _, ai, app = _setup(
        tmp_path,
        [
            AIDispatchResponse(
                decision="allow",
                intent="create_deal",
                payload={"client_name": "Алишер", "total_amount": "1000", "currency": "USD"},
            ),
            AIDispatchResponse(
                decision="allow",
                intent="create_deal",
                payload={
                    "client_name": "Алишер",
                    "client_phone": "+998901234567",
                    "title": "Разработка сайта",
                    "total_amount": "1000",
                    "currency": "USD",
                    "due_date": "2026-12-20",
                },
            ),
        ],
    )

    r1 = await app.handle_user_input(1, "Директор", "boss", "Алишер дал заказ на 1000$")
    assert r1.ok is True
    assert len(repo.list_deals()) == 0
    assert "контакт" in r1.text.lower()
    assert "срок" in r1.text.lower()

    r2 = await app.handle_user_input(1, "Директор", "boss", "за разработку сайта, +998901234567, до 2026-12-20")
    assert r2.ok is True
    deals = repo.list_deals()
    assert len(deals) == 1
    assert deals[0].title == "Разработка сайта"
    assert deals[0].due_date == "2026-12-20"
    client = repo.get_client(deals[0].client_id)
    assert client is not None and client.phone == "+998901234567"
    # Second AI call received the pending draft context
    assert "pending_draft" in ai.calls[1] and ai.calls[1]["pending_draft"] is not None


async def test_incomplete_deal_skip_optional_fields_in_uzbek(tmp_path):
    _, repo, _, ai, app = _setup(
        tmp_path,
        [
            AIDispatchResponse(
                decision="allow",
                intent="create_deal",
                payload={
                    "client_name": "Bekzod",
                    "title": "Sayt",
                    "total_amount": "500",
                    "currency": "USD",
                },
            )
        ],
    )
    repo.set_member_language(1, "uz")

    r1 = await app.handle_user_input(1, "Директор", "boss", "Bekzod sayt uchun 500$ buyurtma berdi")
    assert r1.ok is True
    assert len(repo.list_deals()) == 0
    assert "kontakt" in r1.text.lower() or "muddat" in r1.text.lower()

    # Skip optional fields without another AI call!
    r2 = await app.handle_user_input(1, "Директор", "boss", "o'tkazib yuborish")
    assert r2.ok is True
    assert len(ai.calls) == 1
    deals = repo.list_deals()
    assert len(deals) == 1
    assert deals[0].title == "Sayt"
    assert deals[0].total_amount == Decimal("500.00")


async def test_incomplete_transaction_asks_reason_and_source_then_completes(tmp_path):
    _, repo, _, _, app = _setup(
        tmp_path,
        [
            AIDispatchResponse(
                decision="allow",
                intent="record_transaction",
                payload={"kind": "expense", "amount": "200000", "currency": "UZS"},
            ),
            AIDispatchResponse(
                decision="allow",
                intent="record_transaction",
                payload={
                    "kind": "expense",
                    "amount": "200000",
                    "currency": "UZS",
                    "category": "бензин",
                    "source": "наличные",
                },
            ),
        ],
    )

    r1 = await app.handle_user_input(1, "Директор", "boss", "Взял 200 000")
    assert r1.ok is True
    assert len(repo.list_transactions()) == 0
    assert "за что" in r1.text.lower() or "назначение" in r1.text.lower()

    r2 = await app.handle_user_input(1, "Директор", "boss", "на бензин, наличные")
    assert r2.ok is True
    txs = repo.list_transactions()
    assert len(txs) == 1
    assert txs[0].category == "бензин"
    assert txs[0].source == "наличные"


async def test_uzbek_offtopic_refusal_and_language_switch_intent(tmp_path):
    settings, repo, _, _, app = _setup(
        tmp_path,
        [
            AIDispatchResponse(decision="allow", intent="set_language", payload={"language": "uz"}),
            AIDispatchResponse(decision="reject", intent=None, payload={}),
        ],
    )

    r1 = await app.handle_user_input(1, "Директор", "boss", "o'zbek tiliga o'tkaz")
    assert r1.ok is True
    assert repo.get_member(1).language == "uz"

    r2 = await app.handle_user_input(1, "Директор", "boss", "tuxumni qanday pishirish kerak?")
    assert r2.ok is False
    assert r2.text == t("offtopic_refusal", "uz")
    md_files = list(settings.audit_dir.glob("*_audit.md"))
    assert "tuxumni qanday pishirish kerak" in md_files[0].read_text(encoding="utf-8")


async def test_agy_provider_passes_effort_low(tmp_path, monkeypatch):
    captured = {}

    class _Proc:
        returncode = 0

        async def communicate(self):
            inner = json.dumps({"decision": "allow", "intent": "list_debts", "payload": {}})
            return json.dumps({"response": inner}).encode("utf-8"), b""

    async def fake_exec(*cmd, **kwargs):
        captured["cmd"] = list(cmd)
        return _Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    provider = AgyCliProvider("agy", tmp_path / "sb", timeout_seconds=30)
    await provider.dispatch(
        user_text="kim qarz?",
        today_iso="2026-12-02",
        default_currency="UZS",
        clients_ctx=[],
        deals_ctx=[],
        members_ctx=[],
    )
    assert "--effort" in captured["cmd"]
    idx = captured["cmd"].index("--effort")
    assert captured["cmd"][idx + 1] == "low"


async def test_full_uzbek_localization_across_cards_reports_and_service_replies(tmp_path):
    _, repo, service, _, app = _setup(
        tmp_path,
        [
            AIDispatchResponse(
                decision="allow",
                intent="general_report",
                payload={},
            ),
            AIDispatchResponse(
                decision="allow",
                intent="personal_report",
                payload={},
            ),
            AIDispatchResponse(
                decision="allow",
                intent="show_client_card",
                payload={"client_name": "Alisher"},
            ),
            AIDispatchResponse(
                decision="allow",
                intent="show_member_card",
                payload={},
            ),
            AIDispatchResponse(
                decision="allow",
                intent="list_debts",
                payload={"scope": "all"},
            ),
        ],
    )
    repo.set_member_language(1, "uz")

    # Transaction confirmation in Uzbek
    tx_res = service.record_transaction(
        1, kind="income", amount="500", currency="USD", source="karta", category="sayt", client_name="Alisher", client_phone="+998901234567"
    )
    assert "Yozib qo'yildi" in tx_res.text or "Kirim" in tx_res.text
    assert "Записано" not in tx_res.text

    # Deal + partial payment + debt payment in Uzbek
    deal_res = service.create_deal(
        1, title="Sayt", total_amount="1000", initial_payment="300", currency="USD", client_name="Alisher", client_phone="+998901234567", source="karta"
    )
    assert "Buyurtma" in deal_res.text
    assert "Оформлен" not in deal_res.text

    pay_res = service.record_deal_payment(1, deal_id=deal_res.deal.id, amount="200", currency="USD", source="naqd")
    assert "to'lov" in pay_res.text.lower() or "qoldiq" in pay_res.text.lower()
    assert "Доплата" not in pay_res.text

    # Invite & Audit in Uzbek
    inv_res = service.create_invite(1, full_name="Sardor")
    assert "taklif" in inv_res.text.lower() or "kod" in inv_res.text.lower()
    assert "Одноразовый" not in inv_res.text

    aud_res = service.get_audit_files(1, month=service.current_month())
    assert "audit" in aud_res.text.lower()
    assert "Закрытый журнал" not in aud_res.text

    # General report, personal report, client card, member card, debts in Uzbek
    r_gen = await app.handle_user_input(1, "Директор", "boss", "umumiy hisobot")
    assert "Umumiy moliyaviy hisobot" in r_gen.text
    assert "Сводка по валютам" not in r_gen.text

    r_per = await app.handle_user_input(1, "Директор", "boss", "shaxsiy hisobot")
    assert "Shaxsiy hisobot" in r_per.text
    assert "Персональный отчёт" not in r_per.text

    r_cli = await app.handle_user_input(1, "Директор", "boss", "Alisher kartochkasi")
    assert "Mijoz kartochkasi" in r_cli.text
    assert "Инфокарточка клиента" not in r_cli.text

    r_mem = await app.handle_user_input(1, "Директор", "boss", "mening kartochkam")
    assert "Xodim kartochkasi" in r_mem.text
    assert "Инфокарточка участника" not in r_mem.text

    r_debts = await app.handle_user_input(1, "Директор", "boss", "ochiq qarzlar")
    assert "Ochiq qarzlar" in r_debts.text
    assert "Открытые долги" not in r_debts.text

