from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import openpyxl

from buh_crm.bot.app import BuhCRMApp
from buh_crm.config import load_settings
from buh_crm.core.disambiguation import DisambiguationStore
from buh_crm.core.excel_importer import parse_excel_file
from buh_crm.core.service import CRMService
from buh_crm.db.repository import Repository
from buh_crm.messaging.sms_provider import DisabledSmsProvider
from buh_crm.reports.audit_writer import AuditFileWriter
from buh_crm.reports.excel_exporter import export_finance_excel
from buh_crm.reports.finance_report import build_finance_report


class _FailIfCalledAI:
    """Fails the test if AI is called when deterministic Excel or wizard flow should handle it."""

    async def dispatch(self, **kwargs):
        raise AssertionError(f"AI should not be invoked here, got kwargs={kwargs}")


def _setup(tmp_path: Path):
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
        ai_provider=_FailIfCalledAI(),
        sms_provider=DisabledSmsProvider(),
    )
    return settings, repo, service, app


def test_parse_custom_multisheet_excel_with_banner_totals_and_uzbek_headers(tmp_path):
    wb = openpyxl.Workbook()

    # Sheet 1: Deals with banner row before header + total footer row
    ws_deals = wb.active
    ws_deals.title = "Buyurtmalar"
    ws_deals.append(["Dekabr oyi buyurtmalari"])
    ws_deals.append(["Mijoz", "Telefon", "Buyurtma", "Jami", "To'langan", "Muddat", "Manba"])
    ws_deals.append(["Alisher", "+998 90 123 45 67", "100 kv tosh", "1 000$", "300$", "20.12.2026", "karta"])
    ws_deals.append(["Bekzod", "", "Sayt", "500 ming", "0", "2026-12-25", "naqd"])
    ws_deals.append(["Jami", "", "", "1500", "300", "", ""])

    # Sheet 2: Cashflow with separate Приход / Расход columns
    ws_cash = wb.create_sheet("Касса")
    ws_cash.append(["Дата", "Приход", "Расход", "Валюта", "Категория", "Источник", "Комментарий"])
    ws_cash.append(["02.12.2026", "250 000", "", "UZS", "консультация", "наличные", "Клиент с улицы"])
    ws_cash.append(["02.12.2026", "", "120 000", "UZS", "бензин", "карта", "Доставка"])
    ws_cash.append(["Итого", "250 000", "120 000", "", "", "", ""])

    # Sheet 3: Standalone Clients list
    ws_clients = wb.create_sheet("Клиенты")
    ws_clients.append(["Клиент", "Телефон", "Telegram", "Компания"])
    ws_clients.append(["Дилшод", "+998909998877", "@dilshod_dev", "Nero Stone"])

    xlsx_path = tmp_path / "buh_data.xlsx"
    wb.save(str(xlsx_path))

    parsed = parse_excel_file(xlsx_path, default_currency="UZS")
    assert len(parsed.deals) == 2
    assert parsed.deals[0].client_name == "Alisher"
    assert parsed.deals[0].client_phone == "+998901234567"
    assert parsed.deals[0].total_amount == Decimal("1000.00")
    assert parsed.deals[0].paid_amount == Decimal("300.00")
    assert parsed.deals[0].currency == "USD"
    assert parsed.deals[0].due_date == "2026-12-20"

    assert parsed.deals[1].client_name == "Bekzod"
    assert parsed.deals[1].total_amount == Decimal("500000.00")
    assert parsed.deals[1].paid_amount == Decimal("0.00")
    assert parsed.deals[1].currency == "UZS"

    assert len(parsed.transactions) == 2
    assert parsed.transactions[0].kind == "income"
    assert parsed.transactions[0].amount == Decimal("250000.00")
    assert parsed.transactions[0].tx_date == "2026-12-02"
    assert parsed.transactions[1].kind == "expense"
    assert parsed.transactions[1].amount == Decimal("120000.00")

    assert len(parsed.clients) == 1
    assert parsed.clients[0].name == "Дилшод"
    assert parsed.clients[0].telegram_username == "dilshod_dev"
    assert parsed.clients[0].company_name == "Nero Stone"


