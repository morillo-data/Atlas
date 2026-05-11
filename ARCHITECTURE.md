# ATLAS Financiero — Architecture

> Personal financial control system built around a Telegram bot interface and Google Sheets as the source of truth, with Vision API parsing for bank statements and a sheets-first dispatcher pattern. Production-deployed on Google Cloud Run.

**Status:** Production · **Stack:** Python 3.11, Google Cloud Run, Google Sheets API, Anthropic Vision API, Telegram Bot API · **Tests:** 50/50 passing

---

## Table of contents

1. [Overview](#1-overview)
2. [Three-tier architecture](#2-three-tier-architecture)
3. [Data layer — Google Sheets as source of truth](#3-data-layer--google-sheets-as-source-of-truth)
4. [Application layer — Cloud Run service](#4-application-layer--cloud-run-service)
5. [Client layer — Telegram bot](#5-client-layer--telegram-bot)
6. [External services](#6-external-services)
7. [Data flow walkthroughs](#7-data-flow-walkthroughs)
8. [Schema and invariants](#8-schema-and-invariants)
9. [Operational features](#9-operational-features)
10. [Design decisions](#10-design-decisions)
11. [Tech stack summary](#11-tech-stack-summary)

---

## 1 · Overview

ATLAS is a household-grade financial control system designed for a two-person household with a complex debt structure (multiple credit cards in two currencies, fixed-installment loans, payroll-deducted loans, and consumer financing). The goal: keep an authoritative ledger accessible from a phone (Telegram), capture bank statements via image recognition, project monthly cash runway, and audit every state change.

**Key design constraints**

- **Single source of truth**: Google Sheets, not a database. Family members must be able to edit cells directly without breaking the bot.
- **No app to install**: the only client is a Telegram bot. Two authorized users.
- **Bank statements as photos**: the bot must accept photos and PDFs of statements and extract structured data.
- **Auditability**: every write is logged with timestamp, op_id, before/after values.
- **Resilience**: Sheets API can fail; the system must degrade gracefully and never silently corrupt data.

**What ATLAS is not**

- Not a banking integration (no Open Banking, no scraping). All data flows from manual photos or PDFs.
- Not a multi-tenant SaaS. Two-user household scale.
- Not a budgeting app. It tracks state, not aspirations.

---

## 2 · Three-tier architecture

```
┌─────────────────────────────────────────────────────────────┐
│  CLIENT TIER                                                 │
│  Telegram bot · 2 authorized user IDs · text + photo input   │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│  APPLICATION TIER · Cloud Run (Python 3.11)                  │
│                                                              │
│  ┌──────────────────┐    ┌──────────────────────────────┐   │
│  │  bot/main.py     │ →  │  atlas/db.py                  │   │
│  │  Telegram I/O    │    │  Sheets-first dispatcher      │   │
│  │  parser · auth   │    │  19 dispatch functions        │   │
│  └──────────────────┘    └──────────────┬───────────────┘   │
│                                         │                    │
│  ┌────────────┬───────────┬─────────────┴────┬───────────┐  │
│  │ atlas/     │ atlas/    │ atlas/           │ atlas/    │  │
│  │ sheets/    │ vision.py │ balance_app.py   │ deuda_*   │  │
│  │ client+ops │ Vision    │ Multi-update     │ link +    │  │
│  │ retry      │ parser    │ titular-aware    │ minimos   │  │
│  └────────────┴───────────┴──────────────────┴───────────┘  │
└─────────────────────────────────────────────────────────────┘
                │                │                │
                ▼                ▼                ▼
       ┌──────────────┐  ┌──────────────┐  ┌──────────────┐
       │ Google       │  │ Anthropic    │  │ GCP Secret   │
       │ Sheets API   │  │ Claude API   │  │ Manager      │
       │ (master      │  │ (Vision +    │  │ (SA keys,    │
       │  workbook)   │  │  text)       │  │  bot tokens) │
       └──────────────┘  └──────────────┘  └──────────────┘
```

The three tiers are deliberately decoupled: the bot doesn't know about Sheets, the dispatcher doesn't know about Telegram, and the modules don't know about Cloud Run. This makes the system testable in isolation and easy to swap components (the dispatcher pattern was originally introduced to migrate the backend from a local Excel file to Google Sheets without rewriting any caller code).

---

## 3 · Data layer — Google Sheets as source of truth

The master workbook is a single Google Sheet with 12 tabs. Schema version is tracked in a metadata sheet and bumped whenever a column is added or a contract changes.

### 3.1 Tabs

| # | Tab | Purpose |
|---|---|---|
| 01 | `01_CONFIG` | TC (FX rate), cash position, buffer minimum, named ranges |
| 02 | `02_INGRESOS_RECURRENTES` | Recurring income (salaries, family transfers) |
| 03 | `03_INGRESOS_EVENTOS` | One-off and event-based income (bonuses, refunds) |
| 04 | `04_DEUDAS` | All debts with explicit holder, type, balance, rate, minimum, due date |
| 05 | `05_GASTOS_FIJOS` | Fixed monthly expenses |
| 06 | `06_TARIFARIOS_REFERENCIA` | Bank fee schedules (normalized with bloque column) |
| 07 | `07_DIARIO` | Daily expense log (every transaction) |
| 08 | `08_RESUMEN` | Monthly projection + KPIs (formulas only, never hand-edit) |
| 09 | `09_AUDIT` | Append-only audit log (timestamp, op_id, before/after) |
| 10 | `10_METADATA` | Schema version, migration status, last backup |
| 11 | `11_QUEUE` | Degraded mode queue if Sheets API fails |

### 3.2 Why Google Sheets and not a database

Three reasons drove this decision over a managed database (Postgres, Firestore, Supabase, etc.):

1. **Direct editability**: family members open the Sheet on their phone, fix a typo, and the bot picks it up on the next read. No admin UI to build or maintain.
2. **Native formula engine**: monthly projections, KPIs, and rate calculations live as formulas in `08_RESUMEN` — rebuilding that in code would multiply the surface area by 5x.
3. **Backup is built-in**: Sheets keeps version history and Apps Script triggers a daily file copy at 23:00 local time. With a database, backup and restore would be a separate ops concern.

The trade-off is that the Sheets API is rate-limited and has eventual-consistency semantics on append. Both are mitigated in `atlas/sheets/retry.py` (exponential backoff + circuit breaker) and `atlas/sheets/operations.py` (verify-on-use pattern: read back the cell after every write to confirm).

### 3.3 Audit log

Every write to the Sheet appends a row to `09_AUDIT` with:

```
timestamp · user_id · operation · sheet · range · before · after · source · op_id · idempotency_key · notes
```

The `op_id` is a UUID generated at the bot layer and propagated through the stack. The `idempotency_key` allows a 200-row dedup window (see `audit_log` in `atlas/sheets/operations.py`) so retried operations don't double-log.

---

## 4 · Application layer — Cloud Run service

The application is a single Cloud Run service (`atlas-bot`) running a Python webhook that serves Telegram updates. Memory: 2GiB. CPU: 2. Concurrency: 1 (the bot is intentionally single-threaded per instance to avoid race conditions on the Sheet).

### 4.1 Module structure

```
atlas/
├── db.py                 # Dispatcher: 19 functions, sheets-first
├── config.py             # Feature flags (ATLAS_BACKEND=sheets|xlsx)
│
├── sheets/
│   ├── client.py         # Sheets API client (auth + retry)
│   ├── operations.py     # CRUD primitives + audit_log + 5 validators
│   └── retry.py          # Exponential backoff + circuit breaker
│
├── vision.py             # Anthropic Vision API: bank statement parser
├── balance_app.py        # Multi-update from a single bank-balance photo
├── deuda_link.py         # Link a payment in 07_DIARIO to its debt in 04_DEUDAS
├── deuda_cuotas.py       # Increment installments paid (D column)
├── estados_cuenta.py     # Statement parsing → 04_DEUDAS update (H + D only, R23)
├── minimos.py            # Clear minimum payment after settling a card
├── config_sheet.py       # Read/write 01_CONFIG fields
├── gastos_fijos.py       # CRUD on 05_GASTOS_FIJOS
└── ingresos.py           # CRUD on 02 + 03 income sheets
│
bot/
└── main.py               # Telegram handler, command parser, auth gate
```

### 4.2 Sheets-first dispatcher pattern

`atlas/db.py` is the only thing callers import. It exposes 19 functions like `read_caja()`, `update_saldo_deuda(id, value)`, `append_gasto(...)`. Internally each function checks the `ATLAS_BACKEND` env var and routes to either the sheets implementation or (legacy) the local Excel implementation.

```python
def update_saldo_deuda(deuda_id: int, nuevo_saldo: float) -> dict:
    if config.backend() == "sheets":
        return sheets_ops.update_saldo_deuda(deuda_id, nuevo_saldo)
    raise NotImplementedError("xlsx backend deprecated")
```

This pattern made the migration from a local Excel file to Google Sheets a ~3-day project rather than a 3-week rewrite. Every caller stayed identical; only the implementation switched.

### 4.3 Type taxonomy for debt updates (R23 v4)

A late-stage learning was that not all debts share the same update contract. A statement-cuota update for a credit card writes very different fields than a statement-cuota update for a fixed-installment loan. To prevent silent corruption, `atlas/estados_cuenta.py` enforces a type-aware allow-set:

| Type | Fields written from a statement |
|---|---|
| `TC` (credit card) | balance + statement date + payment date |
| `LINEA` (line of credit) | payment date + installment amount |
| `PRESTAMO` (fixed-installment loan) | balance + installments paid + fixed installment |
| `TBD` (unclassified) | strict fallback: balance + installments only |

A debt outside the allow-set will raise rather than write silently. This is the lesson of L231/R23 codified in the schema.

---

## 5 · Client layer — Telegram bot

A single Telegram bot serves two authorized user IDs. All other senders are silently ignored (auth fails closed).

Commands fall into four families:

| Family | Examples | Module |
|---|---|---|
| Read | `/saldo`, `/proyeccion`, `/deudas` | `atlas/db.py` reads |
| Append | `/gasto 500 alimentacion bravo` | `atlas/db.append_gasto` |
| Update | `/pago_deuda id=15 monto=8476.60` | `atlas/deuda_link` + `deuda_cuotas` |
| Vision | (send photo of statement) | `atlas/vision` + `estados_cuenta` |

### 5.1 Vision flow

When a user sends a photo:

1. `bot/main.py` downloads the image, base64-encodes it, attaches it to a Vision API call.
2. `atlas/vision.py` ships the image to Anthropic Claude with a structured prompt: "Extract balance, statement date, payment date, minimum payment, and product number from this bank statement. Return JSON."
3. The parsed JSON is matched against the debts in `04_DEUDAS` by product number suffix (the `Numero_Producto` column, schema R2.3).
4. If a match is found, the user gets a preview message: "I'll update debt #N with X, Y, Z. Confirm?".
5. On confirmation, `atlas/estados_cuenta` writes only the fields allowed for that debt's type (R23 enforcement).
6. An audit row is appended.

The preview-confirm pattern prevents silent overwrites from a bad parse. Vision API is excellent but not infallible — confirmation is non-negotiable.

---

## 6 · External services

### 6.1 GCP Secret Manager

Six secrets:

- Telegram bot token
- Sheets API service account JSON key
- Anthropic API key
- (Reserved for future) bank webhook secret
- (Reserved for future) signing key
- (Reserved for future) external integrations

Rotation is quarterly. Cloud Run reads them at boot via `roles/secretmanager.secretAccessor` on the runtime service account.

### 6.2 Anthropic Vision API

Used for two distinct flows:
- **Bank statement parsing** (PDF or photo) → structured JSON of account balances and dates.
- **Balance photo multi-update** (`atlas/balance_app.py`) → a single photo of an in-app banking screen showing multiple account balances at once. The parser extracts all of them and the dispatcher routes each to its corresponding debt by titular and product suffix.

### 6.3 Google Drive (backups)

An Apps Script trigger inside the master workbook runs daily at 23:00 local time. It copies the entire spreadsheet to a backup folder with the date appended to the name. Retention is unlimited (Drive quota permitting).

---

## 7 · Data flow walkthroughs

### 7.1 User logs an expense

```
User: "/gasto 1500 alimentacion bravo"
  │
  ▼ bot/main.py: parse → category, amount, vendor
  │
  ▼ atlas/db.append_gasto(date, person, category, vendor, amount)
  │
  ▼ atlas/sheets/operations.append_gasto:
  │   1. Verify sheet schema version (drift protection)
  │   2. Append row to 07_DIARIO via values_append
  │   3. Read back to verify (verify-on-use)
  │   4. Append audit row to 09_AUDIT with op_id
  │
  ▼ Bot replies: "✓ Logged. Cash position now: RD$ XXX,XXX"
```

### 7.2 User sends a bank statement photo

```
User sends PNG/PDF
  │
  ▼ bot/main.py: download → base64 encode → vision request
  │
  ▼ atlas/vision.parse_statement:
  │   POST to api.anthropic.com/v1/messages
  │   System prompt: "Extract balance, dates, minimum, product number"
  │   Response: structured JSON
  │
  ▼ atlas/estados_cuenta.match_debt:
  │   Match by Numero_Producto suffix → debt ID in 04_DEUDAS
  │
  ▼ Bot: "I will update debt #N with balance=X, due=Y. Confirm?"
  │
  ▼ User: "yes"
  │
  ▼ atlas/estados_cuenta.apply_update:
  │   Type-aware allow-set (TC | LINEA | PRESTAMO | TBD)
  │   Write only allowed fields
  │   Audit row appended
  │
  ▼ Bot: "✓ Updated."
```

---

## 8 · Schema and invariants

A few invariants are enforced across the codebase. Violating them in a PR is caught by tests:

- **`COLUMNAS_FORMULA = {I, K, M, P, R, S, T, U, AD, AE}`** — these are computed columns in `04_DEUDAS`. The bot never writes them. Sheet formulas keep them up to date.
- **`COL_NOTAS = AF`** — the audit-trail notes column. Append-only history of changes per debt.
- **`COL_CUOTAS_PAGADAS = D`** — installments paid. Increment-only via `deuda_cuotas`.
- **`AUDIT_DEDUP_WINDOW_DEFAULT = 200`** — last 200 rows checked for idempotency before appending.
- **`audit_log` is a method of `SheetsOperations`**, not a top-level function. Calling it without a class instance is a programming error.
- **`titular` and `auto_debito` come from the Sheet, not from a hardcoded dict** (R6 — TITULAR INMUTABLE). The Sheet is authoritative.

The schema version is bumped explicitly in `10_METADATA` whenever a column is added or contract changes (current: `2.1.0` after L236 added the `Numero_Producto` column).

---

## 9 · Operational features

### 9.1 Tests

- **50 unit tests** across 6 suites (config, sheets ops, dispatcher, deuda link, vision parser, estados_cuenta).
- **Integration tests** run against a live test Sheet with rollback (write → assert → restore original).
- **Smoke tests** post-deploy: send a real Telegram message to a test bot, confirm it round-trips through the Sheet.

### 9.2 Rollback ladder

Production deploys maintain four rollback paths in case a release misbehaves:

1. **Cloud Run revision** — previous 4 revisions kept warm. `gcloud run services update-traffic` flips back instantly.
2. **Sheet version history** — Google Sheets keeps every state. Restore via UI.
3. **Drive daily backup** — independent of Sheets internal history; restore the workbook copy.
4. **Git** — every code change is a commit; every commit is in CI.
5. **Apps Script archive** — backup scripts themselves are versioned.

### 9.3 Observability

- Structured logs (JSON) in Cloud Logging — every operation carries `op_id`, `user_id`, `module`, `latency_ms`.
- The audit sheet doubles as a business-level log: who did what, when, with idempotency keys.
- Cost: under USD 5/month at this scale (Cloud Run scales to zero when idle).

---

## 10 · Design decisions

### Why a dispatcher pattern instead of a direct call

The dispatcher (`atlas/db.py`) was introduced specifically to migrate from a local Excel file to Google Sheets without touching a single caller. That migration succeeded and the dispatcher stays — it now also makes feature flags trivial (env var `ATLAS_BACKEND` could in theory route to a third backend like Postgres) and gives a clean place to log every cross-cutting concern.

### Why verify-on-use after every write

Sheets API is eventually consistent for some operations, and the cost of a silently-failed write to a financial ledger is high. Every `update_*` and `append_*` call reads back the affected range and asserts. The 100ms round-trip is a price worth paying.

### Why a preview-confirm step for Vision-driven updates

Vision parsers fail in subtle ways: misreading a 0 as an O, confusing two adjacent statement dates, picking up the credit limit instead of the balance. The preview-confirm flow makes the user the final gate. The bot never writes from a Vision call without a "yes."

### Why Telegram instead of a custom app

Two users, both already on Telegram, both already comfortable with the bot interaction model. Building a custom app would be 2-3 months and zero new value. The bot is dictated by the user research, not by what's technically interesting.

### Why no auto-debit reconciliation

Five of the debts are payroll-deducted. The bank deducts them automatically before salary lands; they never touch the household cash position. The system tracks them as informational entries (titular + auto_debito = SI) and excludes them from the cash projections. The principle: model what affects the cash, ignore what doesn't.

---

## 11 · Tech stack summary

| Layer | Technology |
|---|---|
| Client | Telegram Bot API |
| Application | Python 3.11, Cloud Run (us-central1, cpu=2, mem=2Gi) |
| HTTP framework | Flask |
| Sheets client | `google-api-python-client` |
| Vision API | Anthropic Claude (Sonnet 4.6) |
| Secret storage | GCP Secret Manager |
| CI/CD | Cloud Build, GitHub |
| Tests | pytest (50/50 passing, 6 suites) |
| Backup | Apps Script trigger (daily 23:00 local) |
| Observability | Cloud Logging (structured) |
| Source of truth | Google Sheets (12-tab workbook) |

---

## License

MIT (see [LICENSE](LICENSE)).

## About

Built as a personal project to manage a household's financial state with the constraints of a real-world family: two users, multiple debts in two currencies, a phone-first interface, and zero tolerance for silent data corruption. Architectural decisions are documented in this file and in the `docs/` folder.

If something here is useful for your own personal-finance build, fork freely. If you spot a flaw, open an issue.
