from __future__ import annotations

import html
from decimal import Decimal
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from buh_crm.core.i18n import normalize_lang
from buh_crm.core.money import format_money
from buh_crm.reports.finance_report import FinanceReportData

_REGISTERED_FONTS: tuple[str, str] | None = None


def _resolve_cyrillic_fonts(font_dir: str | None = None) -> tuple[str, str]:
    global _REGISTERED_FONTS
    if _REGISTERED_FONTS is not None:
        return _REGISTERED_FONTS

    candidates: list[tuple[Path, Path]] = []
    if font_dir:
        custom = Path(font_dir)
        candidates.append((custom / "NotoSans-Regular.ttf", custom / "NotoSans-Bold.ttf"))
        candidates.append((custom / "DejaVuSans.ttf", custom / "DejaVuSans-Bold.ttf"))
    candidates.extend(
        [
            (Path("/usr/share/fonts/noto/NotoSans-Regular.ttf"), Path("/usr/share/fonts/noto/NotoSans-Bold.ttf")),
            (Path("/usr/share/fonts/TTF/DejaVuSans.ttf"), Path("/usr/share/fonts/TTF/DejaVuSans-Bold.ttf")),
            (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
        ]
    )

    for regular, bold in candidates:
        if regular.is_file():
            pdfmetrics.registerFont(TTFont("BuhSans", str(regular)))
            if bold.is_file():
                pdfmetrics.registerFont(TTFont("BuhSans-Bold", str(bold)))
                _REGISTERED_FONTS = ("BuhSans", "BuhSans-Bold")
            else:
                _REGISTERED_FONTS = ("BuhSans", "BuhSans")
            return _REGISTERED_FONTS

    return ("Helvetica", "Helvetica-Bold")


def export_finance_pdf(
    report: FinanceReportData,
    output_path: Path,
    font_dir: str | None = None,
    lang: str = "ru",
) -> Path:
    is_uz = normalize_lang(lang) == "uz"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    regular_font, bold_font = _resolve_cyrillic_fonts(font_dir)

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "BuhTitle",
        parent=styles["Heading1"],
        fontName=bold_font,
        fontSize=15,
        leading=19,
        textColor=colors.HexColor("#111827"),
    )
    sub_style = ParagraphStyle(
        "BuhSub",
        parent=styles["Normal"],
        fontName=regular_font,
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#4B5563"),
    )
    h2_style = ParagraphStyle(
        "BuhH2",
        parent=styles["Heading2"],
        fontName=bold_font,
        fontSize=11,
        leading=15,
        spaceBefore=10,
        spaceAfter=4,
        textColor=colors.HexColor("#1F2937"),
    )
    cell_style = ParagraphStyle(
        "BuhCell",
        parent=styles["Normal"],
        fontName=regular_font,
        fontSize=8.5,
        leading=11,
    )

    sub_line = (
        f"Kompaniya: {report.company_name} | Davr: {report.period_label}"
        if is_uz
        else f"Компания: {report.company_name} | Период: {report.period_label}"
    )
    story: list = [
        Paragraph(html.escape(report.title), title_style),
        Paragraph(html.escape(sub_line), sub_style),
        Spacer(1, 8),
    ]

    # Summary by currency
    story.append(Paragraph("Valyutalar bo'yicha yakun" if is_uz else "Сводка по валютам", h2_style))
    all_currencies = sorted(set(report.income_by_currency) | set(report.expense_by_currency))
    summary_rows = [
        ["Valyuta", "Kirim", "Chiqim", "Yakun (balans)"]
        if is_uz
        else ["Валюта", "Приход", "Расход", "Итог (баланс)"]
    ]
    if all_currencies:
        for curr in all_currencies:
            inc = report.income_by_currency.get(curr, Decimal("0.00"))
            exp = report.expense_by_currency.get(curr, Decimal("0.00"))
            net = report.net_by_currency.get(curr, Decimal("0.00"))
            summary_rows.append(
                [curr, format_money(inc, curr), format_money(exp, curr), format_money(net, curr)]
            )
    else:
        summary_rows.append(["—", "0", "0", "0"])

    summary_tbl = Table(summary_rows, colWidths=[28 * mm, 50 * mm, 50 * mm, 54 * mm])
    summary_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F2937")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), bold_font),
                ("FONTNAME", (0, 1), (-1, -1), regular_font),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D1D5DB")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F9FAFB")]),
                ("PADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(summary_tbl)
    story.append(Spacer(1, 8))

    # Open debts
    story.append(
        Paragraph(
            f"Ochiq qarzlar ({len(report.open_deals)})" if is_uz else f"Открытые долги ({len(report.open_deals)})",
            h2_style,
        )
    )
    debt_rows = [
        ["ID", "Mijoz", "Buyurtma", "To'langan / Jami", "Qoldiq", "Mas'ul"]
        if is_uz
        else ["ID", "Клиент", "Заказ", "Оплачено / Всего", "Остаток", "Ведёт"]
    ]
    if report.open_deals:
        for d in report.open_deals:
            debt_rows.append(
                [
                    f"#{d.id}",
                    Paragraph(html.escape(report.client_labels.get(d.client_id, f"#{d.client_id}")), cell_style),
                    Paragraph(html.escape(d.title), cell_style),
                    Paragraph(
                        html.escape(f"{format_money(d.paid_amount, d.currency)} / {format_money(d.total_amount, d.currency)}"),
                        cell_style,
                    ),
                    Paragraph(html.escape(format_money(d.remaining_amount, d.currency)), cell_style),
                    Paragraph(html.escape(report.member_labels.get(d.reported_by, f"#{d.reported_by}")), cell_style),
                ]
            )
    else:
        debt_rows.append(["—", "Нет открытых долгов", "", "", "", ""])

    debt_tbl = Table(debt_rows, colWidths=[12 * mm, 36 * mm, 42 * mm, 38 * mm, 28 * mm, 26 * mm])
    debt_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#374151")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), bold_font),
                ("FONTNAME", (0, 1), (-1, -1), regular_font),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D1D5DB")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("PADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(debt_tbl)
    story.append(Spacer(1, 8))

    # Transactions table
    story.append(
        Paragraph(
            f"Operatsiyalar ({len(report.transactions)})" if is_uz else f"Операции ({len(report.transactions)})",
            h2_style,
        )
    )
    tx_rows = [
        ["Sana", "Turi", "Summa", "Manba", "Kategoriya / Mijoz", "Kiritdi"]
        if is_uz
        else ["Дата", "Тип", "Сумма", "Источник", "Категория / Клиент", "Внёс"]
    ]
    if report.transactions:
        for tx in report.transactions:
            if is_uz:
                kind_str = "Kirim" if tx.kind == "income" else "Chiqim"
            else:
                kind_str = "Приход" if tx.kind == "income" else "Расход"
            client_part = (
                f" ({report.client_labels.get(tx.client_id, '')})" if tx.client_id else ""
            )
            detail = f"{tx.category}{client_part}"
            if tx.comment:
                detail += f" — {tx.comment}"
            tx_rows.append(
                [
                    tx.tx_date,
                    kind_str,
                    Paragraph(html.escape(format_money(tx.amount, tx.currency)), cell_style),
                    Paragraph(html.escape(tx.source), cell_style),
                    Paragraph(html.escape(detail), cell_style),
                    Paragraph(html.escape(report.member_labels.get(tx.created_by, f"#{tx.created_by}")), cell_style),
                ]
            )
    else:
        tx_rows.append(["—", "Нет операций", "", "", "", ""])

    tx_tbl = Table(tx_rows, colWidths=[22 * mm, 18 * mm, 30 * mm, 24 * mm, 60 * mm, 28 * mm])
    tx_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#111827")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), bold_font),
                ("FONTNAME", (0, 1), (-1, -1), regular_font),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D1D5DB")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F9FAFB")]),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("PADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(tx_tbl)

    doc.build(story)
    return output_path