def test_excel_study_preview_confirm_import_and_audit(tmp_path):
    settings, repo, service, app = _setup(tmp_path)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Заказы"
    ws.append(["Клиент", "Телефон", "Заказ", "Всего", "Оплачено", "Валюта"])
    ws.append(["Тимур", "+998901112233", "Мраморная лестница", 2000, 500, "USD"])
    xlsx_path = tmp_path / "orders.xlsx"
    wb.save(str(xlsx_path))

    # Step 1: Study file -> preview + confirm/cancel buttons, nothing written yet
    preview_res = app.handle_excel_attachment(1, xlsx_path)
    assert preview_res.ok is True
    assert preview_res.reply_markup is not None
    assert "orders.xlsx" in preview_res.text
    assert "Тимур" in preview_res.text
    assert len(repo.list_deals()) == 0

    confirm_cb = preview_res.reply_markup.inline_keyboard[0][0].callback_data
    assert confirm_cb and confirm_cb.startswith("xlimport:confirm:")
    token = confirm_cb.split(":", 2)[2]

    # Unauthorized user cannot confirm someone else's token
    wrong_user = app.confirm_excel_import(2, token)
    assert wrong_user.ok is False
    assert len(repo.list_deals()) == 0

    # Owner confirms -> data imported & audited
    imported_res = app.confirm_excel_import(1, token)
    assert imported_res.ok is True
    deals = repo.list_deals()
    assert len(deals) == 1
    assert deals[0].title == "Мраморная лестница"
    assert deals[0].total_amount == Decimal("2000.00")
    assert deals[0].paid_amount == Decimal("500.00")
    assert deals[0].remaining_amount == Decimal("1500.00")
    assert len(repo.list_transactions()) == 1

    md_files = list(settings.audit_dir.glob("*_audit.md"))
    assert "IMPORT" in md_files[0].read_text(encoding="utf-8")


def test_roundtrip_exported_excel_avoids_double_counting_deal_payments(tmp_path):
    _, repo1, service1, _ = _setup(tmp_path / "src")
    service1.create_deal(
        user_id=1,
        client_name="Алишер",
        client_phone="+998901234567",
        title="Гранит",
        total_amount="1000",
        initial_payment="400",
        currency="USD",
        source="карта",
    )
    service1.record_transaction(
        user_id=1,
        kind="expense",
        amount="150000",
        currency="UZS",
        source="наличные",
        category="бензин",
    )
    month = service1.current_month()
    rep = build_finance_report(repo1, scope="general", period_label=month, month=month, lang="ru")
    exported_xlsx = export_finance_excel(rep, tmp_path / "export.xlsx", lang="ru")

    # Import into a fresh CRM instance
    _, repo2, _, app2 = _setup(tmp_path / "dst")
    prev = app2.handle_excel_attachment(1, exported_xlsx)
    assert prev.ok is True and prev.reply_markup is not None
    token = prev.reply_markup.inline_keyboard[0][0].callback_data.split(":", 2)[2]
    res = app2.confirm_excel_import(1, token)
    assert res.ok is True

    deals = repo2.list_deals()
    txs = repo2.list_transactions()
    assert len(deals) == 1
    assert deals[0].paid_amount == Decimal("400.00")
    assert deals[0].remaining_amount == Decimal("600.00")
    # 1 initial deal payment (400 USD) + 1 expense (150000 UZS) — NO duplicate 400 USD!
    assert len(txs) == 2


def test_csv_import_and_legacy_xls_rejection(tmp_path):
    _, repo, _, app = _setup(tmp_path)

    csv_path = tmp_path / "cash.csv"
    csv_path.write_text(
        "Дата;Тип;Сумма;Валюта;Категория;Источник\n2026-12-03;Расход;75000;UZS;обед;наличные\n",
        encoding="utf-8",
    )
    prev = app.handle_excel_attachment(1, csv_path)
    assert prev.ok is True and prev.reply_markup is not None
    token = prev.reply_markup.inline_keyboard[0][0].callback_data.split(":", 2)[2]
    res = app.confirm_excel_import(1, token)
    assert res.ok is True
    assert len(repo.list_transactions()) == 1
    assert repo.list_transactions()[0].amount == Decimal("75000.00")

    xls_path = tmp_path / "old.xls"
    xls_path.write_bytes(b"fake-xls")
    xls_res = app.handle_excel_attachment(1, xls_path)
    assert xls_res.ok is False
    assert ".xlsx" in xls_res.text


