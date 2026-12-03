from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from buh_crm.ai.prompts import build_dispatch_prompt
from buh_crm.ai.schema import AIDispatchResponse
from buh_crm.bot.app import BuhCRMApp
from buh_crm.config import load_settings
from buh_crm.core.disambiguation import DisambiguationStore
from buh_crm.core.i18n import is_cancel_reply
from buh_crm.core.memory import ChatMemoryStore
from buh_crm.core.service import CRMService
from buh_crm.db.repository import Repository
from buh_crm.messaging.sms_provider import DisabledSmsProvider
from buh_crm.reports.audit_writer import AuditFileWriter


class _RecordingAI:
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
    repo.upsert_member(2, "Сардор", "sardor", "+998902222222", "Бухгалтер", "member", added_by=1)
    ai = _RecordingAI(responses)
    app = BuhCRMApp(
        bot=None,  # type: ignore[arg-type]
        settings=settings,
        repo=repo,
        service=service,
        ai_provider=ai,
        sms_provider=DisabledSmsProvider(),
    )
    return settings, repo, service, ai, app


def test_chat_memory_store_isolates_users_and_limits_turns():
    mem = ChatMemoryStore(max_turns=4, ttl_seconds=600)
    mem.add(1, "user", "удали 4")
    mem.add(1, "bot", "Какой заказ удалить?")
    mem.add(2, "user", "секрет другого юзера")

    h1 = mem.get_history(1)
    h2 = mem.get_history(2)
    assert len(h1) == 2
    assert h1[0]["text"] == "удали 4"
    assert len(h2) == 1
    assert all("секрет" not in m["text"] for m in h1)


def test_uzbek_cyrillic_cancel_words_recognized():
    assert is_cancel_reply("Бекор") is True
    assert is_cancel_reply("бекор кил") is True
    assert is_cancel_reply("bekorqil") is True


def test_cancel_deal_reverts_linked_payments_enforces_rbac_and_audits(tmp_path):
    settings, repo, service, _, _ = _setup(tmp_path, [])
    res = service.create_deal(
        user_id=1,
        client_name="Алишер",
        client_phone="+998901234567",
        title="Berok",
        total_amount="100000",
        initial_payment="10000",
        currency="UZS",
        source="наличные",
    )
    assert res.ok is True and res.deal is not None
    deal_id = res.deal.id
    assert len(repo.list_transactions()) == 1
    assert len(repo.list_deals(only_open=True)) == 1

    # Member 2 cannot cancel Owner 1's deal
    denied = service.cancel_deal(user_id=2, deal_id=deal_id, raw_message="удали заказ 1")
    assert denied.ok is False
    assert repo.get_deal(deal_id).status == "partial"

    # Owner 1 cancels deal -> deal becomes cancelled AND linked payment is soft-deleted
    repo.set_member_language(1, "uz")
    cancelled = service.cancel_deal(user_id=1, deal_id=deal_id, raw_message="4-buyurtmani o'chir")
    assert cancelled.ok is True
    assert "bekor" in cancelled.text.lower() or "o'chir" in cancelled.text.lower()
    deal_after = repo.get_deal(deal_id)
    assert deal_after is not None and deal_after.status == "cancelled"
    assert len(repo.list_deals(only_open=True)) == 0
    assert len(repo.list_transactions()) == 0
    md_files = list(settings.audit_dir.glob("*_audit.md"))
    assert "DELETE" in md_files[0].read_text(encoding="utf-8")


async def test_multi_turn_history_and_recent_transactions_passed_to_ai_and_cancel_deal_works(tmp_path):
    _, repo, service, ai, app = _setup(
        tmp_path,
        [
            AIDispatchResponse(
                decision="allow",
                intent="clarify",
                payload={},
                clarify_question="Qaysi buyurtmani o'chirish kerak?",
            ),
            AIDispatchResponse(
                decision="allow",
                intent="cancel_deal",
                payload={"deal_id": 1},
            ),
        ],
    )
    service.create_deal(
        1,
        client_name="Alisher",
        client_phone="+998901234567",
        title="Berok",
        total_amount="100000",
        initial_payment="10000",
        currency="UZS",
        source="naqd",
    )

    r1 = await app.handle_user_input(1, "Директор", "boss", "Очир у буюртмани")
    assert r1.ok is True
    assert len(ai.calls[0]["recent_transactions"]) == 1

    r2 = await app.handle_user_input(1, "Директор", "boss", "1 чисини")
    assert r2.ok is True
    # Turn 2 MUST receive Turn 1's user + bot messages in recent_history!
    hist = ai.calls[1]["recent_history"]
    assert len(hist) >= 2
    assert any("Очир у буюртмани" in m["text"] for m in hist)
    assert any("Qaysi buyurtmani" in m["text"] for m in hist)
    assert repo.get_deal(1).status == "cancelled"

    # Prompt includes RECENT_CONVERSATION and recent_transactions
    prompt_str = build_dispatch_prompt(
        user_text="1 чисини",
        today_iso="2026-12-02",
        default_currency="UZS",
        clients_ctx=[],
        deals_ctx=[],
        members_ctx=[],
        recent_transactions=ai.calls[1]["recent_transactions"],
        recent_history=hist,
    )
    assert "RECENT_CONVERSATION" in prompt_str
    assert "Очир у буюртмани" in prompt_str
    assert "recent_transactions" in prompt_str
