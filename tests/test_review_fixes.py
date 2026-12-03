from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest

from buh_crm.ai.agy_provider import AgyCliProvider
from buh_crm.ai.provider import AIProviderError
from buh_crm.ai.schema import AIDispatchResponse
from buh_crm.bot.app import BuhCRMApp, _parse_invite_args, _parse_join_args, _safe_attachment_path
from buh_crm.config import load_settings
from buh_crm.core.disambiguation import DisambiguationStore, check_duplicate_contact_requirement
from buh_crm.core.models import Client
from buh_crm.core.service import CRMService
from buh_crm.db.repository import Repository
from buh_crm.messaging.sms_provider import DisabledSmsProvider
from buh_crm.reports.audit_writer import AuditFileWriter


class _FakeAI:
    def __init__(self, responses: list[AIDispatchResponse]):
        self._responses = list(responses)

    async def dispatch(self, **kwargs) -> AIDispatchResponse:
        return self._responses.pop(0)


def _setup_app(tmp_path: Path, responses: list[AIDispatchResponse]):
    settings = load_settings(base_dir=tmp_path)
    repo = Repository(settings.db_path)
    audit = AuditFileWriter(settings.audit_dir)
    disamb = DisambiguationStore()
    service = CRMService(repo, audit, disamb)
    service.register_owner(1, "Директор", "boss", "+998901111111", "ООО Тест")
    repo.upsert_member(2, "Сардор", "sardor", "+998902222222", "Бухгалтер", "member", added_by=1)
    app = BuhCRMApp(
        bot=None,  # type: ignore[arg-type]
        settings=settings,
        repo=repo,
        service=service,
        ai_provider=_FakeAI(responses),
        sms_provider=DisabledSmsProvider(),
    )
    return settings, repo, service, app


# Critical #1: Path traversal via attachment file_name
def test_safe_attachment_path_blocks_traversal(tmp_path):
    req_dir = tmp_path / "sandbox_inbox" / "req_1"
    req_dir.mkdir(parents=True)
    p1 = _safe_attachment_path(req_dir, "../../.env", "fallback.bin")
    p2 = _safe_attachment_path(req_dir, "/etc/passwd", "fallback.bin")
    p3 = _safe_attachment_path(req_dir, "..", "fallback.bin")
    for p in (p1, p2, p3):
        assert p.resolve().parent == req_dir.resolve()
        assert ".." not in p.name


# Critical #2 + Important #10: edit_or_cancel_transaction edits instead of deleting; handles "#5" / bad ids
async def test_edit_transaction_does_not_delete_and_handles_hash_id(tmp_path):
    _, repo, service, app = _setup_app(
        tmp_path,
        [
            AIDispatchResponse(
                decision="allow",
                intent="edit_or_cancel_transaction",
                payload={"action": "edit", "tx_id": "#1", "amount": "450", "comment": "исправлено"},
            ),
            AIDispatchResponse(
                decision="allow",
                intent="edit_or_cancel_transaction",
                payload={"action": "edit", "tx_id": "abc", "amount": "100"},
            ),
        ],
    )
    service.record_transaction(1, kind="income", amount="300", currency="USD", source="карта", category="оплата")
    res = await app.handle_user_input(1, "Директор", "boss", "измени сумму операции #1 на 450$")
    assert res.ok is True
    tx = repo.get_transaction(1)
    assert tx is not None
    assert tx.is_deleted is False
    assert tx.amount == Decimal("450.00")
    assert tx.comment == "исправлено"

    bad = await app.handle_user_input(1, "Директор", "boss", "измени операцию abc")
    assert bad.ok is False


# Important #1: manage_member remove without numeric ID must NOT create an invite
async def test_manage_member_remove_by_name_never_falls_through_to_invite(tmp_path):
    _, repo, _, app = _setup_app(
        tmp_path,
        [
            AIDispatchResponse(
                decision="allow",
                intent="manage_member",
                payload={"action": "remove", "full_name": "Сардор"},
            )
        ],
    )
    res = await app.handle_user_input(1, "Директор", "boss", "удали сотрудника Сардор")
    assert res.ok is True
    assert "JOIN-" not in res.text
    removed = repo.get_member(2)
    assert removed is not None and removed.is_active is False


# Important #2: explicit parse_mode prevents unescaped "<b>" in user input from enabling HTML mode
async def test_plain_text_with_html_tag_keeps_parse_mode_none(tmp_path):
    _, _, service, _ = _setup_app(tmp_path, [])
    res = service.record_transaction(
        1,
        kind="income",
        amount="100",
        currency="USD",
        source="карта",
        category="<b>прочее",
        client_name="A & <b>B",
    )
    assert res.ok is True
    assert res.parse_mode is None