async def test_button_order_wizard_creates_deal_without_ai_and_supports_delete_button_with_rbac(tmp_path):
    settings, repo, service, app = _setup(tmp_path)

    # Pre-create an existing client with contact to test 1-tap client button + auto-skip contact
    existing = repo.create_client(name="Рустам", created_by=1, phone="+998907776655")

    # 1. Start wizard via button
    s1 = app.start_order_wizard(2)  # member 2
    assert s1.ok is True and s1.reply_markup is not None
    btn_callbacks = [b.callback_data for row in s1.reply_markup.inline_keyboard for b in row]
    assert f"ordwiz:client:{existing.id}" in btn_callbacks

    # Pick existing client via button -> jumps to title
    s2 = app.handle_order_wizard_client_pick(2, existing.id)
    assert s2.ok is True
    assert "Рустам" in s2.text

    # Enter title -> total_amount (zero AI calls!)
    s3 = await app.handle_user_input(2, "Сардор", "sardor", "Облицовка фасада")
    assert s3.ok is True

    # Enter total amount -> initial_payment
    s4 = await app.handle_user_input(2, "Сардор", "sardor", "1500$")
    assert s4.ok is True

    # Enter prepayment + source -> contact auto-skipped (existing has phone!) -> due_date
    s5 = await app.handle_user_input(2, "Сардор", "sardor", "500$ карта")
    assert s5.ok is True
    assert "срок" in s5.text.lower() or "дату" in s5.text.lower()

    # Skip due_date via button -> deal created!
    s6 = app.handle_order_wizard_skip(2)
    assert s6.ok is True
    assert s6.deal is not None
    deal_id = s6.deal.id
    assert s6.deal.title == "Облицовка фасада"
    assert s6.deal.total_amount == Decimal("1500.00")
    assert s6.deal.paid_amount == Decimal("500.00")
    assert s6.deal.currency == "USD"

    # Owner creates another deal so we can verify RBAC in delete list
    owner_deal_res = service.create_deal(
        user_id=1,
        client_name="Азиз",
        client_phone="+998903334455",
        title="Столешница",
        total_amount="800",
        currency="USD",
    )
    assert owner_deal_res.deal is not None
    owner_deal_id = owner_deal_res.deal.id

    # Member 2 delete menu ONLY shows member 2's deal, not owner's
    del_menu_m2 = app.build_delete_order_menu(2)
    assert del_menu_m2.ok is True and del_menu_m2.reply_markup is not None
    cbs_m2 = [b.callback_data for row in del_menu_m2.reply_markup.inline_keyboard for b in row]
    assert f"order:del_ask:{deal_id}" in cbs_m2
    assert f"order:del_ask:{owner_deal_id}" not in cbs_m2

    # Member 2 cannot confirm-delete owner's deal directly
    denied = app.build_delete_order_confirm(2, owner_deal_id)
    assert denied.ok is False

    # Owner sees BOTH deals and deletes member 2's deal via confirm button
    del_menu_owner = app.build_delete_order_menu(1)
    cbs_owner = [b.callback_data for row in del_menu_owner.reply_markup.inline_keyboard for b in row]
    assert f"order:del_ask:{deal_id}" in cbs_owner
    assert f"order:del_ask:{owner_deal_id}" in cbs_owner

    confirm_view = app.build_delete_order_confirm(1, deal_id)
    assert confirm_view.ok is True and confirm_view.reply_markup is not None
    confirm_cbs = [b.callback_data for row in confirm_view.reply_markup.inline_keyboard for b in row]
    assert f"order:del_confirm:{deal_id}" in confirm_cbs

    deleted = app.execute_delete_order_button(1, deal_id)
    assert deleted.ok is True
    assert repo.get_deal(deal_id).status == "cancelled"
    assert len(repo.list_transactions()) == 0
    md_files = list(settings.audit_dir.glob("*_audit.md"))
    assert "DELETE" in md_files[0].read_text(encoding="utf-8")


async def test_button_order_wizard_uzbek_new_client_full_flow_and_cancel(tmp_path):
    _, repo, _, app = _setup(tmp_path)
    repo.set_member_language(1, "uz")

    # Test cancel flow
    s_start = app.start_order_wizard(1)
    assert "Yangi buyurtma" in s_start.text
    s_cancel = app.handle_order_wizard_cancel(1)
    assert s_cancel.ok is True
    assert "bekor" in s_cancel.text.lower()
    assert app.order_wizards.get(1) is None

    # Full flow for new client in Uzbek
    app.start_order_wizard(1)
    await app.handle_user_input(1, "Директор", "boss", "Jasur")
    await app.handle_user_input(1, "Директор", "boss", "Granit plita")
    await app.handle_user_input(1, "Директор", "boss", "2000$")
    # Paid in full -> prompts for contact, then auto-skips due_date!
    s_contact = await app.handle_user_input(1, "Директор", "boss", "2000$ naqd")
    assert "kontakt" in s_contact.text.lower()
    s_done = await app.handle_user_input(1, "Директор", "boss", "+998908887766")
    assert s_done.ok is True and s_done.deal is not None
    assert s_done.deal.status == "paid"
    assert s_done.deal.remaining_amount == Decimal("0.00")
    c = repo.get_client(s_done.deal.client_id)
    assert c is not None and c.phone == "+998908887766"


