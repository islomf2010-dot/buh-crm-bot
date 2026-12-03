from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from buh_crm.ai.schema import AIDispatchResponse
from buh_crm.bot.app import BuhCRMApp
from buh_crm.config import load_settings
from buh_crm.core.disambiguation import DisambiguationStore
from buh_crm.core.service import CRMService, OFFTOPIC_REFUSAL_TEXT
from buh_crm.db.repository import Repository
from buh_crm.messaging.sms_provider import DisabledSmsProvider
from buh_crm.reports.audit_writer import AuditFileWriter
from buh_crm.scheduler.reminders import DebtReminderScheduler


class _FakeAIProvider:
    def __init__(self, responses: list[AIDispatchResponse]) -> None:
        self._responses = list(responses)

    async def dispatch(self, **kwargs) -> AIDispatchResponse:
        return self._responses.pop(0)


async def test_reminder_deduplicates_across_restarts_and_stops_when_paid(tmp_path):
    repo = Repository(tmp_path / "test.db")
    repo.create_company(
        name="ООО Тест",
        owner_id=1,
        owner_name="Директор",
        timezone_name="Asia/Tashkent",
        reminder_time="10:00",
    )
    repo.upsert_member(2, "Сардор", "sardor", "+998901112233", "Менеджер", "member", added_by=1)
    client = repo.create_client(name="Алишер", created_by=2, phone="+998901234567", telegram_username="alisher")
    deal = repo.create_deal(
        client_id=client.id,
        title="Сайт",
        total_amount=Decimal("1000.00"),
        currency="USD",
        reported_by=2,
        created_at="2026-12-01T15:00:00+05:00",
    )
    repo.create_transaction(
        kind="income",
        amount=Decimal("300.00"),
        currency="USD",
        source="карта",
        category="оплата заказа",
        created_by=2,
        client_id=client.id,
        deal_id=deal.id,
        tx_date="2026-12-01",
    )

    sent: list[tuple[int, str, object]] = []

    async def fake_send(chat_id: int, text: str, kb) -> None:
        sent.append((chat_id, text, kb))

    tz = ZoneInfo("Asia/Tashkent")
    sched1 = DebtReminderScheduler(repo, fake_send, sms_enabled=False)

    # Before 10:00 local -> 0 sent
    t_early = datetime(2026, 12, 2, 9, 50, tzinfo=tz).astimezone(timezone.utc)
    assert await sched1.run_once(now_utc=t_early) == 0

    # At 10:05 local -> 1 sent to member 2
    t_due = datetime(2026, 12, 2, 10, 5, tzinfo=tz).astimezone(timezone.utc)
    assert await sched1.run_once(now_utc=t_due) == 1
    assert len(sent) == 1
    assert sent[0][0] == 2
    assert "700.00 USD" in sent[0][1]
    assert sent[0][2] is not None

    # Restart simulation on same local day -> deduplicated (0 sent)
    sched2 = DebtReminderScheduler(repo, fake_send, sms_enabled=False)
    t_later = datetime(2026, 12, 2, 11, 0, tzinfo=tz).astimezone(timezone.utc)
    assert await sched2.run_once(now_utc=t_later) == 0

    # Next day -> sends again because still unpaid
    t_next_day = datetime(2026, 12, 3, 10, 5, tzinfo=tz).astimezone(timezone.utc)
    assert await sched2.run_once(now_utc=t_next_day) == 1

    # Pay remaining 700 USD -> stops notifying on following day
    repo.create_transaction(
        kind="income",
        amount=Decimal("700.00"),
        currency="USD",
        source="наличные",
        category="оплата заказа",
        created_by=2,
        client_id=client.id,
        deal_id=deal.id,
        tx_date="2026-12-03",
    )
    t_after_paid = datetime(2026, 12, 4, 10, 5, tzinfo=tz).astimezone(timezone.utc)
    assert await sched2.run_once(now_utc=t_after_paid) == 0


async def test_bot_app_end_to_end_dispatch_offtopic_and_export(tmp_path):
    settings = load_settings(base_dir=tmp_path)
    repo = Repository(settings.db_path)
    audit = AuditFileWriter(settings.audit_dir)
    disamb = DisambiguationStore()
    service = CRMService(repo, audit, disamb)
    service.register_owner(1, "Директор", "boss", "+998901112233", "ООО Бухгалтерия")
    repo.upsert_member(2, "Сардор", "sardor", "+998905556677", "Бухгалтер", "member", added_by=1)

    fake_ai = _FakeAIProvider(
        [
            AIDispatchResponse(decision="reject", intent=None, payload={}, clarify_question=None),
            AIDispatchResponse(
                decision="allow",
                intent="create_deal",
                payload={
                    "client_name": "Алишер",
                    "client_phone": "+998901234567",
                    "title": "Разработка сайта",
                    "total_amount": "1000",
                    "initial_payment": "300",
                    "currency": "USD",
                    "source": "карта",
                },
            ),
            AIDispatchResponse(
                decision="allow",
                intent="export_document",
                payload={"scope": "general", "format": "pdf", "month": service.current_month()},
            ),
            AIDispatchResponse(
                decision="allow",
                intent="audit_report",
                payload={"month": service.current_month()},
            ),
        ]
    )

    app = BuhCRMApp(
        bot=None,  # type: ignore[arg-type]
        settings=settings,
        repo=repo,
        service=service,
        ai_provider=fake_ai,
        sms_provider=DisabledSmsProvider(),
    )

    # 1. Off-topic message rejected and audited
    r1 = await app.handle_user_input(2, "Сардор", "sardor", "как сделать яичницу?")
    assert r1.ok is False
    assert r1.text == OFFTOPIC_REFUSAL_TEXT
    md_files = list(settings.audit_dir.glob("*_audit.md"))
    assert len(md_files) == 1
    assert "как сделать яичницу" in md_files[0].read_text(encoding="utf-8")

    # 2. Deal + partial payment created
    r2 = await app.handle_user_input(2, "Сардор", "sardor", "Алишер заказал сайт за 1000$, дал 300$ на карту")
    assert r2.ok is True
    assert r2.client_card is not None
    assert "700.00 USD" in r2.text

    # 3. Export general PDF
    r3 = await app.handle_user_input(2, "Сардор", "sardor", "сделай PDF общего отчета")
    assert r3.ok is True
    assert len(r3.export_paths) == 1
    assert r3.export_paths[0].read_bytes().startswith(b"%PDF-")

    # 4. Member denied audit_report and logged
    r4 = await app.handle_user_input(2, "Сардор", "sardor", "скинь аудит")
    assert r4.ok is False
    assert r4.export_paths == []
    assert "ACCESS_DENIED" in md_files[0].read_text(encoding="utf-8")
