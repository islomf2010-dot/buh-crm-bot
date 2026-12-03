from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from buh_crm.core.disambiguation import format_person_label
from buh_crm.core.i18n import normalize_lang
from buh_crm.core.models import Client, Deal, Member, Transaction
from buh_crm.core.money import format_money
from buh_crm.db.repository import Repository

ReportScope = Literal["general", "personal", "client_statement"]


@dataclass(frozen=True)
class FinanceReportData:
    scope: ReportScope
    title: str
    company_name: str
    period_label: str
    income_by_currency: dict[str, Decimal]
    expense_by_currency: dict[str, Decimal]
    net_by_currency: dict[str, Decimal]
    income_by_source: dict[tuple[str, str], Decimal]
    transactions: list[Transaction]
    open_deals: list[Deal]
    client_labels: dict[int, str]
    member_labels: dict[int, str]


def _build_labels(clients: list[Client], members: list[Member]) -> tuple[dict[int, str], dict[int, str]]:
    client_counts = Counter(c.normalized_name for c in clients)
    member_counts = Counter(m.normalized_name for m in members if m.is_active)

    client_labels = {
        c.id: format_person_label(
            c.name, c.phone, c.telegram_username, has_duplicate=client_counts[c.normalized_name] > 1
        )
        for c in clients
    }
    member_labels = {
        m.telegram_id: format_person_label(
            m.full_name, m.phone, m.username, has_duplicate=member_counts[m.normalized_name] > 1
        )
        for m in members
    }
    return client_labels, member_labels


def build_finance_report(
    repo: Repository,
    *,
    scope: ReportScope,
    period_label: str,
    month: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    user_id: int | None = None,
    client_id: int | None = None,
    company_id: int | None = None,
    lang: str = "ru",
) -> FinanceReportData:
    is_uz = normalize_lang(lang) == "uz"
    if company_id is None and user_id is not None:
        m = repo.get_member(user_id)
        if m is not None:
            company_id = m.company_id
    company = repo.get_company(company_id=company_id)
    company_name = company.name if company else ("Kompaniya" if is_uz else "Компания")
    clients = repo.list_clients(company_id=company_id)
    members = repo.list_members(active_only=False, company_id=company_id)
    client_labels, member_labels = _build_labels(clients, members)

    if scope == "personal":
        if user_id is None:
            raise ValueError("user_id обязателен для персонального отчёта.")
        txs = repo.list_transactions(
            month=month, date_from=date_from, date_to=date_to, created_by=user_id, company_id=company_id
        )
        open_deals = repo.list_deals(reported_by=user_id, only_open=True, company_id=company_id)
        owner_label = member_labels.get(user_id, f"User#{user_id}")
        title = (
            f"Shaxsiy hisobot (shaxsiy kabinet): {owner_label}"
            if is_uz
            else f"Персональный отчёт (личный кабинет): {owner_label}"
        )
    elif scope == "client_statement":
        if client_id is None:
            raise ValueError("client_id обязателен для сверки клиента.")
        txs = repo.list_transactions(
            month=month, date_from=date_from, date_to=date_to, client_id=client_id, company_id=company_id
        )
        open_deals = repo.list_deals(client_id=client_id, only_open=True, company_id=company_id)
        c_label = client_labels.get(client_id, f"#{client_id}")
        title = (
            f"Mijoz bo'yicha solishtirma hisobot: {c_label}"
            if is_uz
            else f"Акт сверки по клиенту: {c_label}"
        )
    else:
        txs = repo.list_transactions(month=month, date_from=date_from, date_to=date_to, company_id=company_id)
        open_deals = repo.list_deals(only_open=True, company_id=company_id)
        title = (
            "Umumiy moliyaviy hisobot"
            if is_uz
            else "Общий финансовый отчёт компании"
        )

    income_by_currency: dict[str, Decimal] = {}
    expense_by_currency: dict[str, Decimal] = {}
    income_by_source: dict[tuple[str, str], Decimal] = {}

    for tx in txs:
        if tx.kind == "income":
            income_by_currency[tx.currency] = income_by_currency.get(tx.currency, Decimal("0.00")) + tx.amount
            src_key = (tx.currency, tx.source)
            income_by_source[src_key] = income_by_source.get(src_key, Decimal("0.00")) + tx.amount
        else:
            expense_by_currency[tx.currency] = expense_by_currency.get(tx.currency, Decimal("0.00")) + tx.amount

    all_currencies = sorted(set(income_by_currency) | set(expense_by_currency))
    net_by_currency = {
        curr: income_by_currency.get(curr, Decimal("0.00")) - expense_by_currency.get(curr, Decimal("0.00"))
        for curr in all_currencies
    }

    return FinanceReportData(
        scope=scope,
        title=title,
        company_name=company_name,
        period_label=period_label,
        income_by_currency=income_by_currency,
        expense_by_currency=expense_by_currency,
        net_by_currency=net_by_currency,
        income_by_source=income_by_source,
        transactions=txs,
        open_deals=open_deals,
        client_labels=client_labels,
        member_labels=member_labels,
    )


