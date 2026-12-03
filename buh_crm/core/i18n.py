from __future__ import annotations

from typing import Literal

Lang = Literal["ru", "uz"]

OFFTOPIC_REFUSAL_RU = (
    "⛔ Я бухгалтерский CRM-бот и отвечаю только на вопросы по финансам, "
    "заказам, клиентам и отчётам компании."
)
OFFTOPIC_REFUSAL_UZ = (
    "⛔ Men buxgalteriya CRM-botiman va faqat kompaniya moliyasi, "
    "buyurtmalar, mijozlar hamda hisobotlar bo'yicha savollarga javob beraman."
)

_STRINGS: dict[str, dict[Lang, str]] = {
    "offtopic_refusal": {
        "ru": OFFTOPIC_REFUSAL_RU,
        "uz": OFFTOPIC_REFUSAL_UZ,
    },
    "access_denied": {
        "ru": "⛔ Доступ запрещён. Попросите владельца компании выдать инвайт-код (/join КОД).",
        "uz": "⛔ Ruxsat yo'q. Kompaniya egasidan taklif kodini so'rang (/join KOD).",
    },
    "processing": {
        "ru": "⏳ Обрабатываю запрос...",
        "uz": "⏳ So'rovingiz qayta ishlanmoqda...",
    },
    "processing_media": {
        "ru": "⏳ Обрабатываю вложение...",
        "uz": "⏳ Fayl qayta ishlanmoqda...",
    },
    "lang_switched": {
        "ru": "✅ Язык переключён на русский.",
        "uz": "✅ Til o'zbek tiliga o'tkazildi.",
    },
    "draft_cancelled": {
        "ru": "❌ Черновик отменён.",
        "uz": "❌ Qoralama bekor qilindi.",
    },
    "contact_btn": {
        "ru": "📇 Контакт (звонок / SMS)",
        "uz": "📇 Kontakt (qo'ng'iroq / SMS)",
    },
    "sms_btn": {
        "ru": "📨 Отправить SMS",
        "uz": "📨 SMS yuborish",
    },
    "reminder_header": {
        "ru": "⏰ <b>Напоминание о непогашенном долге</b>",
        "uz": "⏰ <b>To'lanmagan qarz haqida eslatma</b>",
    },
    "no_debts": {
        "ru": "✅ Открытых долгов нет!",
        "uz": "✅ Ochiq qarzlar yo'q!",
    },
    "help_text": {
        "ru": (
            "📘 <b>Как пользоваться ботом:</b>\n"
            "Просто пишите обычным языком (на русском или узбекском, текстом, голосовым, фото чека или отправьте <b>Excel/CSV файл</b>):\n"
            "• «Алишер заказал сайт за 1000$, дал 300$ на карту»\n"
            "• «Алишер доплатил 700$ наличными»\n"
            "• «Взял 150 000 сум на бензин»\n"
            "• «Покажи карточку Алишера»\n"
            "• «Сделай PDF общего отчёта» / «Мой личный отчёт в Excel»\n"
            "• Отправьте <b>.xlsx / .csv</b> файл — бот изучит таблицу и предложит загрузить данные в CRM\n\n"
            "📌 <b>Быстрые команды:</b>\n"
            "• <code>/charts</code> — визуальные графики и аналитика (PNG-дашборд)\n"
            "• <code>/clients</code> — список клиентов (нажмите на любого для полной карточки)\n"
            "• <code>/orders</code> — заказы (добавить / удалить кнопками)\n"
            "• <code>/me</code> — личный кабинет (только ваши операции и долги)\n"
            "• <code>/report</code> — общий финансовый отчёт\n"
            "• <code>/debts</code> — список открытых долгов\n"
            "• <code>/lang uz</code> / <code>/lang ru</code> — сменить язык"
        ),
        "uz": (
            "📘 <b>Botdan foydalanish bo'yicha qo'llanma:</b>\n"
            "Oddiy tilda yozing (o'zbek yoki rus tilida, matn, ovozli xabar, chek rasmi yoki <b>Excel/CSV fayl</b> yuboring):\n"
            "• «Alisher sayt uchun 1000$ buyurtma berdi, 300$ kartaga o'tkazdi»\n"
            "• «Alisher qolgan 700$ ni naqd to'ladi»\n"
            "• «Benzinga 150 000 so'm oldim»\n"
            "• «Alisher kartochkasini ko'rsat»\n"
            "• «Umumiy hisobotni PDF qilib ber» / «Shaxsiy hisobotimni Excel qil»\n"
            "• <b>.xlsx / .csv</b> fayl yuboring — bot jadvalni o'rganadi va CRM bazasiga yuklaydi\n\n"
            "📌 <b>Tezkor buyruqlar:</b>\n"
            "• <code>/charts</code> — vizual grafiklar va analitika (PNG-dashbord)\n"
            "• <code>/clients</code> — mijozlar ro'yxati (to'liq ma'lumot uchun ustiga bosing)\n"
            "• <code>/orders</code> — buyurtmalar (tugma bilan qo'shish / o'chirish)\n"
            "• <code>/me</code> — shaxsiy kabinet (faqat siz kiritgan ma'lumotlar)\n"
            "• <code>/report</code> — umumiy moliyaviy hisobot\n"
            "• <code>/debts</code> — ochiq qarzlar ro'yxati\n"
            "• <code>/lang uz</code> / <code>/lang ru</code> — tilni almashtirish"
        ),
    },
    "help_owner": {
        "ru": (
            "\n\n👑 <b>Только для владельца:</b>\n"
            "• <code>/invite Имя +998 90 123 45 67</code> — пригласить участника\n"
            "• <code>/audit [YYYY-MM]</code> — закрытый ежемесячный аудит всех изменений и вопросов"
        ),
        "uz": (
            "\n\n👑 <b>Faqat kompaniya egasi uchun:</b>\n"
            "• <code>/invite Ism +998 90 123 45 67</code> — xodim qo'shish (taklif kodi)\n"
            "• <code>/audit [YYYY-MM]</code> — barcha o'zgarishlar va savollarning yopiq oylik auditi"
        ),
    },
}

