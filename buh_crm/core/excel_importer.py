from __future__ import annotations

import csv
import html
import io
import re
import secrets
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

import openpyxl

from buh_crm.core.i18n import Lang, normalize_lang
from buh_crm.core.money import TWO_PLACES, format_money, normalize_currency, normalize_phone

SUPPORTED_EXCEL_EXTENSIONS = {".xlsx", ".xlsm", ".csv"}

_SUMMARY_SHEET_NAMES = {"сводка", "yakun", "summary", "итог", "итоги"}

_TOTAL_ROW_MARKERS = {
    "итого",
    "всего",
    "итог",
    "общий итог",
    "жами",
    "jami",
    "umumiy",
    "total",
    "subtotal",
    "grand total",
}

_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "date": ("дата", "sana", "сана", "date", "число", "день", "kun", "кун", "время"),
    "kind": ("тип", "turi", "тури", "вид", "kind", "type", "операция", "operatsiya", "приход/расход", "kirim/chiqim"),
    "income_amount": ("приход", "kirim", "кирим", "доход", "поступление", "income", "daromad", "даромад", "получено"),
    "expense_amount": ("расход", "chiqim", "чиқим", "чиким", "затраты", "expense", "xarajat", "харажат", "потрачено"),
    "amount": ("сумма", "summa", "суммаси", "amount", "миқдор", "miqdor", "размер"),
    "total_amount": (
        "всего",
        "сумма заказа",
        "итого",
        "jami",
        "жами",
        "total",
        "общая сумма",
        "стоимость",
        "цена",
        "narx",
        "нарх",
        "umumiy summa",
        "умумий сумма",
        "buyurtma summasi",
        "буюртма суммаси",
    ),
    "paid_amount": (
        "оплачено",
        "предоплата",
        "аванс",
        "внесено",
        "to'langan",
        "tolangan",
        "to‘langan",
        "тўланган",
        "туланган",
        "oldindan",
        "олдиндан",
        "paid",
        "avans",
    ),
    "remaining_amount": (
        "остаток",
        "долг",
        "к оплате",
        "осталось",
        "qoldiq",
        "қолдиқ",
        "колдик",
        "qarz",
        "қарз",
        "карз",
        "debt",
        "remaining",
        "balance",
    ),
    "currency": ("валюта", "valyuta", "currency", "вал", "val"),
    "source": ("источник", "способ", "оплата", "счёт", "счет", "manba", "манба", "usul", "усул", "source", "payment method", "касса"),
    "category": ("категория", "статья", "назначение", "причина", "kategoriya", "sabab", "сабаб", "category"),
    "client_name": (
        "клиент",
        "mijoz",
        "мижоз",
        "client",
        "заказчик",
        "контрагент",
        "покупатель",
        "имя",
        "ism",
        "исм",
        "фио",
        "f.i.o",
        "name",
        "customer",
    ),
    "title": (
        "заказ",
        "buyurtma",
        "буюртма",
        "услуга",
        "товар",
        "название",
        "наименование",
        "объект",
        "продукт",
        "mahsulot",
        "маҳсулот",
        "махсулот",
        "xizmat",
        "хизмат",
        "nomi",
        "номи",
        "title",
        "item",
        "order",
        "предмет",
    ),
    "comment": ("комментарий", "примечание", "описание", "заметка", "заметки", "izoh", "изоҳ", "изох", "comment", "notes", "note"),
    "due_date": ("срок", "дедлайн", "до", "дата оплаты", "muddat", "муддат", "due", "deadline", "due date"),
    "phone": ("телефон", "тел", "номер", "контакт", "контакты", "telefon", "tel", "raqam", "рақам", "ракам", "phone", "mobile"),
    "username": ("telegram", "tg", "тг", "username", "юзернейм", "ник"),
    "company_name": ("компания", "фирма", "организация", "kompaniya", "firma", "company"),
    "whatsapp_phone": ("whatsapp", "ватсап", "вацап", "wa"),
}

_INCOME_KEYWORDS = ("приход", "доход", "поступ", "оплат", "kirim", "daromad", "income", "in", "+")
_EXPENSE_KEYWORDS = ("расход", "затрат", "трат", "взял", "chiqim", "xarajat", "expense", "out", "-")


