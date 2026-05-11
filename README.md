# ATLAS Financiero

> A production-grade household financial control system built around a Telegram bot, Google Sheets as source of truth, and Vision API parsing for bank statements. **Built by a non-developer with Claude as pair-programmer.**

[![Status](https://img.shields.io/badge/status-production-success)](#)
[![Python](https://img.shields.io/badge/python-3.11-blue)](#)
[![Cloud Run](https://img.shields.io/badge/deploy-Cloud%20Run-4285F4?logo=googlecloud&logoColor=white)](#)
[![Tests](https://img.shields.io/badge/tests-50%2F50%20passing-success)](#)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Built with Claude](https://img.shields.io/badge/built%20with-Claude-D97757)](#about)

---

## The problem

A household with two adults, multiple debts in two currencies, complex monthly cash flow, and a real need to know *every single day* where the money is going.

- **multiple active debts** across credit cards, fixed-installment loans, payroll-deducted loans, and consumer financing
- **Two cardholders** with separate banks and overlapping responsibilities
- **Daily expenses logged from a phone** — typing into a spreadsheet on mobile is a non-starter
- **Bank statements arrive as PDFs and photos** — manual data entry is the failure mode that breaks every personal-finance project

I tried the usual suspects: Mint, YNAB, custom Notion databases, spreadsheets with macros. None survived contact with reality. The spreadsheet always became stale because nobody wants to type "RD$ 1,247.50 supermarket Bravo" into a phone keyboard. The apps couldn't model a portfolio that size with bank-specific rules. Notion was beautiful and useless.

So I built ATLAS. The interface is a Telegram bot. The brain is a Python service on Cloud Run. The truth is a Google Sheet that both adults can edit directly. The trick is a Vision API parser that ingests a bank statement photo and updates the right debt — with a preview-confirm step so it never writes silently.

> 50/50 tests passing. Deployed to production. Two real users. Six months of daily use. Zero data corruption incidents.

---

## Table of contents

1. [The bot in action](#the-bot-in-action)
2. [Architecture overview](#architecture-overview)
3. [Three design patterns worth stealing](#three-design-patterns-worth-stealing)
4. [The migration story: xlsx → Sheets in 3 days](#the-migration-story-xlsx--sheets-in-3-days)
5. [Tech stack](#tech-stack)
6. [Running it locally](#running-it-locally)
7. [Repository layout](#repository-layout)
8. [About — built by a non-developer with AI](#about)

---

## The bot in action

```
User: /gasto 1500 alimentacion bravo
Bot:  ✓ Logged. Cash position now: RD$ 338,593.

User: /saldo
Bot:  Cash:    RD$ 338,593
      Buffer:  RD$  23,373 (7 days essentials)
      Runway:  ~91 days at current burn

User: [sends photo of credit card statement]
Bot:  📄 Parsed statement:
      • Card: Visa Platinum **** 9999
      • Statement date: 2026-04-20
      • Payment due: 2026-05-12
      • Balance: RD$ 222,350.02
      • Minimum: RD$ 16,402.19

      Match found → Debt #2 (Visa Platinum, holder: A).
      Confirm update? [yes/no]

User: yes
Bot:  ✓ Debt #2 updated. Audit row #1247 logged.
```

The Vision parser is the wow moment, but the wow is in the preview-confirm step — the system never writes a financial value from a Vision call without a human "yes." That single design choice is why this thing has run for six months without a corruption incident.

---

## Architecture overview

Three tiers, deliberately decoupled. The bot doesn't know about Sheets, the dispatcher doesn't know about Telegram, and the modules don't know about Cloud Run.

![Architecture](docs/architecture-diagram.svg)

```
┌─────────────────────────────────────────────────────────────┐
│  CLIENT  · Telegram bot · 2 authorized users                 │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│  APP     · Cloud Run (Python 3.11)                           │
│                                                              │
│   bot/main.py  →  atlas/db.py  (dispatcher, 19 functions)   │
│                          │                                   │
│        ┌─────────────────┴─────────────────┐                │
│        ▼                                   ▼                 │
│   atlas/sheets/   atlas/vision   atlas/balance_app   ...    │
└─────────────────────────────────────────────────────────────┘
                │              │              │
                ▼              ▼              ▼
        ┌──────────────┐ ┌──────────┐ ┌─────────────┐
        │ Google       │ │ Claude   │ │ GCP Secret  │
        │ Sheets API   │ │ Vision   │ │ Manager     │
        └──────────────┘ └──────────┘ └─────────────┘
```

Full structural walkthrough: [`ARCHITECTURE.md`](ARCHITECTURE.md).

---

## Three design patterns worth stealing

These are the patterns that made ATLAS work in production where my earlier attempts failed.

### 1. Sheets-first dispatcher

`atlas/db.py` is the only thing callers import. It exposes ~19 functions like `read_caja()`, `update_saldo_deuda(id, value)`, `append_gasto(...)`. Internally it routes to the active backend.

```python
def update_saldo_deuda(deuda_id: int, nuevo_saldo: float) -> dict:
    if config.backend() == "sheets":
        return sheets_ops.update_saldo_deuda(deuda_id, nuevo_saldo)
    raise NotImplementedError("xlsx backend deprecated")
```

This pattern made the backend migration from a local Excel file to Google Sheets a **3-day project instead of a 3-week rewrite**. Every caller stayed identical; only the implementation switched. The dispatcher also gives a single chokepoint for cross-cutting concerns (audit logging, idempotency, schema validation) — nothing has to be threaded through 30 call sites.

[ADR-001 — sheets-first dispatcher](docs/decisions/ADR-001-sheets-first-dispatcher.md)

### 2. Verify-on-use after every write

Sheets API is eventually consistent for some operations. The cost of a silently failed write to a financial ledger is high (the user thinks the payment was logged; it wasn't; the projection is now wrong). So every `update_*` and `append_*` reads back the affected range and asserts.

```python
def update_saldo_deuda(self, deuda_id: int, nuevo_saldo: float):
    cell = f"04_DEUDAS!H{self._row_for_debt(deuda_id)}"
    self.client.values_update(cell, nuevo_saldo)

    # verify-on-use: read back, assert match
    actual = self.client.values_get(cell)
    if abs(actual - nuevo_saldo) > 0.01:
        raise WriteVerificationError(cell, expected=nuevo_saldo, actual=actual)

    self.audit_log(op="update_saldo_deuda", before=..., after=nuevo_saldo)
```

The 100ms round-trip is the price of trust. [ADR-002 — verify-on-use](docs/decisions/ADR-002-verify-on-use.md)

### 3. Preview-confirm for Vision-driven updates

Vision parsers fail in subtle ways: misreading a 0 as an O, confusing two adjacent statement dates, picking up the credit limit instead of the balance. ATLAS *never* writes from a Vision call without a human "yes."

The user sees the parsed values + the proposed update in plain Spanish. They reply `yes` or `no`. Only on `yes` does the system write. If the parse is wrong they reply `no` and the bot apologizes — no silent corruption.

This single choice is why a Vision-API-driven financial system has run for six months in production without an incident. [ADR-003 — preview-confirm](docs/decisions/ADR-003-preview-confirm-vision.md)

A fourth pattern worth mentioning: a **type-aware allow-set** for statement updates. Different debt types (credit cards, lines of credit, fixed-installment loans) accept different fields from a statement. A generic update function silently corrupted fixed-installment loans the first time we tried. [ADR-004 — type-aware allow-set](docs/decisions/ADR-004-type-aware-allow-set.md)

---

## The migration story: xlsx → Sheets in 3 days

ATLAS started life with a local `.xlsx` file as the source of truth. That worked for one user on one laptop. It collapsed the moment the second user needed to edit anything from a phone.

The plan to migrate to Google Sheets looked like a multi-week rewrite — until I realized the dispatcher pattern was already in place. Every caller used `atlas.db.read_caja()`, not `atlas.excel_io.read_caja()`. The actual work was:

| Day | What |
|---|---|
| 1 | Build `atlas/sheets/operations.py` with the same function signatures as `atlas/excel_io.py`. Wire `atlas/db.py` to route by env var. |
| 2 | Migrate the data: read all sheets from `.xlsx`, push to Google Sheets via batchUpdate. Run integration tests against the new backend. |
| 3 | Deploy to Cloud Run with `ATLAS_BACKEND=sheets`. Keep the xlsx code path warm as rollback. Validate live. |

Three days from "this is impossible" to "production cutover complete." The dispatcher pattern paid back its initial complexity cost in a single migration. [ADR-005 — Google Sheets as source of truth](docs/decisions/ADR-005-google-sheets-as-source-of-truth.md)

The full timeline of architectural decisions is in [`CHANGELOG.md`](CHANGELOG.md).

---

## Tech stack

| Layer | Technology |
|---|---|
| Client | Telegram Bot API |
| Application | Python 3.11, Flask, Cloud Run (us-central1, cpu=2, mem=2Gi) |
| Sheets client | `google-api-python-client` |
| Vision API | Anthropic Claude (Sonnet 4.6) |
| Secrets | GCP Secret Manager |
| CI/CD | Cloud Build, GitHub |
| Tests | pytest · 50/50 passing across 6 suites |
| Backup | Apps Script trigger, daily 23:00 local |
| Observability | Cloud Logging (structured) |
| Source of truth | Google Sheets (12-tab workbook) |

**Cost:** under USD 5/month at this scale. Cloud Run scales to zero when idle; the Sheets API is free at this volume; only the Vision API costs anything meaningful and it's pennies per statement.

---

## Running it locally

This is a personal project published as reference. To run a copy:

1. **Clone and install:**
   ```bash
   git clone https://github.com/YOUR_USERNAME/atlas-financiero.git
   cd atlas-financiero
   python -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. **Set up credentials** (see [`.env.example`](.env.example) for variables):
   - Create a Google Cloud project + service account with Sheets API access
   - Create a Telegram bot via `@BotFather` and get the token
   - Get an Anthropic API key from `console.anthropic.com`
   - Copy the demo Sheet ([`data/demo/finanzas_demo.csv`](data/demo/finanzas_demo.csv)) into a new Google Sheet

3. **Configure** `.env` from the example.

4. **Run tests:**
   ```bash
   pytest tests/
   ```

5. **Run locally (polling mode, no webhook needed):**
   ```bash
   python -m bot.main
   ```

6. **Deploy to Cloud Run** (optional, see [`docs/decisions/ADR-005`](docs/decisions/ADR-005-google-sheets-as-source-of-truth.md) for the deploy story):
   ```bash
   gcloud builds submit --config cloudbuild.yaml
   ```

The code is sanitized: real names, balances, bank identifiers, and account numbers have been replaced with demo values. The architecture and patterns are intact.

---

## Repository layout

```
atlas-financiero/
├── README.md                    ← you are here
├── ARCHITECTURE.md              ← full structural deep-dive
├── CHANGELOG.md                 ← R2.2 → R2.3 → R23 v4 history
├── LICENSE
├── .env.example
├── .gitignore
├── requirements.txt
├── pyproject.toml
├── Dockerfile
├── cloudbuild.yaml
├── Procfile
│
├── atlas/                       ← core domain
│   ├── db.py                   ← dispatcher (19 functions)
│   ├── config.py               ← feature flags
│   ├── vision.py               ← Anthropic Vision parser
│   ├── balance_app.py          ← multi-update from one photo
│   ├── estados_cuenta.py       ← statement update (R23 type-aware)
│   └── sheets/
│       ├── client.py
│       ├── operations.py        ← CRUD + audit_log + verify-on-use
│       └── retry.py             ← exponential backoff
│
├── bot/
│   └── main.py                  ← Telegram handler + auth gate
│
├── tests/
│   ├── test_db_dispatcher.py
│   ├── test_estados_cuenta_r23.py
│   └── test_vision_parser.py
│
├── data/
│   └── demo/
│       └── finanzas_demo.csv    ← dummy data, ready to seed a Sheet
│
└── docs/
    ├── architecture-diagram.svg
    ├── AI_NO_CODE_DEVELOPER_STORY.md
    └── decisions/               ← architectural decision records
        ├── ADR-001-sheets-first-dispatcher.md
        ├── ADR-002-verify-on-use.md
        ├── ADR-003-preview-confirm-vision.md
        ├── ADR-004-type-aware-allow-set.md
        └── ADR-005-google-sheets-as-source-of-truth.md
```

---

## About

I am not a software developer.

My background is in finance and operations. I work at a bank in the Dominican Republic. I had never shipped a production system before this one. ATLAS exists because I needed it to exist — there was no product in the market that could handle the specific shape of my household's finances, and the spreadsheets I had been maintaining for years were not surviving the reality of two people, two phones, and a complex portfolio of debts.

I built ATLAS over six months with **Claude (by Anthropic) as the primary pair-programmer**. The pattern was: I describe the problem in plain language, Claude proposes an architecture, I push back with constraints from the real world ("a payroll-deducted loan must not appear as a cash outflow," "the bank shows balances *with* in-transit amounts, our formula does not"), Claude revises, I deploy and report. Over 200 lessons learned were codified into a "constitution" document that the AI re-reads at the start of every session — this is how a non-developer keeps a six-month project coherent.

**What I did**: defined the problem; designed the data model from a finance standpoint; chose the patterns by trade-off (and pushed back when the AI's first instinct was wrong); ran every deploy; validated every test against real money; made every product decision.

**What Claude did**: wrote the code; suggested architectural alternatives; flagged risks; produced the verification scripts; helped diagnose the bugs.

The result is a system that probably looks, from the outside, like it was built by an engineer. It wasn't. It was built by a finance operator who learned to work with AI as a senior engineer would work with a junior team — by treating it as a collaborator with strengths and blind spots, and by always being the one who decided.

If you're a non-developer with a real problem in your domain and you've been waiting for a window to build the tool that doesn't exist: that window is now open. Read [`docs/AI_NO_CODE_DEVELOPER_STORY.md`](docs/AI_NO_CODE_DEVELOPER_STORY.md) for the longer version of how I worked.

---

## License

MIT. See [LICENSE](LICENSE).

## Acknowledgments

- **Anthropic** — for Claude, which is responsible for most of the code in this repository
- **My family** — for being the user research, the testers, and the reason

If you spot a flaw, open an issue. If something here is useful for your own build, fork freely.
