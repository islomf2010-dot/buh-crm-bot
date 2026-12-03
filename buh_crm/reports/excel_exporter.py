from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

import openpyxl
from openpyxl.styles import Font, PatternFill

from buh_crm.core.i18n import normalize_lang
from buh_crm.reports.finance_report import FinanceReportData


def _style_header(ws, row_idx: int = 1) -> None:
    fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
    font = Font(bold=True, color="FFFFFF")
    for cell in ws[row_idx]:
        cell.fill = fill
        cell.font = font


def _auto_fit_columns(ws) -> None:
    for col in ws.columns:
        max_len = 0
        col_letter = col[0].column_letter
        for cell in col:
            val = str(cell.value or "")
            if len(val) > max_len:
                max_len = len(val)
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 48)


def export_finance_excel(report: FinanceReportData, output_path: Path, lang: str = "ru") -> Path:
    is_uz = normalize_lang(lang) == "uz"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()

    # Sheet 1: Summary
    ws_sum = wb.active
    ws_sum.title = "Yakun" if is_uz else "Сводка"
    ws_sum.append(["Hisobot" if is_uz else "Отчёт", report.title])
    ws_sum.append(["Kompaniya" if is_uz else "Компания", report.company_name])
    ws_sum.append(["Davr" if is_uz else "Период", report.period_label])
    ws_sum.append([])
    ws_sum.append(
        ["Valyuta", "Kirim", "Chiqim", "Yakun"]
        if is_uz
        else ["Валюта", "Приход", "Расход", "Итог"]
    )
    _style_header(ws_sum, row_idx=5)

    all_currencies = sorted(set(report.income_by_currency) | set(report.expense_by_currency))
    for curr in all_currencies:
        inc = report.income_by_currency.get(curr, Decimal("0.00"))
        exp = report.expense_by_currency.get(curr, Decimal("0.00"))
        net = report.net_by_currency.get(curr, Decimal("0.00"))
        ws_sum.append([curr, float(inc), float(exp), float(net)])
    _auto_fit_columns(ws_sum)

    # Sheet 2: Transactions
    ws_tx = wb.create_sheet("Operatsiyalar" if is_uz else "Операции")
    ws_tx.append(
        ["ID", "Sana", "Turi", "Summa", "Valyuta", "Manba", "Kategoriya", "Mijoz", "Izoh", "Kiritdi"]
        if is_uz
        else ["ID", "Дата", "Тип", "Сумма", "Валюта", "Источник", "Категория", "Клиент", "Комментарий", "Внёс"]
    )
    _style_header(ws_tx, row_idx=1)
    for tx in report.transactions:
        kind_lbl = ("Kirim" if tx.kind == "income" else "Chiqim") if is_uz else ("Приход" if tx.kind == "income" else "Расход")
        ws_tx.append(
            [
                tx.id,
                tx.tx_date,
                kind_lbl,
                float(tx.amount),
                tx.currency,
                tx.source,
                tx.category,
                report.client_labels.get(tx.client_id, "") if tx.client_id else "",
                tx.comment or "",
                report.member_labels.get(tx.created_by, f"#{tx.created_by}"),
            ]
        )
    _auto_fit_columns(ws_tx)

    # Sheet 3: Debts
    ws_debts = wb.create_sheet("Qarzlar" if is_uz else "Долги")
    ws_debts.append(
        ["Buyurtma ID", "Mijoz", "Buyurtma", "Jami", "To'langan", "Qoldiq", "Valyuta", "Muddat", "Mas'ul"]
        if is_uz
        else ["ID заказа", "Клиент", "Заказ", "Всего", "Оплачено", "Остаток", "Валюта", "Срок", "Ответственный"]
    )
    _style_header(ws_debts, row_idx=1)
    for d in report.open_deals:
        ws_debts.append(
            [
                d.id,
                report.client_labels.get(d.client_id, f"#{d.client_id}"),
                d.title,
                float(d.total_amount),
                float(d.paid_amount),
                float(d.remaining_amount),
                d.currency,
                d.due_date or "",
                report.member_labels.get(d.reported_by, f"#{d.reported_by}"),
            ]
        )
    _auto_fit_columns(ws_debts)

    wb.save(str(output_path))
    return output_path


def export_finance_csv(report: FinanceReportData, output_path: Path, lang: str = "ru") -> Path:
    is_uz = normalize_lang(lang) == "uz"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["ID", "Sana", "Turi", "Summa", "Valyuta", "Manba", "Kategoriya", "Mijoz", "Izoh", "Kiritdi"]
            if is_uz
            else ["ID", "Дата", "Тип", "Сумма", "Валюта", "Источник", "Категория", "Клиент", "Комментарий", "Внёс"]
        )
        for tx in report.transactions:
            kind_lbl = ("Kirim" if tx.kind == "income" else "Chiqim") if is_uz else ("Приход" if tx.kind == "income" else "Расход")
            writer.writerow(
                [
                    tx.id,
                    tx.tx_date,
                    kind_lbl,
                    f"{tx.amount:.2f}",
                    tx.currency,
                    tx.source,
                    tx.category,
                    report.client_labels.get(tx.client_id, "") if tx.client_id else "",
                    tx.comment or "",
                    report.member_labels.get(tx.created_by, f"#{tx.created_by}"),
                ]
            )
    return output_path