# Important #3: explicit distinct phone creates new client instead of binding to wrong same-name client;
# export client_statement disambiguates same-name clients
async def test_client_lookup_respects_distinct_phone_and_export_disambiguates(tmp_path):
    _, repo, service, app = _setup_app(
        tmp_path,
        [
            AIDispatchResponse(
                decision="allow",
                intent="export_document",
                payload={"scope": "client_statement", "format": "pdf", "client_name": "Алишер"},
            )
        ],
    )
    service.upsert_client(1, name="Алишер", phone="+998901111111")
    res_new = service.create_deal(
        1,
        title="Лендинг",
        total_amount="500",
        currency="USD",
        client_name="Алишер",
        client_phone="+998992222222",
    )
    assert res_new.ok is True
    assert res_new.client_card is not None
    assert res_new.client_card.phone == "+998992222222"
    assert len(repo.list_clients()) == 2

    exp_res = await app.handle_user_input(1, "Директор", "boss", "сверка PDF по Алишеру")
    assert exp_res.disambiguation is not None
    assert exp_res.export_paths == []


# Important #4: duplicate contact check rejects colliding username even if phone differs (and vice versa)
def test_duplicate_contact_rejects_any_colliding_contact():
    existing = [Client(1, "Алишер", "алишер", None, "+998901112233", "alisher1", None, None, 1, "", "")]
    assert check_duplicate_contact_requirement(existing, phone="+998999999999", username="alisher1") is not None
    assert check_duplicate_contact_requirement(existing, phone="+998901112233", username="alisher2") is not None
    assert check_duplicate_contact_requirement(existing, phone="+998999999999", username="alisher2") is None


# Important #5: /join and /invite preserve spaced phones
def test_spaced_phone_parsing_in_join_and_invite():
    code, phone = _parse_join_args("/join JOIN-ABC123 +998 90 123 45 67")
    assert code == "JOIN-ABC123"
    assert phone == "+998 90 123 45 67"

    name, inv_phone = _parse_invite_args("/invite Алишер Каримов +998 90 123 45 67")
    assert name == "Алишер Каримов"
    assert inv_phone == "+998 90 123 45 67"


# Important #6: date_to-only report omits month lock and sets accurate period_label
async def test_date_to_only_report_does_not_lock_current_month(tmp_path):
    _, repo, _, app = _setup_app(
        tmp_path,
        [
            AIDispatchResponse(
                decision="allow",
                intent="general_report",
                payload={"date_to": "2026-11-30"},
            )
        ],
    )
    repo.create_transaction(
        kind="income",
        amount=Decimal("250.00"),
        currency="USD",
        source="карта",
        category="оплата",
        created_by=1,
        tx_date="2026-11-15",
    )
    res = await app.handle_user_input(1, "Директор", "boss", "отчет до 2026-11-30")
    assert res.ok is True
    assert "250.00 USD" in res.text
    assert "2026-11-30" in res.text


# Important #7: agy timeout waits/kills process cleanly
async def test_agy_timeout_kills_and_awaits_process(tmp_path, monkeypatch):
    class _StubbornProc:
        def __init__(self):
            self.terminated = False
            self.killed = False
            self.waited = False
            self.returncode = None

        async def communicate(self):
            await asyncio.sleep(5.0)
            return b"", b""

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            self.waited = True
            if not self.killed:
                await asyncio.sleep(5.0)
            return self.returncode

    proc = _StubbornProc()

    async def fake_exec(*cmd, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    provider = AgyCliProvider("agy", tmp_path / "sb", timeout_seconds=1)
    provider._hard_timeout_override = 0.02
    provider._terminate_grace_override = 0.02
    with pytest.raises(AIProviderError):
        await provider.dispatch(
            user_text="долги",
            today_iso="2026-12-02",
            default_currency="UZS",
            clients_ctx=[],
            deals_ctx=[],
            members_ctx=[],
        )
    assert proc.terminated is True
    assert proc.killed is True
    assert proc.waited is True


# Important #8: update_client ignores empty strings instead of wiping existing contacts
def test_update_client_empty_string_does_not_wipe_contact(tmp_path):
    repo = Repository(tmp_path / "test.db")
    repo.create_company(name="Test", owner_id=1, owner_name="Owner")
    c = repo.create_client(name="Алишер", created_by=1, phone="+998901234567", telegram_username="alisher")
    updated = repo.update_client(c.id, phone="", telegram_username="  ", notes="новая заметка")
    assert updated.phone == "+998901234567"
    assert updated.telegram_username == "alisher"
    assert updated.notes == "новая заметка"


# Important #9: record_transaction with deal_id enforces overpayment & currency guard
def test_record_transaction_with_deal_id_enforces_overpayment_guard(tmp_path):
    _, repo, service, _ = _setup_app(tmp_path, [])
    service.create_deal(1, title="Проект", total_amount="500", currency="USD", client_name="Бекзод")
    deal = repo.list_deals()[0]
    bad = service.record_transaction(
        1,
        kind="income",
        amount="600",
        currency="USD",
        source="карта",
        category="оплата",
        deal_id=deal.id,
    )
    assert bad.ok is False
    assert repo.get_deal(deal.id).paid_amount == Decimal("0.00")