@dataclass(frozen=True)
class ParsedClientRow:
    name: str
    phone: str | None = None
    telegram_username: str | None = None
    whatsapp_phone: str | None = None
    company_name: str | None = None
    notes: str | None = None
    sheet: str = ""


@dataclass(frozen=True)
class ParsedDealRow:
    client_name: str
    title: str
    total_amount: Decimal
    paid_amount: Decimal
    currency: str
    due_date: str | None = None
    client_phone: str | None = None
    client_username: str | None = None
    source: str = "наличные"
    notes: str | None = None
    sheet: str = ""


@dataclass(frozen=True)
class ParsedTransactionRow:
    kind: str  # "income" | "expense"
    amount: Decimal
    currency: str
    source: str
    category: str
    tx_date: str | None = None
    client_name: str | None = None
    client_phone: str | None = None
    client_username: str | None = None
    comment: str | None = None
    sheet: str = ""


@dataclass
class ExcelParseResult:
    file_name: str
    sheets: list[str] = field(default_factory=list)
    clients: list[ParsedClientRow] = field(default_factory=list)
    deals: list[ParsedDealRow] = field(default_factory=list)
    transactions: list[ParsedTransactionRow] = field(default_factory=list)
    skipped_rows: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def total_items(self) -> int:
        return len(self.clients) + len(self.deals) + len(self.transactions)


@dataclass
class PendingExcelImport:
    token: str
    user_id: int
    parsed: ExcelParseResult
    lang: Lang = "ru"
    created_ts: float = field(default_factory=time.monotonic)


class ExcelImportStore:
    """In-memory pending Excel import store with per-user ownership and TTL."""

    def __init__(self, ttl_seconds: int = 1800) -> None:
        self._ttl_seconds = ttl_seconds
        self._items: dict[str, PendingExcelImport] = {}

    def _prune(self) -> None:
        now = time.monotonic()
        expired = [tok for tok, item in self._items.items() if now - item.created_ts > self._ttl_seconds]
        for tok in expired:
            self._items.pop(tok, None)

    def put(self, user_id: int, parsed: ExcelParseResult, lang: Lang = "ru") -> PendingExcelImport:
        self._prune()
        # Keep at most one active pending import per user to avoid clutter
        for tok, item in list(self._items.items()):
            if item.user_id == user_id:
                self._items.pop(tok, None)
        token = secrets.token_hex(4)
        pending = PendingExcelImport(token=token, user_id=user_id, parsed=parsed, lang=lang)
        self._items[token] = pending
        return pending

    def get(self, token: str, user_id: int) -> PendingExcelImport | None:
        self._prune()
        item = self._items.get(token)
        if item is None or item.user_id != user_id:
            return None
        return item

    def pop(self, token: str, user_id: int) -> PendingExcelImport | None:
        item = self.get(token, user_id)
        if item is not None:
            self._items.pop(token, None)
        return item


def _clean_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    return re.sub(r"\s+", " ", str(val)).strip()


