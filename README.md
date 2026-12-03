# Buh CRM Bot

Telegram CRM and accounting bot built with **aiogram 3**, **SQLite** (exact `Decimal` bookkeeping), multi-company tenant isolation, bilingual **Russian / Uzbek** interface, visual PNG financial dashboards, and PDF/Excel/CSV reporting.

## Features

- **Multi-company & RBAC** — isolated company workspaces, super-admin approval workflow for opening companies, invite codes (`/invite`, `/join`), and role-based permissions.
- **Exact Accounting** — `Decimal`-based deal, payment, debt, and cancellation tracking in SQLite with overpayment guards and monthly audit logs.
- **Interactive Order & Client Flows** — button-driven add/delete order wizard, paginated client list with full cards, 1-click Telegram/WhatsApp contact buttons, and same-name disambiguation.
- **Excel / CSV Import** — parse and import client lists and deals directly from uploaded spreadsheets.
- **Reports & Visual Dashboards** — Cyrillic-ready PDF reports, Excel/CSV exports, and PNG financial/debt progress dashboards (`/report`, `/debts`, `/charts`).
- **AI Natural-Language Dispatcher** — supports local CLI (`agy`) or HTTP OpenAI/Gemini-compatible LLM API (`api`) with strict JSON schema guardrails and short-term chat memory.
- **Scheduled Debt Reminders** — daily reminder scheduler per company timezone.

## Requirements

- Python 3.11+

## Setup

1. Clone the repository and create a virtual environment:

   ```bash
   git clone https://github.com/islomf2010-dot/buh-crm-bot.git
   cd buh-crm-bot
   python -m venv .venv
   source .venv/bin/activate
   pip install -e ".[dev]"
   ```

2. Create `.env` from the template and fill in your credentials:

   ```bash
   cp .env.example .env
   ```

   Key variables:
   - `BOT_TOKEN` — Telegram bot token from `@BotFather`
   - `ALLOWED_COMPANY_CREATOR_IDS` — comma-separated Telegram user IDs allowed to create/approve companies
   - `AI_PROVIDER` — `agy` (local CLI) or `api` (HTTP LLM API via `LLM_API_URL`, `LLM_API_KEY`, `LLM_MODEL`)

3. Run the bot:

   ```bash
   buh-crm-bot
   ```

## Testing

```bash
pytest -v
```
