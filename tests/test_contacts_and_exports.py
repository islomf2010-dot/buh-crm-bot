from decimal import Decimal
import openpyxl

from buh_crm.db.repository import Repository
from buh_crm.messaging.contacts import build_contact_keyboard, build_debt_sms_template
from buh_crm.reports.excel_exporter import export_finance_csv, export_finance_excel
from buh_crm.reports.finance_report import build_finance_report, format_finance_report_text
from buh_crm.reports.pdf_exporter import export_finance_pdf


def test_contact_keyboard_uses_safe_urls_only():
    kb = build_contact_keyboard(
        target_kind="client",
        target_id=7,
        phone="+998901234567",
        username="alisher_uz",
        whatsapp_phone=None,
        prefill_text=build_debt_sms_template("Алишер", "Сайт", "700.00 USD"),
        sms_enabled=False,
    )
    all_buttons = [btn for row in kb.inline_keyboard for btn in row]
    urls = [b.url for b in all_buttons if b.url]
    callbacks = [b.callback_data for b in all_buttons if b.callback_data]
    assert any(u == "https://t.me/alisher_uz" for u in urls)
    assert any(u.startswith("https://wa.me/998901234567?text=") for u in urls)
    assert all(not u.startswith(("tel:", "sms:")) for u in urls)
    assert "contact:client:7" in callbacks


def test_finance_reports_and_pdf_excel_csv_exports(tmp_path):
    repo = Repository(tmp_path / "test.db")
    repo.create_company(name="ООО БухТест", owner_id=1, owner_name="Директор")
    repo.upsert_member(
        telegram_id=2,
        full_name="Менеджер",
        username="mgr",
        phone="+998901112233",
        position="Менеджер",
        role="member",
        added_by=1,
    )
    c = repo.create_client(name="Алишер", created_by=1, phone="+998901234567")
    d = repo.create_deal(
        client_id=c.id,
        title="Разработка сайта",
        total_amount=Decimal("1000.00"),
        currency="USD",
        reported_by=2,
    )
    repo.create_transaction(
        kind="income",
        amount=Decimal("300.00"),
        currency="USD",
        source="карта",
        category="оплата заказа",
        created_by=2,
        client_id=c.id,
        deal_id=d.id,
        tx_date="2026-12-02",
    )
    repo.create_transaction(
        kind="expense",
        amount=Decimal("200000.00"),
        currency="UZS",
        source="наличные",
        category="бензин",
        created_by=1,
        tx_date="2026-12-02",
    )

    general = build_finance_report(repo, scope="general", period_label="2026-12", month="2026-12")
    personal = build_finance_report(repo, scope="personal", period_label="2026-12", month="2026-12", user_id=2)
    assert general.income_by_currency["USD"] == Decimal("300.00")
    assert general.expense_by_currency["UZS"] == Decimal("200000.00")
    assert "UZS" not in personal.expense_by_currency
    assert personal.income_by_currency["USD"] == Decimal("300.00")
    assert "ООО БухТест" in format_finance_report_text(general)

    pdf_path = export_finance_pdf(general, tmp_path / "report.pdf")
    assert pdf_path.read_bytes().startswith(b"%PDF-")
    assert pdf_path.stat().st_size > 2000

    xlsx_path = export_finance_excel(general, tmp_path / "report.xlsx")
    wb = openpyxl.load_workbook(xlsx_path)
    assert {"Сводка", "Операции", "Долги"}.issubset(set(wb.sheetnames))

    csv_path = export_finance_csv(general, tmp_path / "report.csv")
    csv_text = csv_path.read_text(encoding="utf-8-sig")
    assert "Разработка сайта" in csv_text or "оплата заказа" in csv_text