def _normalize_header_cell(val: Any) -> str:
    text = _clean_str(val).lower()
    text = text.replace("ё", "е").replace("‘", "'").replace("’", "'")
    text = re.sub(r"[()#:.,]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _match_header_field(header_norm: str) -> str | None:
    if not header_norm:
        return None
    # Exact match first
    for field_name, aliases in _HEADER_ALIASES.items():
        if header_norm in aliases:
            return field_name
    # Substring match (preferring longer aliases to avoid false hits)
    best_field: str | None = None
    best_len = 0
    for field_name, aliases in _HEADER_ALIASES.items():
        for alias in aliases:
            if len(alias) >= 3 and alias in header_norm and len(alias) > best_len:
                best_field = field_name
                best_len = len(alias)
    return best_field


def _parse_money_cell(val: Any, fallback_currency: str | None = None) -> tuple[Decimal | None, str | None, bool]:
    """Parse a spreadsheet cell into (abs_decimal, detected_currency, is_negative)."""
    if val is None or isinstance(val, bool):
        return None, fallback_currency, False

    if isinstance(val, (int, float, Decimal)):
        if isinstance(val, float):
            raw_str = f"{val:.6f}".rstrip("0").rstrip(".") or "0"
            dec = Decimal(raw_str)
        elif isinstance(val, int):
            dec = Decimal(val)
        else:
            dec = val
        if not dec.is_finite():
            return None, fallback_currency, False
        is_neg = dec < 0
        return abs(dec).quantize(TWO_PLACES, rounding=ROUND_HALF_UP), fallback_currency, is_neg

    s = _clean_str(val)
    if not s or s in ("-", "—", "–", "н/д", "n/a", "null", "none"):
        return None, fallback_currency, False

    detected_curr = fallback_currency
    lower_s = s.lower()
    multiplier = Decimal("1")

    if re.search(r"(?:^|\d|\s)(ming|тыс\.?|тысяч|k|к)(?:\b|$)", lower_s):
        multiplier = Decimal("1000")
    elif re.search(r"(?:^|\d|\s)(mln|млн\.?)(?:\b|$)", lower_s):
        multiplier = Decimal("1000000")

    if "$" in s or "usd" in lower_s or "долл" in lower_s or "бакс" in lower_s:
        detected_curr = "USD"
    elif "€" in s or "eur" in lower_s or "евро" in lower_s:
        detected_curr = "EUR"
    elif "₽" in s or "rub" in lower_s or "руб" in lower_s:
        detected_curr = "RUB"
    elif "uzs" in lower_s or "сум" in lower_s or "so'm" in lower_s or "som" in lower_s or "сўм" in lower_s:
        detected_curr = "UZS"

    is_neg = s.lstrip().startswith("-") or (s.startswith("(") and s.endswith(")"))

    # Extract numeric sequence (handles 1 200 000,50 or 1,200.50 or 1000)
    num_match = re.search(r"[+-]?\d[\d\s\u00a0_.,]*", s)
    if not num_match:
        return None, detected_curr, False
    num_raw = num_match.group(0).strip().lstrip("+-")
    num_raw = num_raw.replace(" ", "").replace("\u00a0", "").replace("_", "")

    # Disambiguate thousands vs decimal separator
    if "," in num_raw and "." in num_raw:
        if num_raw.rfind(",") > num_raw.rfind("."):
            num_raw = num_raw.replace(".", "").replace(",", ".")
        else:
            num_raw = num_raw.replace(",", "")
    elif "," in num_raw:
        parts = num_raw.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            num_raw = num_raw.replace(",", ".")
        else:
            num_raw = num_raw.replace(",", "")
    elif num_raw.count(".") > 1:
        num_raw = num_raw.replace(".", "")

    try:
        dec = (Decimal(num_raw) * multiplier).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None, detected_curr, False
    if not dec.is_finite():
        return None, detected_curr, False
    return abs(dec), detected_curr, is_neg


def _parse_date_cell(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    s = _clean_str(val)
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%m-%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(s[:10], fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    m = re.search(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        return m.group(1)
    m2 = re.search(r"(\d{2})[./](\d{2})[./](\d{4})", s)
    if m2:
        return f"{m2.group(3)}-{m2.group(2)}-{m2.group(1)}"
    return None


def _unpack_person_label(raw: str) -> tuple[str, str | None, str | None]:
    """Extract (name, phone, username) from formatted labels like 'Алишер (+998901234567, @alisher)'."""
    cleaned = _clean_str(raw)
    if not cleaned:
        return "", None, None
    phone: str | None = None
    username: str | None = None

    paren = re.search(r"\(([^)]+)\)\s*$", cleaned)
    if paren:
        inside = paren.group(1)
        name_part = cleaned[: paren.start()].strip()
        user_m = re.search(r"@([A-Za-z0-9_]{3,})", inside)
        if user_m:
            username = user_m.group(1)
        phone_m = re.search(r"(\+?\d[\d\s\-]{6,}\d)", inside)
        if phone_m:
            phone = normalize_phone(phone_m.group(1))
        if name_part:
            return name_part, phone, username

    return cleaned, phone, username


def _is_total_row(row_vals: list[Any]) -> bool:
    for cell in row_vals[:3]:
        norm = _normalize_header_cell(cell)
        if norm in _TOTAL_ROW_MARKERS:
            return True
    return False


def _detect_header_row(rows: list[list[Any]]) -> tuple[int, dict[str, int]] | None:
    best_idx = -1
    best_map: dict[str, int] = {}
    for idx, row in enumerate(rows[:15]):
        mapping: dict[str, int] = {}
        for col_idx, cell in enumerate(row):
            norm = _normalize_header_cell(cell)
            field_name = _match_header_field(norm)
            if field_name and field_name not in mapping:
                mapping[field_name] = col_idx
        if len(mapping) > len(best_map):
            best_idx = idx
            best_map = mapping
    if len(best_map) < 2:
        return None
    return best_idx, best_map


def _classify_sheet(sheet_name: str, col_map: dict[str, int]) -> str:
    """Return 'deals', 'transactions', 'clients', or 'skip'."""
    sname = _normalize_header_cell(sheet_name)
    cols = set(col_map.keys())

    # Explicitly skip pure summary sheets (e.g. Сводка / Yakun with Валюта/Приход/Расход/Итог)
    if sname in _SUMMARY_SHEET_NAMES and not (cols & {"client_name", "title", "date", "category"}):
        return "skip"

    has_deal_cols = bool(cols & {"total_amount", "paid_amount", "remaining_amount", "due_date", "title"})
    has_tx_cols = bool(cols & {"kind", "income_amount", "expense_amount", "category"})

    # Sheet name hints when ambiguous
    if any(k in sname for k in ("долг", "заказ", "qarz", "buyurtma", "deal", "order")):
        if cols & {"client_name", "title", "total_amount", "amount", "remaining_amount", "paid_amount"}:
            return "deals"
    if any(k in sname for k in ("операц", "касс", "приход", "расход", "operatsiy", "kirim", "chiqim", "transact", "cash")):
        if cols & {"amount", "income_amount", "expense_amount", "total_amount"}:
            return "transactions"

    # Column-based classification
    if has_deal_cols and not has_tx_cols and (cols & {"client_name", "title"}):
        return "deals"
    if (cols & {"paid_amount", "remaining_amount"}) and (cols & {"client_name", "title"}):
        return "deals"
    if has_tx_cols and (cols & {"amount", "income_amount", "expense_amount", "total_amount"}):
        return "transactions"
    if "amount" in cols and ("date" in cols or "source" in cols or "comment" in cols):
        return "transactions"
    if "client_name" in cols and (cols & {"phone", "username", "company_name", "whatsapp_phone"}):
        return "clients"
    if "total_amount" in cols and "client_name" in cols:
        return "deals"
    return "skip"


def _cell(row: list[Any], col_map: dict[str, int], key: str) -> Any:
    idx = col_map.get(key)
    if idx is None or idx >= len(row):
        return None
    return row[idx]


def _parse_sheet_rows(
    sheet_name: str,
    rows: list[list[Any]],
    default_currency: str,
    result: ExcelParseResult,
) -> None:
    detected = _detect_header_row(rows)
    if detected is None:
        return
    header_idx, col_map = detected
    sheet_kind = _classify_sheet(sheet_name, col_map)
    if sheet_kind == "skip":
        return

    data_rows = rows[header_idx + 1 :]
    for row in data_rows:
        if not any(_clean_str(c) for c in row):
            continue
        if _is_total_row(row):
            continue

        row_curr_raw = _clean_str(_cell(row, col_map, "currency"))
        row_curr = normalize_currency(row_curr_raw, default_currency) if row_curr_raw else default_currency

        if sheet_kind == "deals":
            raw_client = _clean_str(_cell(row, col_map, "client_name"))
            c_name, label_phone, label_user = _unpack_person_label(raw_client)
            title = _clean_str(_cell(row, col_map, "title"))
            if not c_name and not title:
                result.skipped_rows += 1
                continue
            if not c_name:
                c_name = title
            if not title:
                title = _clean_str(_cell(row, col_map, "comment")) or "Заказ"

            total_val, curr_t, _ = _parse_money_cell(
                _cell(row, col_map, "total_amount") or _cell(row, col_map, "amount"),
                row_curr,
            )
            paid_val, curr_p, _ = _parse_money_cell(_cell(row, col_map, "paid_amount"), curr_t or row_curr)
            rem_val, curr_r, _ = _parse_money_cell(_cell(row, col_map, "remaining_amount"), curr_t or curr_p or row_curr)

            currency = normalize_currency(curr_t or curr_p or curr_r or row_curr, default_currency)

            if total_val is None or total_val <= Decimal("0.00"):
                if paid_val is not None and rem_val is not None and (paid_val + rem_val) > Decimal("0.00"):
                    total_val = paid_val + rem_val
                elif rem_val is not None and rem_val > Decimal("0.00"):
                    total_val = rem_val
                    paid_val = paid_val or Decimal("0.00")
                else:
                    result.skipped_rows += 1
                    continue

            if paid_val is None:
                if rem_val is not None and rem_val <= total_val:
                    paid_val = (total_val - rem_val).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
                else:
                    paid_val = Decimal("0.00")
            if paid_val > total_val:
                paid_val = total_val

            phone = normalize_phone(_clean_str(_cell(row, col_map, "phone"))) or label_phone
            raw_user = _clean_str(_cell(row, col_map, "username")).lstrip("@") or label_user
            due_date = _parse_date_cell(_cell(row, col_map, "due_date"))
            source = _clean_str(_cell(row, col_map, "source")) or "наличные"
            notes = _clean_str(_cell(row, col_map, "comment")) or None

            result.deals.append(
                ParsedDealRow(
                    client_name=c_name,
                    title=title,
                    total_amount=total_val,
                    paid_amount=paid_val,
                    currency=currency,
                    due_date=due_date,
                    client_phone=phone,
                    client_username=raw_user,
                    source=source,
                    notes=notes,
                    sheet=sheet_name,
                )
            )

        elif sheet_kind == "transactions":
            tx_date = _parse_date_cell(_cell(row, col_map, "date"))
            source = _clean_str(_cell(row, col_map, "source")) or "наличные"
            category = _clean_str(_cell(row, col_map, "category"))
            comment = _clean_str(_cell(row, col_map, "comment")) or None
            raw_client = _clean_str(_cell(row, col_map, "client_name"))
            c_name, label_phone, label_user = _unpack_person_label(raw_client)
            phone = normalize_phone(_clean_str(_cell(row, col_map, "phone"))) or label_phone
            username = _clean_str(_cell(row, col_map, "username")).lstrip("@") or label_user

            inc_val, inc_curr, _ = _parse_money_cell(_cell(row, col_map, "income_amount"), row_curr)
            exp_val, exp_curr, _ = _parse_money_cell(_cell(row, col_map, "expense_amount"), row_curr)

            if "income_amount" in col_map or "expense_amount" in col_map:
                added_any = False
                if inc_val is not None and inc_val > Decimal("0.00"):
                    result.transactions.append(
                        ParsedTransactionRow(
                            kind="income",
                            amount=inc_val,
                            currency=normalize_currency(inc_curr or row_curr, default_currency),
                            source=source,
                            category=category or "оплата",
                            tx_date=tx_date,
                            client_name=c_name or None,
                            client_phone=phone,
                            client_username=username,
                            comment=comment,
                            sheet=sheet_name,
                        )
                    )
                    added_any = True
                if exp_val is not None and exp_val > Decimal("0.00"):
                    result.transactions.append(
                        ParsedTransactionRow(
                            kind="expense",
                            amount=exp_val,
                            currency=normalize_currency(exp_curr or row_curr, default_currency),
                            source=source,
                            category=category or "расход",
                            tx_date=tx_date,
                            client_name=c_name or None,
                            client_phone=phone,
                            client_username=username,
                            comment=comment,
                            sheet=sheet_name,
                        )
                    )
                    added_any = True
                if not added_any:
                    result.skipped_rows += 1
                continue

            amt_raw = _cell(row, col_map, "amount")
            if amt_raw is None:
                amt_raw = _cell(row, col_map, "total_amount")
            amt_val, amt_curr, is_neg = _parse_money_cell(amt_raw, row_curr)
            if amt_val is None or amt_val <= Decimal("0.00"):
                result.skipped_rows += 1
                continue

            kind_raw = _clean_str(_cell(row, col_map, "kind")).lower()
            if any(k in kind_raw for k in _EXPENSE_KEYWORDS):
                kind = "expense"
            elif any(k in kind_raw for k in _INCOME_KEYWORDS):
                kind = "income"
            elif is_neg:
                kind = "expense"
            else:
                kind = "income"

            result.transactions.append(
                ParsedTransactionRow(
                    kind=kind,
                    amount=amt_val,
                    currency=normalize_currency(amt_curr or row_curr, default_currency),
                    source=source,
                    category=category or ("оплата" if kind == "income" else "расход"),
                    tx_date=tx_date,
                    client_name=c_name or None,
                    client_phone=phone,
                    client_username=username,
                    comment=comment,
                    sheet=sheet_name,
                )
            )

        elif sheet_kind == "clients":
            raw_client = _clean_str(_cell(row, col_map, "client_name"))
            c_name, label_phone, label_user = _unpack_person_label(raw_client)
            if not c_name:
                result.skipped_rows += 1
                continue
            phone = normalize_phone(_clean_str(_cell(row, col_map, "phone"))) or label_phone
            username = _clean_str(_cell(row, col_map, "username")).lstrip("@") or label_user
            wa_phone = normalize_phone(_clean_str(_cell(row, col_map, "whatsapp_phone")))
            company_name = _clean_str(_cell(row, col_map, "company_name")) or None
            notes = _clean_str(_cell(row, col_map, "comment")) or None
            result.clients.append(
                ParsedClientRow(
                    name=c_name,
                    phone=phone,
                    telegram_username=username,
                    whatsapp_phone=wa_phone,
                    company_name=company_name,
                    notes=notes,
                    sheet=sheet_name,
                )
            )


def _read_csv_rows(path: Path) -> list[list[Any]]:
    raw_bytes = path.read_bytes()
    text: str | None = None
    for enc in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw_bytes.decode("utf-8", errors="replace")

    sample = text[:4096]
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        delimiter = dialect.delimiter
    except csv.Error:
        if sample.count(";") > sample.count(","):
            delimiter = ";"

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    return [list(r) for r in reader]


def parse_excel_file(path: Path, default_currency: str = "UZS") -> ExcelParseResult:
    """Inspect an .xlsx/.xlsm/.csv file and extract clients, deals/orders, and transactions."""
    ext = path.suffix.lower()
    result = ExcelParseResult(file_name=path.name)

    if ext == ".csv":
        rows = _read_csv_rows(path)
        result.sheets.append(path.stem or "CSV")
        _parse_sheet_rows(result.sheets[0], rows, default_currency, result)
        return result

    if ext not in (".xlsx", ".xlsm"):
        raise ValueError(f"Формат {ext or 'файла'} не поддерживается. Отправьте .xlsx или .csv.")

    wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
    try:
        for sheet_name in wb.sheetnames:
            result.sheets.append(sheet_name)
            ws = wb[sheet_name]
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
            _parse_sheet_rows(sheet_name, rows, default_currency, result)
    finally:
        wb.close()
    return result


def format_excel_preview(parsed: ExcelParseResult, lang: str = "ru") -> str:
    is_uz = normalize_lang(lang) == "uz"
    fname_esc = html.escape(parsed.file_name)
    sheets_str = html.escape(", ".join(parsed.sheets) if parsed.sheets else "—")

    if parsed.total_items == 0:
        if is_uz:
            return (
                f"📊 Fayl o'rganildi: <b>{fname_esc}</b>\n"
                f"Varoqlar: {sheets_str}\n\n"
                "⚠️ CRM uchun tanilgan qatorlar topilmadi.\n"
                "Jadval ustunlarida masalan <code>Mijoz</code>, <code>Buyurtma</code>, <code>Jami</code> / <code>Summa</code>, "
                "<code>Kirim</code> / <code>Chiqim</code> kabi sarlavhalar bo'lishi kerak."
            )
        return (
            f"📊 Файл изучен: <b>{fname_esc}</b>\n"
            f"Листы: {sheets_str}\n\n"
            "⚠️ Не нашёл распознанных строк для импорта в CRM.\n"
            "Проверьте, чтобы в таблице были понятные заголовки столбцов: например, "
            "<code>Клиент</code>, <code>Заказ</code>, <code>Сумма</code>/<code>Всего</code>, "
            "<code>Оплачено</code>, <code>Приход</code>/<code>Расход</code>, <code>Телефон</code>."
        )

    lines: list[str] = []
    if is_uz:
        lines.append(f"📊 <b>Excel fayli o'rganildi:</b> {fname_esc}")
        lines.append(f"📑 Varoqlar: {sheets_str}")
    else:
        lines.append(f"📊 <b>Изучил Excel-файл:</b> {fname_esc}")
        lines.append(f"📑 Листы: {sheets_str}")

    if parsed.deals:
        deal_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
        deal_debts: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
        for d in parsed.deals:
            deal_totals[d.currency] += d.total_amount
            deal_debts[d.currency] += max(Decimal("0.00"), d.total_amount - d.paid_amount)
        tot_s = ", ".join(format_money(v, c) for c, v in sorted(deal_totals.items()))
        debt_s = ", ".join(format_money(v, c) for c, v in sorted(deal_debts.items()) if v > 0)
        if is_uz:
            lines.append(f"\n📦 <b>Buyurtmalar / qarzlar:</b> {len(parsed.deals)} ta (jami: {tot_s})")
            if debt_s:
                lines.append(f"   • Qoldiq qarz: {debt_s}")
        else:
            lines.append(f"\n📦 <b>Заказы / долги:</b> {len(parsed.deals)} шт. (всего: {tot_s})")
            if debt_s:
                lines.append(f"   • Остаток долга: {debt_s}")
        for d in parsed.deals[:5]:
            rem = max(Decimal("0.00"), d.total_amount - d.paid_amount)
            lines.append(
                f"   • {html.escape(d.client_name)} — «{html.escape(d.title)}»: {format_money(d.total_amount, d.currency)}"
                + (
                    f" ({'qoldiq' if is_uz else 'долг'} {format_money(rem, d.currency)})"
                    if rem > 0
                    else (" (to'langan)" if is_uz else " (оплачен)")
                )
            )
        if len(parsed.deals) > 5:
            lines.append(f"   … {'va yana' if is_uz else 'и ещё'} {len(parsed.deals) - 5}")

    if parsed.transactions:
        inc_tot: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
        exp_tot: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
        for tx in parsed.transactions:
            if tx.kind == "income":
                inc_tot[tx.currency] += tx.amount
            else:
                exp_tot[tx.currency] += tx.amount
        if is_uz:
            lines.append(f"\n💸 <b>Operatsiyalar:</b> {len(parsed.transactions)} ta")
            if inc_tot:
                lines.append("   • Kirim: " + ", ".join(format_money(v, c) for c, v in sorted(inc_tot.items())))
            if exp_tot:
                lines.append("   • Chiqim: " + ", ".join(format_money(v, c) for c, v in sorted(exp_tot.items())))
        else:
            lines.append(f"\n💸 <b>Операции:</b> {len(parsed.transactions)} шт.")
            if inc_tot:
                lines.append("   • Приход: " + ", ".join(format_money(v, c) for c, v in sorted(inc_tot.items())))
            if exp_tot:
                lines.append("   • Расход: " + ", ".join(format_money(v, c) for c, v in sorted(exp_tot.items())))

    if parsed.clients:
        if is_uz:
            lines.append(f"\n👥 <b>Mijozlar:</b> {len(parsed.clients)} ta")
        else:
            lines.append(f"\n👥 <b>Клиенты:</b> {len(parsed.clients)} шт.")
        for c in parsed.clients[:5]:
            extra = f" ({html.escape(c.phone)})" if c.phone else ""
            lines.append(f"   • {html.escape(c.name)}{extra}")
        if len(parsed.clients) > 5:
            lines.append(f"   … {'va yana' if is_uz else 'и ещё'} {len(parsed.clients) - 5}")

    if parsed.skipped_rows > 0:
        lines.append(
            f"\nℹ️ O'tkazib yuborilgan bo'sh/noto'g'ri qatorlar: {parsed.skipped_rows}"
            if is_uz
            else f"\nℹ️ Пропущено пустых/неполных строк: {parsed.skipped_rows}"
        )

    lines.append(
        "\n👇 CRM bazasiga yuklash uchun tugmani bosing:"
        if is_uz
        else "\n👇 Нажмите кнопку ниже, чтобы загрузить данные в CRM:"
    )
    return "\n".join(lines)
