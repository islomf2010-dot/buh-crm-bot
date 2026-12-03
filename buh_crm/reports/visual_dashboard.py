from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from buh_crm.core.i18n import normalize_lang
from buh_crm.core.models import Client, Deal
from buh_crm.core.money import format_money
from buh_crm.reports.finance_report import FinanceReportData

# Fintech Dark-Slate Palette (Stripe / Linear inspired)
BG_CANVAS = (11, 17, 32)       # #0B1120
BG_CARD = (17, 24, 39)         # #111827
BG_CARD_ALT = (23, 33, 52)     # #172134
BORDER_CARD = (31, 41, 55)     # #1F2937
BORDER_SUBTLE = (42, 54, 74)   # #2A364A
TEXT_PRIMARY = (248, 250, 252) # #F8FAFC
TEXT_MUTED = (148, 163, 184)   # #94A3B8
TEXT_DIM = (100, 116, 139)     # #64748B

ACCENT_EMERALD = (16, 185, 129)  # #10B981
ACCENT_ROSE = (244, 63, 94)      # #F43F5E
ACCENT_CYAN = (56, 189, 248)     # #38BDF8
ACCENT_AMBER = (245, 158, 11)    # #F59E0B
ACCENT_INDIGO = (129, 140, 248)  # #818CF8
ACCENT_PURPLE = (192, 132, 252)  # #C084FC
ACCENT_TEAL = (45, 212, 191)     # #2DD4BF

DONUT_PALETTE = [
    ACCENT_EMERALD,
    ACCENT_CYAN,
    ACCENT_INDIGO,
    ACCENT_AMBER,
    ACCENT_PURPLE,
    ACCENT_ROSE,
    ACCENT_TEAL,
]


def _resolve_ttf_paths(font_dir: str | None = None) -> tuple[str | None, str | None]:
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
    for reg, bold in candidates:
        if reg.is_file():
            return str(reg), str(bold if bold.is_file() else reg)
    return None, None


