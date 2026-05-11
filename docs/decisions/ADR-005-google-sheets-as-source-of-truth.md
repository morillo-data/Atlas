# ADR-005 · Google Sheets as source of truth

**Status:** Accepted · **Date:** 2026-04-15 · **Related:** ADR-001

## Context

ATLAS R1.0 used a local `.xlsx` file as the source of truth. This worked for a single user editing on a single laptop. It collapsed the moment the second user in the household needed to update anything from their phone.

The choice for R2.x came down to four candidates:

1. **Stay on local `.xlsx`** — requires both users to share a file via Dropbox/iCloud, with predictable consequences (conflicts, version skew, "which one is real?").
2. **Build a custom SQLite/Postgres backend with a CRUD admin UI.**
3. **Use a no-code platform** (Airtable, Notion, Coda, Baserow).
4. **Migrate to Google Sheets** and treat it as the database.

## Decision

Migrate to Google Sheets as the source of truth, accessed via the official Sheets API from the application layer.

The deciding factors:

- **Direct editability by family members.** The non-technical user in the household opens the Sheet on their phone, fixes a typo, and the bot reads the new value on the next request. No admin UI to build or maintain. This is the single feature no database offers and no no-code platform offers as cleanly.
- **Formulas as a first-class feature.** The monthly projection in `08_RESUMEN` is 200+ formulas. Rebuilding that in Python would multiply the codebase by 3-5x and introduce a divergence risk (the displayed value drifts from the computed value). Letting Sheets compute the projections, and treating those cells as read-only outputs of the data layer, is the right separation of concerns.
- **Backups are built in.** Sheets keeps unlimited version history. Apps Script triggers a daily file copy at 23:00 local time as a defense in depth. With a self-hosted database, backups would be a separate ops concern with its own failure modes.
- **No infra to manage.** A managed Postgres would be USD 10-15/month minimum at the smallest tier. Sheets is free for our volume.

## Consequences

### Positive

- **Two-user editing works the day after migration**, with zero additional code. The user research validated this within a week.
- **Read latency from the Sheets API is ~100-150ms** for a single cell, ~200-300ms for a small range. Acceptable for an asynchronous bot interaction; would be a problem for a real-time UI.
- **Apps Script is a hidden superpower.** Daily backup, custom menus for power-user operations, schema validation on edit. None of this required additional infrastructure or dependencies.
- **The Sheet is also a UI for the user.** When they want to see the full state, they open the spreadsheet. The bot is for daily operations; the Sheet is for review and exploration.

### Negative

- **Eventual consistency on appends.** Documented in ADR-002. Mitigated by verify-on-use.
- **Quota limits.** 500 requests per 100 seconds per project on the read side; 100 per 100 seconds on write. At our volume (peak ~50 ops/hour) we are nowhere near these limits, but a public-API integration to multiple households would not scale to thousands of users on Sheets.
- **No transactions.** A multi-cell write that needs to be atomic (e.g. "update the debt balance AND increment the installments-paid counter") requires application-level transaction logic. We handle this in `atlas/sheets/operations.py` by sequencing the writes with verify-on-use after each, and by appending a single audit row that documents both writes as one operation.
- **No real query language.** Anything beyond "read cell" or "read range" requires pulling the data into Python and filtering there. For our scale this is fine. For 100K rows it would not be.
- **Cell-level concurrency is best-effort.** Two simultaneous writes to the same cell will land in undefined order. Mitigated by Cloud Run concurrency=1 (we serialize all operations through a single instance).

### Neutral

- **Schema versioning is in our hands.** We track schema version in `10_METADATA.schema_version` and the application aborts at startup if the Sheet schema doesn't match. This is the same discipline a database with migrations would impose, just done by hand and tracked in `CHANGELOG.md`.

## Alternatives considered

### Custom database (Postgres or SQLite)

Considered seriously. Rejected for the editability and formulas reasons above. The reason for using a database is to enforce schema, transactions, and query speed — none of which were the bottleneck. The bottleneck was *adoption by the second user*. A database wouldn't have solved that.

### Airtable

Strong contender. Has a native API, formulas, and per-row permissions. The deal-breakers were:

- Pricing — Airtable's free tier doesn't allow the volume of API operations we'd need, and the paid tiers start at USD 20/user/month.
- The "API key per workspace" model doesn't fit a single-developer/two-user setup as cleanly as a service account does on Google Cloud.

### Notion

Rejected. The API was, at the time of the decision, too rate-limited for our write volume, and the data model (databases as pages) is awkward for tabular financial data.

### Coda / Baserow / others

Considered briefly. None offered a clear advantage over Google Sheets given the operator (me) already had years of experience with Sheets and a Google Cloud project.

## Lessons referenced

- L8 — first observed the limit of local `.xlsx` (the second user couldn't edit from their phone).
- L37 — first Sheets API quota hit during development (a tight loop wrote 800 cells in 60 seconds).
- L45 — verify-on-use pattern introduced (ADR-002).
- L98 — Apps Script daily backup added.
- L160 — bank literal balance > our derived formula (separate but related: trust the source the user trusts).

## Migration notes (for posterity)

The migration took 3 working days:

| Day | What |
|---|---|
| 1 | Build `atlas/sheets/operations.py` with signatures matching `atlas/excel_io.py`. Wire `atlas/db.py` to route by env var. Unit tests for each new function. |
| 2 | Data migration: read every sheet of the master `.xlsx`, push to Google Sheets via batchUpdate. Run integration tests against the new backend. Validate KPIs (total debt, total income, projection) cell-for-cell against the xlsx baseline. |
| 3 | Deploy to Cloud Run with `ATLAS_BACKEND=sheets`. Keep the xlsx code path warm as rollback. Validate live with real bot operations. |

The reason it took 3 days and not 3 weeks: the dispatcher pattern (ADR-001) was already in place from R2.1. Every caller in the codebase went through `atlas.db`; not a single caller knew or cared what the backend was. The migration was a backend swap, not a rewrite.