SKIP_WORDS = {
    "пропустить",
    "пропусти",
    "без срока",
    "без контакта",
    "не важно",
    "не надо",
    "нет",
    "skip",
    "o'tkazib yuborish",
    "otkazib yuborish",
    "o‘tkazib yuborish",
    "o'tkaz",
    "otkaz",
    "kerak emas",
    "kerakmas",
    "shart emas",
    "yo'q",
    "yoq",
    "утказиб юбориш",
    "ўтказиб юбориш",
    "керак эмас",
    "шарт эмас",
    "йук",
    "йўқ",
}

CANCEL_WORDS = {
    "отмена",
    "отменить",
    "отмени",
    "cancel",
    "bekor",
    "bekor qilish",
    "bekor qil",
    "bekorqil",
    "bekorqik",
    "бекор",
    "бекор кил",
    "бекор қил",
    "бекор килиш",
    "бекор қилиш",
    "бекоркил",
}


def normalize_lang(raw: str | None) -> Lang:
    if raw and raw.strip().lower() in ("uz", "uzb", "uzbek", "o'zbek", "ozbek", "узб", "узбекский"):
        return "uz"
    return "ru"


def t(key: str, lang: str = "ru") -> str:
    norm = normalize_lang(lang)
    entry = _STRINGS.get(key)
    if not entry:
        return key
    return entry.get(norm, entry["ru"])


def is_skip_reply(text: str) -> bool:
    return text.strip().lower().strip(".!?") in SKIP_WORDS


def is_cancel_reply(text: str) -> bool:
    return text.strip().lower().strip(".!?") in CANCEL_WORDS