def _load_font(path: str | None, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if path:
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            pass
    return ImageFont.load_default()


def _truncate(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> str:
    if draw.textlength(text, font=font) <= max_width:
        return text
    out = text
    while len(out) > 1 and draw.textlength(out + "…", font=font) > max_width:
        out = out[:-1]
    return out.rstrip() + "…"


def _compact_num(val: Decimal) -> str:
    abs_v = abs(val)
    sign = "-" if val < 0 else ""
    if abs_v >= Decimal("1000000000"):
        return f"{sign}{abs_v / Decimal('1000000000'):.1f}B"
    if abs_v >= Decimal("1000000"):
        return f"{sign}{abs_v / Decimal('1000000'):.1f}M"
    if abs_v >= Decimal("10000"):
        return f"{sign}{abs_v / Decimal('1000'):.0f}K"
    if abs_v >= Decimal("1000"):
        return f"{sign}{abs_v / Decimal('1000'):.1f}K"
    if abs_v == abs_v.to_integral_value():
        return f"{sign}{int(abs_v)}"
    return f"{sign}{abs_v:.1f}"


def _draw_top_gradient_bar(img: Image.Image, height: int = 6) -> None:
    w = img.width
    px = img.load()
    if px is None:
        return
    for x in range(w):
        t = x / max(1, w - 1)
        # Emerald -> Cyan -> Indigo
        if t < 0.5:
            u = t * 2.0
            r = int(ACCENT_EMERALD[0] * (1 - u) + ACCENT_CYAN[0] * u)
            g = int(ACCENT_EMERALD[1] * (1 - u) + ACCENT_CYAN[1] * u)
            b = int(ACCENT_EMERALD[2] * (1 - u) + ACCENT_CYAN[2] * u)
        else:
            u = (t - 0.5) * 2.0
            r = int(ACCENT_CYAN[0] * (1 - u) + ACCENT_INDIGO[0] * u)
            g = int(ACCENT_CYAN[1] * (1 - u) + ACCENT_INDIGO[1] * u)
            b = int(ACCENT_CYAN[2] * (1 - u) + ACCENT_INDIGO[2] * u)
        for y in range(height):
            px[x, y] = (r, g, b)


def _draw_card(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    *,
    fill: tuple[int, int, int] = BG_CARD,
    outline: tuple[int, int, int] = BORDER_CARD,
    radius: int = 18,
) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=2)


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font: Any,
    *,
    bg: tuple[int, int, int],
    fg: tuple[int, int, int],
    pad_x: int = 16,
    pad_y: int = 7,
) -> int:
    tw = int(draw.textlength(text, font=font))
    bbox = font.getbbox(text)
    th = bbox[3] - bbox[1]
    w = tw + pad_x * 2
    h = th + pad_y * 2
    draw.rounded_rectangle((x, y, x + w, y + h), radius=h // 2, fill=bg)
    draw.text((x + pad_x, y + pad_y - bbox[1]), text, font=font, fill=fg)
    return w


def _render_donut_supersampled(
    size: int,
    slices: list[tuple[str, Decimal, tuple[int, int, int]]],
    bg: tuple[int, int, int] = BG_CARD,
    ring_ratio: float = 0.28,
) -> Image.Image:
    """Render a razor-sharp 3x supersampled donut ring."""
    scale = 3
    s = size * scale
    canvas = Image.new("RGB", (s, s), bg)
    d = ImageDraw.Draw(canvas)
    pad = 8 * scale
    box = (pad, pad, s - pad, s - pad)

    total = sum((v for _, v, _ in slices), Decimal("0.00"))
    if total <= 0:
        d.ellipse(box, fill=BG_CARD_ALT, outline=BORDER_SUBTLE, width=3 * scale)
    else:
        angle = -90.0
        for _, val, color in slices:
            sweep = float(val / total) * 360.0
            if sweep <= 0.1:
                continue
            d.pieslice(box, start=angle, end=angle + sweep, fill=color)
            angle += sweep
        # Subtle dark separators between slices when > 1 slice
        if len([1 for _, v, _ in slices if v > 0]) > 1:
            import math

            cx, cy = s / 2.0, s / 2.0
            rad = (s - 2 * pad) / 2.0
            angle = -90.0
            for _, val, _ in slices:
                rad_a = math.radians(angle)
                d.line(
                    (cx, cy, cx + rad * math.cos(rad_a), cy + rad * math.sin(rad_a)),
                    fill=bg,
                    width=3 * scale,
                )
                angle += float(val / total) * 360.0

    # Inner cutout hole
    inner_pad = int(pad + (s - 2 * pad) * ring_ratio)
    d.ellipse((inner_pad, inner_pad, s - inner_pad, s - inner_pad), fill=bg)
    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def _pick_primary_currency(report: FinanceReportData) -> str:
    totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    for c, v in report.income_by_currency.items():
        totals[c] += abs(v)
    for c, v in report.expense_by_currency.items():
        totals[c] += abs(v)
    for d in report.open_deals:
        totals[d.currency] += d.remaining_amount
    if not totals:
        return "UZS"
    return max(totals.items(), key=lambda kv: (kv[1], kv[0]))[0]


def render_finance_dashboard_png(
    report: FinanceReportData,
    output_path: Path,
    *,
    font_dir: str | None = None,
    lang: str = "ru",
    currency: str | None = None,
) -> Path:
    """Render a sleek executive dark-mode financial dashboard PNG (1400x920)."""
    is_uz = normalize_lang(lang) == "uz"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    reg_path, bold_path = _resolve_ttf_paths(font_dir)

    f_title = _load_font(bold_path, 34)
    f_sub = _load_font(reg_path, 19)
    f_pill = _load_font(bold_path, 16)
    f_card_lbl = _load_font(reg_path, 17)
    f_kpi = _load_font(bold_path, 34)
    f_kpi_sub = _load_font(reg_path, 15)
    f_sec = _load_font(bold_path, 21)
    f_axis = _load_font(reg_path, 14)
    f_leg = _load_font(reg_path, 16)
    f_leg_b = _load_font(bold_path, 16)
    f_center = _load_font(bold_path, 22)
    f_center_sub = _load_font(reg_path, 13)
    f_foot = _load_font(reg_path, 14)

    W, H = 1400, 920
    img = Image.new("RGB", (W, H), BG_CANVAS)
    _draw_top_gradient_bar(img, height=6)
    draw = ImageDraw.Draw(img)

    primary_curr = (currency or _pick_primary_currency(report)).upper()

    # Header
    title_txt = _truncate(draw, report.company_name, f_title, 920)
    draw.text((48, 34), title_txt, font=f_title, fill=TEXT_PRIMARY)
    sub_txt = (
        f"Moliyaviy analitika • Davr: {report.period_label}"
        if is_uz
        else f"Финансовая аналитика • Период: {report.period_label}"
    )
    draw.text((48, 80), sub_txt, font=f_sub, fill=TEXT_MUTED)

    # Right header pills (right-aligned flush with cards)
    curr_w = int(draw.textlength(primary_curr, font=f_pill)) + 32
    per_w = int(draw.textlength(report.period_label, font=f_pill)) + 32
    _draw_pill(draw, W - 48 - curr_w, 42, primary_curr, f_pill, bg=(22, 78, 99), fg=ACCENT_CYAN)
    _draw_pill(
        draw,
        W - 48 - curr_w - 12 - per_w,
        42,
        report.period_label,
        f_pill,
        bg=BG_CARD_ALT,
        fg=TEXT_PRIMARY,
    )

    # KPI values for primary currency
    inc_val = report.income_by_currency.get(primary_curr, Decimal("0.00"))
    exp_val = report.expense_by_currency.get(primary_curr, Decimal("0.00"))
    net_val = inc_val - exp_val
    debt_val = sum((d.remaining_amount for d in report.open_deals if d.currency == primary_curr), Decimal("0.00"))

    inc_cnt = sum(1 for tx in report.transactions if tx.currency == primary_curr and tx.kind == "income")
    exp_cnt = sum(1 for tx in report.transactions if tx.currency == primary_curr and tx.kind == "expense")
    debt_cnt = sum(1 for d in report.open_deals if d.currency == primary_curr and d.remaining_amount > 0)

    # 3 KPI Cards
    kpi_y = 128
    kpi_h = 152
    gap = 22
    card_w = (W - 96 - gap * 2) // 3

    kpis = [
        (
            "KIRIM" if is_uz else "ПРИХОД",
            f"+{format_money(inc_val, primary_curr)}",
            f"{inc_cnt} ta operatsiya" if is_uz else f"{inc_cnt} операций",
            ACCENT_EMERALD,
        ),
        (
            "CHIQIM" if is_uz else "РАСХОД",
            f"-{format_money(exp_val, primary_curr)}",
            f"{exp_cnt} ta operatsiya" if is_uz else f"{exp_cnt} операций",
            ACCENT_ROSE,
        ),
        (
            "SOF QOLDIQ" if is_uz else "ЧИСТЫЙ ИТОГ",
            format_money(net_val, primary_curr),
            (
                f"Ochiq qarz: {format_money(debt_val, primary_curr)} ({debt_cnt})"
                if is_uz
                else f"Открытый долг: {format_money(debt_val, primary_curr)} ({debt_cnt})"
            ),
            ACCENT_CYAN if net_val >= 0 else ACCENT_AMBER,
        ),
    ]

    for idx, (lbl, val_str, sub_str, accent) in enumerate(kpis):
        x0 = 48 + idx * (card_w + gap)
        x1 = x0 + card_w
        _draw_card(draw, (x0, kpi_y, x1, kpi_y + kpi_h))
        # Left vertical accent pill
        draw.rounded_rectangle((x0 + 18, kpi_y + 22, x0 + 24, kpi_y + 46), radius=3, fill=accent)
        draw.text((x0 + 36, kpi_y + 22), lbl, font=f_card_lbl, fill=TEXT_MUTED)
        val_fit = _truncate(draw, val_str, f_kpi, card_w - 44)
        draw.text((x0 + 24, kpi_y + 62), val_fit, font=f_kpi, fill=accent if idx < 2 else TEXT_PRIMARY)
        draw.text((x0 + 24, kpi_y + 114), _truncate(draw, sub_str, f_kpi_sub, card_w - 44), font=f_kpi_sub, fill=TEXT_DIM)

    # Bottom Section: Left = Daily Cashflow Bars (740px), Right = Donut Breakdown (542px)
    bot_y = 304
    bot_h = 548
    left_x0, left_x1 = 48, 800
    right_x0, right_x1 = 822, W - 48

    _draw_card(draw, (left_x0, bot_y, left_x1, bot_y + bot_h))
    _draw_card(draw, (right_x0, bot_y, right_x1, bot_y + bot_h))

    # --- LEFT CARD: Daily Cashflow Bar Chart ---
    draw.text(
        (left_x0 + 28, bot_y + 24),
        "Kunlik kirim va chiqim" if is_uz else "Динамика по дням (Приход / Расход)",
        font=f_sec,
        fill=TEXT_PRIMARY,
    )
    # Mini legend top-right of left card
    draw.rounded_rectangle((left_x1 - 240, bot_y + 30, left_x1 - 226, bot_y + 44), radius=4, fill=ACCENT_EMERALD)
    draw.text((left_x1 - 218, bot_y + 26), "Kirim" if is_uz else "Приход", font=f_axis, fill=TEXT_MUTED)
    draw.rounded_rectangle((left_x1 - 130, bot_y + 30, left_x1 - 116, bot_y + 44), radius=4, fill=ACCENT_ROSE)
    draw.text((left_x1 - 108, bot_y + 26), "Chiqim" if is_uz else "Расход", font=f_axis, fill=TEXT_MUTED)

    daily_inc: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    daily_exp: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    for tx in report.transactions:
        if tx.currency != primary_curr:
            continue
        if tx.kind == "income":
            daily_inc[tx.tx_date] += tx.amount
        else:
            daily_exp[tx.tx_date] += tx.amount

    all_days = sorted(set(daily_inc) | set(daily_exp))[-10:]
    chart_x0 = left_x0 + 86
    chart_x1 = left_x1 - 28
    chart_y0 = bot_y + 84
    chart_y1 = bot_y + bot_h - 62
    chart_w = chart_x1 - chart_x0
    chart_h = chart_y1 - chart_y0

    if not all_days:
        empty_msg = "Bu davrda hali operatsiyalar yo'q" if is_uz else "За этот период операций пока нет"
        tw = draw.textlength(empty_msg, font=f_sub)
        draw.text((left_x0 + (left_x1 - left_x0 - tw) / 2, bot_y + bot_h // 2 - 12), empty_msg, font=f_sub, fill=TEXT_DIM)
    else:
        max_val = max(
            [daily_inc.get(d, Decimal("0.00")) for d in all_days]
            + [daily_exp.get(d, Decimal("0.00")) for d in all_days]
            + [Decimal("1.00")]
        )
        # 4 horizontal gridlines
        for step in range(5):
            frac = step / 4.0
            gy = int(chart_y1 - frac * chart_h)
            draw.line((chart_x0, gy, chart_x1, gy), fill=BORDER_CARD if step > 0 else BORDER_SUBTLE, width=1)
            lbl_v = _compact_num(max_val * Decimal(str(frac)))
            lw = draw.textlength(lbl_v, font=f_axis)
            draw.text((chart_x0 - 12 - lw, gy - 8), lbl_v, font=f_axis, fill=TEXT_DIM)

        n_days = len(all_days)
        slot_w = chart_w / max(1, n_days)
        bar_w = max(12, min(28, int(slot_w * 0.30)))
        pair_gap = 6

        for i, day in enumerate(all_days):
            cx = int(chart_x0 + slot_w * (i + 0.5))
            v_in = daily_inc.get(day, Decimal("0.00"))
            v_ex = daily_exp.get(day, Decimal("0.00"))

            if v_in > 0:
                bh = max(6, int(float(v_in / max_val) * chart_h))
                bx0 = cx - pair_gap // 2 - bar_w
                bx1 = cx - pair_gap // 2
                draw.rounded_rectangle((bx0, chart_y1 - bh, bx1, chart_y1), radius=6, fill=ACCENT_EMERALD)

            if v_ex > 0:
                bh = max(6, int(float(v_ex / max_val) * chart_h))
                bx0 = cx + pair_gap // 2
                bx1 = cx + pair_gap // 2 + bar_w
                draw.rounded_rectangle((bx0, chart_y1 - bh, bx1, chart_y1), radius=6, fill=ACCENT_ROSE)

            # Date label DD.MM
            day_lbl = f"{day[8:10]}.{day[5:7]}" if len(day) >= 10 else day
            dlw = draw.textlength(day_lbl, font=f_axis)
            draw.text((cx - dlw / 2, chart_y1 + 14), day_lbl, font=f_axis, fill=TEXT_MUTED)

    # --- RIGHT CARD: Donut Breakdown (Income by Source, fallback to Expense Categories) ---
    src_map: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    for (curr, src), total in report.income_by_source.items():
        if curr == primary_curr and total > 0:
            src_map[src] += total

    donut_mode = "income_source"
    if not src_map:
        donut_mode = "expense_cat"
        for tx in report.transactions:
            if tx.currency == primary_curr and tx.kind == "expense":
                src_map[tx.category] += tx.amount

    if donut_mode == "income_source":
        donut_title = "Tushum manbalari" if is_uz else "Поступления по источникам"
    else:
        donut_title = "Chiqim kategoriyalari" if is_uz else "Расходы по категориям"
    draw.text((right_x0 + 28, bot_y + 24), donut_title, font=f_sec, fill=TEXT_PRIMARY)

    sorted_items = sorted(src_map.items(), key=lambda kv: kv[1], reverse=True)
    top_items = sorted_items[:5]
    if len(sorted_items) > 5:
        other_sum = sum((v for _, v in sorted_items[5:]), Decimal("0.00"))
        top_items.append(("Boshqa" if is_uz else "Прочее", other_sum))

    slices = [
        (name, val, DONUT_PALETTE[idx % len(DONUT_PALETTE)])
        for idx, (name, val) in enumerate(top_items)
    ]

    donut_size = 240
    donut_img = _render_donut_supersampled(donut_size, slices, bg=BG_CARD)
    dx = right_x0 + ((right_x1 - right_x0) - donut_size) // 2
    dy = bot_y + 78
    img.paste(donut_img, (dx, dy))

    # Center label inside donut
    donut_total = sum((v for _, v, _ in slices), Decimal("0.00"))
    center_main = _compact_num(donut_total) if donut_total > 0 else "0"
    center_sub = primary_curr
    cmw = draw.textlength(center_main, font=f_center)
    csw = draw.textlength(center_sub, font=f_center_sub)
    draw.text((dx + (donut_size - cmw) / 2, dy + donut_size // 2 - 22), center_main, font=f_center, fill=TEXT_PRIMARY)
    draw.text((dx + (donut_size - csw) / 2, dy + donut_size // 2 + 8), center_sub, font=f_center_sub, fill=TEXT_MUTED)

    # Legend below donut
    leg_y = dy + donut_size + 26
    if not slices:
        no_d = "Ma'lumot yo'q" if is_uz else "Нет данных"
        ndw = draw.textlength(no_d, font=f_sub)
        draw.text((right_x0 + (right_x1 - right_x0 - ndw) / 2, leg_y + 20), no_d, font=f_sub, fill=TEXT_DIM)
    else:
        for name, val, color in slices[:6]:
            pct = int(round(float(val / donut_total) * 100)) if donut_total > 0 else 0
            draw.rounded_rectangle((right_x0 + 28, leg_y + 4, right_x0 + 42, leg_y + 18), radius=4, fill=color)
            lbl = _truncate(draw, name.capitalize(), f_leg, 220)
            draw.text((right_x0 + 54, leg_y), lbl, font=f_leg, fill=TEXT_PRIMARY)
            right_str = f"{format_money(val, primary_curr)}  ({pct}%)"
            rw = draw.textlength(right_str, font=f_leg_b)
            draw.text((right_x1 - 28 - rw, leg_y), right_str, font=f_leg_b, fill=TEXT_MUTED)
            leg_y += 32

    # Footer with secondary currencies if any
    other_currs = sorted(
        (set(report.income_by_currency) | set(report.expense_by_currency)) - {primary_curr}
    )
    if other_currs:
        parts = []
        for oc in other_currs:
            oi = report.income_by_currency.get(oc, Decimal("0.00"))
            oe = report.expense_by_currency.get(oc, Decimal("0.00"))
            parts.append(f"{oc}: +{format_money(oi, oc)} / -{format_money(oe, oc)}")
        extra_lbl = ("Boshqa valyutalar: " if is_uz else "Другие валюты: ") + "  •  ".join(parts)
        draw.text((48, H - 44), _truncate(draw, extra_lbl, f_foot, 980), font=f_foot, fill=TEXT_MUTED)
    else:
        draw.text(
            (48, H - 44),
            "BuhCRM • Aniq Decimal hisob-kitob" if is_uz else "BuhCRM • Точная бухгалтерия на Decimal",
            font=f_foot,
            fill=TEXT_DIM,
        )

    wm = "@crmagy_ai_bot"
    wmw = draw.textlength(wm, font=f_foot)
    draw.text((W - 48 - wmw, H - 44), wm, font=f_foot, fill=TEXT_DIM)

    img.save(str(output_path), format="PNG", optimize=True)
    return output_path


def render_debts_chart_png(
    *,
    company_name: str,
    open_deals: list[Deal],
    client_labels: dict[int, str],
    output_path: Path,
    font_dir: str | None = None,
    lang: str = "ru",
) -> Path:
    """Render a visual horizontal progress chart of open orders & unpaid debts."""
    is_uz = normalize_lang(lang) == "uz"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    reg_path, bold_path = _resolve_ttf_paths(font_dir)

    f_title = _load_font(bold_path, 32)
    f_sub = _load_font(reg_path, 18)
    f_row_b = _load_font(bold_path, 18)
    f_row = _load_font(reg_path, 15)
    f_foot = _load_font(reg_path, 14)

    deals_sorted = sorted(open_deals, key=lambda d: d.remaining_amount, reverse=True)[:8]
    W = 1320
    row_h = 84
    H = max(460, 210 + max(1, len(deals_sorted)) * row_h + 70)

    img = Image.new("RGB", (W, H), BG_CANVAS)
    _draw_top_gradient_bar(img, height=6)
    draw = ImageDraw.Draw(img)

    header = "Ochiq buyurtmalar va qarzlar" if is_uz else "Открытые заказы и долги"
    draw.text((48, 32), header, font=f_title, fill=TEXT_PRIMARY)

    # Currency totals subtitle
    debt_by_curr: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    for d in open_deals:
        debt_by_curr[d.currency] += d.remaining_amount
    debt_summary = (
        ", ".join(format_money(v, c) for c, v in sorted(debt_by_curr.items()))
        if debt_by_curr
        else "0"
    )
    sub = (
        f"{company_name} • Ochiq buyurtmalar: {len(open_deals)} • Jami qarz: {debt_summary}"
        if is_uz
        else f"{company_name} • Открытых заказов: {len(open_deals)} • Общий долг: {debt_summary}"
    )
    draw.text((48, 76), _truncate(draw, sub, f_sub, W - 96), font=f_sub, fill=TEXT_MUTED)

    _draw_card(draw, (48, 126, W - 48, H - 58))

    if not deals_sorted:
        msg = "Ochiq qarzlar yo'q — barcha buyurtmalar yopilgan!" if is_uz else "Открытых долгов нет — все заказы оплачены!"
        mw = draw.textlength(msg, font=f_row_b)
        draw.text(((W - mw) / 2, 126 + (H - 58 - 126) // 2 - 12), msg, font=f_row_b, fill=ACCENT_EMERALD)
    else:
        y = 152
        bar_x0 = 80
        bar_x1 = W - 80
        bar_w_full = bar_x1 - bar_x0

        for d in deals_sorted:
            c_name = client_labels.get(d.client_id, f"#{d.client_id}")
            left_lbl = _truncate(draw, f"#{d.id}  {c_name} — «{d.title}»", f_row_b, 740)
            draw.text((bar_x0, y), left_lbl, font=f_row_b, fill=TEXT_PRIMARY)

            pct = int(round(float(d.paid_amount / d.total_amount) * 100)) if d.total_amount > 0 else 0
            pct = max(0, min(100, pct))
            right_lbl = (
                f"{'Qoldiq' if is_uz else 'Долг'}: {format_money(d.remaining_amount, d.currency)}  ({pct}%)"
            )
            rw = draw.textlength(right_lbl, font=f_row_b)
            draw.text((bar_x1 - rw, y), right_lbl, font=f_row_b, fill=ACCENT_AMBER if pct > 0 else ACCENT_ROSE)

            # Progress track
            track_y0 = y + 32
            track_y1 = track_y0 + 16
            draw.rounded_rectangle((bar_x0, track_y0, bar_x1, track_y1), radius=8, fill=BG_CARD_ALT)
            if pct > 0:
                fill_w = max(16, int(bar_w_full * (pct / 100.0)))
                draw.rounded_rectangle((bar_x0, track_y0, bar_x0 + fill_w, track_y1), radius=8, fill=ACCENT_EMERALD)

            meta = (
                f"{'Tolangan' if is_uz else 'Оплачено'}: {format_money(d.paid_amount, d.currency)} / {format_money(d.total_amount, d.currency)}"
                + (f"  •  {'Muddat' if is_uz else 'Срок'}: {d.due_date}" if d.due_date else "")
            )
            draw.text((bar_x0, track_y1 + 6), meta, font=f_row, fill=TEXT_DIM)
            y += row_h

    draw.text((48, H - 38), "BuhCRM • Visual Debt Tracker", font=f_foot, fill=TEXT_DIM)
    img.save(str(output_path), format="PNG", optimize=True)
    return output_path


def render_client_card_png(
    *,
    client: Client,
    stats: dict[str, Any],
    output_path: Path,
    font_dir: str | None = None,
    lang: str = "ru",
) -> Path:
    """Render a shareable visual Client Profile Card PNG (1100x620)."""
    is_uz = normalize_lang(lang) == "uz"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    reg_path, bold_path = _resolve_ttf_paths(font_dir)

    f_name = _load_font(bold_path, 32)
    f_sub = _load_font(reg_path, 18)
    f_lbl = _load_font(reg_path, 15)
    f_val = _load_font(bold_path, 24)
    f_row = _load_font(reg_path, 16)
    f_init = _load_font(bold_path, 34)
    f_foot = _load_font(reg_path, 14)

    W, H = 1100, 620
    img = Image.new("RGB", (W, H), BG_CANVAS)
    _draw_top_gradient_bar(img, height=6)
    draw = ImageDraw.Draw(img)

    _draw_card(draw, (36, 32, W - 36, H - 48))

    # Avatar circle with initials
    initials = "".join(w[0].upper() for w in client.name.split()[:2] if w) or "?"
    draw.ellipse((68, 62, 152, 146), fill=(22, 78, 99), outline=ACCENT_CYAN, width=2)
    iw = draw.textlength(initials, font=f_init)
    draw.text((68 + (84 - iw) / 2, 82), initials, font=f_init, fill=TEXT_PRIMARY)

    # Name & contacts
    draw.text((176, 62), _truncate(draw, f"{client.name}  #{client.id}", f_name, 580), font=f_name, fill=TEXT_PRIMARY)
    contact_parts = []
    if client.company_name:
        contact_parts.append(client.company_name)
    if client.phone:
        contact_parts.append(client.phone)
    if client.telegram_username:
        contact_parts.append(f"@{client.telegram_username}")
    contact_line = "  •  ".join(contact_parts) if contact_parts else ("Kontakt kiritilmagan" if is_uz else "Контакты не указаны")
    draw.text((176, 108), _truncate(draw, contact_line, f_sub, 840), font=f_sub, fill=TEXT_MUTED)

    # 3 Mini KPI boxes inside card
    paid_map: dict[str, Decimal] = stats.get("paid_by_currency", {})
    debt_map: dict[str, Decimal] = stats.get("debt_by_currency", {})
    total_deals = int(stats.get("total_deals", 0))

    paid_s = ", ".join(format_money(v, c) for c, v in sorted(paid_map.items())) or "0"
    debt_s = ", ".join(format_money(v, c) for c, v in sorted(debt_map.items())) or "0"

    box_y = 176
    box_h = 104
    box_w = (W - 136 - 32) // 3
    mini_kpis = [
        ("JAMI BUYURTMALAR" if is_uz else "ВСЕГО ЗАКАЗОВ", str(total_deals), ACCENT_CYAN),
        ("JAMI TO'LANGAN" if is_uz else "ВСЕГО ОПЛАЧЕНО", paid_s, ACCENT_EMERALD),
        ("JORIY QARZ" if is_uz else "ТЕКУЩИЙ ДОЛГ", debt_s, ACCENT_AMBER if debt_map else ACCENT_EMERALD),
    ]
    for i, (ml, mv, col) in enumerate(mini_kpis):
        bx0 = 68 + i * (box_w + 16)
        _draw_card(draw, (bx0, box_y, bx0 + box_w, box_y + box_h), fill=BG_CARD_ALT, outline=BORDER_SUBTLE, radius=14)
        draw.text((bx0 + 18, box_y + 16), ml, font=f_lbl, fill=TEXT_MUTED)
        draw.text((bx0 + 18, box_y + 48), _truncate(draw, mv, f_val, box_w - 36), font=f_val, fill=col)

    # Open orders section
    open_deals: list[Deal] = stats.get("open_deals", [])
    draw.text(
        (68, 308),
        "Ochiq buyurtmalar" if is_uz else "Открытые заказы",
        font=f_sub,
        fill=TEXT_PRIMARY,
    )
    y = 344
    if not open_deals:
        draw.text(
            (68, y),
            "Ochiq qarzlar yo'q" if is_uz else "Открытых долгов нет",
            font=f_row,
            fill=ACCENT_EMERALD,
        )
    else:
        for d in open_deals[:5]:
            line = f"• #{d.id} «{d.title}» — {format_money(d.paid_amount, d.currency)} / {format_money(d.total_amount, d.currency)}"
            rem_s = f"{'Qoldiq' if is_uz else 'Долг'}: {format_money(d.remaining_amount, d.currency)}"
            draw.text((68, y), _truncate(draw, line, f_row, 680), font=f_row, fill=TEXT_PRIMARY)
            rw = draw.textlength(rem_s, font=f_row)
            draw.text((W - 68 - rw, y), rem_s, font=f_row, fill=ACCENT_AMBER)
            y += 38

    draw.text((36, H - 34), "BuhCRM • Client Profile Card", font=f_foot, fill=TEXT_DIM)
    img.save(str(output_path), format="PNG", optimize=True)
    return output_path
