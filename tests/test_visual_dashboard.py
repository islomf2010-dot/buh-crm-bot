from __future__ import annotations

from pathlib import Path

from PIL import Image

from buh_crm.ai.schema import AIDispatchResponse
from buh_crm.bot.app import BuhCRMApp
from buh_crm.config import load_settings
from buh_crm.core.disambiguation import DisambiguationStore
from buh_crm.core.service import CRMService
from buh_crm.db.repository import Repository
from buh_crm.messaging.sms_provider import DisabledSmsProvider
from buh_crm.reports.audit_writer import AuditFileWriter


class _FakeAI:
    def __init__(self, responses: list[AIDispatchResponse]):
        self._responses = list(responses)

    async def dispatch(self, **kwargs) -> AIDispatchResponse:
        return self._responses.pop(0)


class _PhotoRecordingBot:
    def __init__(self) -> None:
        self.photos: list[tuple[int, object, str | None, object]] = []
        self.messages: list[tuple[int, str]] = []

    async def send_photo(self, chat_id: int, photo, caption=None, parse_mode=None, reply_markup=None):
        self.photos.append((chat_id, photo, caption, reply_markup))

    async def send_message(self, chat_id: int, text: str, parse_mode=None, reply_markup=None):
        self.messages.append((chat_id, text))

    async def send_document(self, chat_id: int, document, caption=None):
        pass


def _setup(tmp_path: Path, responses: list[AIDispatchResponse] | None = None):
    settings = load_settings(base_dir=tmp_path)
    repo = Repository(settings.db_path)
    audit = AuditFileWriter(settings.audit_dir)
    service = CRMService(repo, audit, DisambiguationStore())
    service.register_owner(1, "Директор", "boss", "+998901111111", "Nero Stone")
    bot = _PhotoRecordingBot()
    app = BuhCRMApp(
        bot=bot,  # type: ignore[arg-type]
        settings=settings,
        repo=repo,
        service=service,
        ai_provider=_FakeAI(responses or []),
        sms_provider=DisabledSmsProvider(),
    )
    return settings, repo, service, bot, app


async def test_visual_dashboard_debts_and_client_card_pngs_render_and_send_as_photos(tmp_path):
    _, repo, service, bot, app = _setup(
        tmp_path,
        [
            AIDispatchResponse(decision="allow", intent="visual_dashboard", payload={"view": "dashboard"}),
            AIDispatchResponse(decision="allow", intent="visual_dashboard", payload={"view": "debts"}),
        ],
    )

    # Empty state renders valid PNG cleanly
    empty_dash = app.build_visual_dashboard_result(1, view="dashboard")
    assert empty_dash.ok is True and len(empty_dash.photo_paths) == 1
    with Image.open(empty_dash.photo_paths[0]) as im:
        assert im.format == "PNG"
        assert im.size == (1400, 920)

    # Add multi-currency activity
    deal_res = service.create_deal(
        user_id=1,
        client_name="Алишер",
        client_phone="+998901234567",
        title="Гранит 100м2",
        total_amount="12000000",
        initial_payment="5000000",
        currency="UZS",
        source="карта",
    )
    assert deal_res.client_card is not None
    client_id = deal_res.client_card.id

    service.record_transaction(
        user_id=1,
        kind="expense",
        amount="1200000",
        currency="UZS",
        source="наличные",
        category="доставка",
    )
    service.record_transaction(
        user_id=1,
        kind="income",
        amount="1000",
        currency="USD",
        source="карта",
        category="предоплата",
    )

    # AI intent -> financial dashboard PNG with currency switcher buttons
    r_dash = await app.handle_user_input(1, "Директор", "boss", "покажи график финансов")
    assert r_dash.ok is True and len(r_dash.photo_paths) == 1
    assert r_dash.reply_markup is not None
    cbs = [b.callback_data for row in r_dash.reply_markup.inline_keyboard for b in row]
    assert "charts:dashboard:UZS" in cbs
    assert "charts:dashboard:USD" in cbs
    assert "charts:debts" in cbs
    with Image.open(r_dash.photo_paths[0]) as im:
        assert im.format == "PNG"
        assert im.size == (1400, 920)

    # Send via _send_service_result -> delivers as inline Telegram photo with caption & keyboard
    await app._send_service_result(1, 1, r_dash)
    assert len(bot.photos) == 1
    assert bot.photos[0][2] is not None and "дашборд" in bot.photos[0][2].lower()

    # AI intent -> debts visual chart PNG (Uzbek language check)
    repo.set_member_language(1, "uz")
    r_debts = await app.handle_user_input(1, "Директор", "boss", "qarzlar grafigini ko'rsat")
    assert r_debts.ok is True and len(r_debts.photo_paths) == 1
    with Image.open(r_debts.photo_paths[0]) as im:
        assert im.format == "PNG"
        assert im.size[0] == 1320

    # Visual Client Card PNG
    r_card = app.build_visual_client_card_result(1, client_id)
    assert r_card.ok is True and len(r_card.photo_paths) == 1
    with Image.open(r_card.photo_paths[0]) as im:
        assert im.format == "PNG"
        assert im.size == (1100, 620)