def format_finance_report_text(report: FinanceReportData, lang: str = "ru") -> str:
    is_uz = normalize_lang(lang) == "uz"
    period_word = "Davr" if is_uz else "Период"
    lines = [
        f"📊 {report.title}",
        f"🏢 {report.company_name} | {period_word}: {report.period_label}",
        "",
    ]

    all_currencies = sorted(set(report.income_by_currency) | set(report.expense_by_currency))
    if not all_currencies:
        lines.append("Tanlangan davrda operatsiyalar yo'q." if is_uz else "За выбранный период операций нет.")
    else:
        lines.append("💵 Valyutalar bo'yicha yakun:" if is_uz else "💵 Сводка по валютам:")
        for curr in all_currencies:
            inc = report.income_by_currency.get(curr, Decimal("0.00"))
            exp = report.expense_by_currency.get(curr, Decimal("0.00"))
            net = report.net_by_currency.get(curr, Decimal("0.00"))
            if is_uz:
                lines.append(
                    f"• {curr}: kirim +{format_money(inc, curr)} | chiqim -{format_money(exp, curr)} | qoldiq {format_money(net, curr)}"
                )
            else:
                lines.append(
                    f"• {curr}: приход +{format_money(inc, curr)} | расход -{format_money(exp, curr)} | итог {format_money(net, curr)}"
                )

    if report.income_by_source:
        lines.append("")
        lines.append("🏦 Manbalar bo'yicha tushumlar:" if is_uz else "🏦 Поступления по источникам:")
        for (curr, src), total in sorted(report.income_by_source.items()):
            lines.append(f"• {src}: {format_money(total, curr)}")

    if report.open_deals:
        lines.append("")
        lines.append(
            f"⏳ Ochiq qarzlar ({len(report.open_deals)}):"
            if is_uz
            else f"⏳ Открытые долги ({len(report.open_deals)}):"
        )
        for d in report.open_deals[:10]:
            c_label = report.client_labels.get(d.client_id, f"#{d.client_id}")
            m_label = report.member_labels.get(d.reported_by, f"#{d.reported_by}")
            if is_uz:
                lines.append(
                    f"• #{d.id} {c_label} — «{d.title}»: qoldiq {format_money(d.remaining_amount, d.currency)} "
                    f"(to'langan {format_money(d.paid_amount, d.currency)} / {format_money(d.total_amount, d.currency)}, mas'ul: {m_label})"
                )
            else:
                lines.append(
                    f"• #{d.id} {c_label} — «{d.title}»: остаток {format_money(d.remaining_amount, d.currency)} "
                    f"(оплачено {format_money(d.paid_amount, d.currency)} / {format_money(d.total_amount, d.currency)}, ведёт: {m_label})"
                )

    if report.transactions:
        lines.append("")
        lines.append(
            f"🧾 So'nggi operatsiyalar (jami {len(report.transactions)}):"
            if is_uz
            else f"🧾 Последние операции (всего {len(report.transactions)}):"
        )
        for tx in report.transactions[:10]:
            sign = "+" if tx.kind == "income" else "-"
            c_part = f" | {report.client_labels.get(tx.client_id, '')}" if tx.client_id else ""
            lines.append(
                f"• #{tx.id} {tx.tx_date} | {sign}{format_money(tx.amount, tx.currency)} "
                f"({tx.source}, {tx.category}){c_part}"
            )

    return "\n".join(lines)