async def test_clickable_clients_list_pagination_card_view_and_add_order_shortcut(tmp_path):
    _, repo, service, app = _setup(tmp_path)

    # Empty list returns helpful hint
    empty = app.build_clients_list_result(1, page=0)
    assert empty.ok is True
    assert "пуст" in empty.text.lower()

    # Create 12 clients so pagination (page size 10) activates -> 2 pages
    created_clients = []
    for i in range(1, 13):
        c = repo.create_client(
            name=f"Клиент {i:02d}",
            created_by=1,
            phone=f"+9989010000{i:02d}",
            telegram_username=f"client_{i:02d}",
            company_name=f"Фирма {i:02d}",
            notes=f"Заметка {i:02d}",
        )
        created_clients.append(c)

    # Add a deal + partial payment to Client 01
    target_client = created_clients[0]
    service.create_deal(
        user_id=1,
        client_id=target_client.id,
        title="Облицовка гранитом",
        total_amount="1200",
        initial_payment="400",
        currency="USD",
        source="карта",
    )

    # Page 0: 10 clients + pagination Next button
    p0 = app.build_clients_list_result(1, page=0)
    assert p0.ok is True and p0.reply_markup is not None
    assert "(1/2)" in p0.text
    p0_cbs = [b.callback_data for row in p0.reply_markup.inline_keyboard for b in row]
    assert "clients:list:1" in p0_cbs
    assert f"client:view:{target_client.id}:0" in p0_cbs
    # Debt badge shown on client button
    p0_texts = [b.text for row in p0.reply_markup.inline_keyboard for b in row]
    assert any("Клиент 01" in txt and "800.00 USD" in txt for txt in p0_texts)

    # Page 1: remaining 2 clients + Back button
    p1 = app.build_clients_list_result(1, page=1)
    assert p1.ok is True and p1.reply_markup is not None
    assert "(2/2)" in p1.text
    p1_cbs = [b.callback_data for row in p1.reply_markup.inline_keyboard for b in row]
    assert "clients:list:0" in p1_cbs

    # Tap client -> full info card with contacts, stats, deals, recent txs, and action buttons
    card = app.show_client_card_from_list(1, target_client.id, back_page=0)
    assert card.ok is True and card.reply_markup is not None
    assert "Клиент 01" in card.text
    assert "Фирма 01" in card.text
    assert "+998901000001" in card.text
    assert "@client_01" in card.text
    assert "Заметка 01" in card.text
    assert "Облицовка гранитом" in card.text
    assert "400.00 USD" in card.text
    assert "800.00 USD" in card.text
    assert "Всего заказов: <b>1</b>" in card.text

    card_cbs = [b.callback_data for row in card.reply_markup.inline_keyboard for b in row if b.callback_data]
    card_urls = [b.url for row in card.reply_markup.inline_keyboard for b in row if b.url]
    assert f"client:add_order:{target_client.id}" in card_cbs
    assert "clients:list:0" in card_cbs
    assert "https://t.me/client_01" in card_urls

    # Tap "Заказ этому клиенту" -> jumps straight into step 2 (title) of Add Order wizard!
    wiz = app.start_order_wizard_for_client(1, target_client.id)
    assert wiz.ok is True
    assert "Клиент 01" in wiz.text
    state = app.order_wizards.get(1)
    assert state is not None and state.step == "title" and state.client_id == target_client.id

    # Uzbek localization on clients list & card
    repo.set_member_language(1, "uz")
    uz_list = app.build_clients_list_result(1, page=0)
    assert "Mijozlar ro'yxati" in uz_list.text
    uz_card = app.show_client_card_from_list(1, target_client.id, back_page=0)
    assert "Mijoz kartochkasi" in uz_card.text
    assert "Jami buyurtmalar" in uz_card.text

