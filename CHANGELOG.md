# Changelog

All notable changes to this project. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Planned
- Dedicated runtime service account with minimum privileges
- Test coverage to 80%+
- CI/CD via GitHub Actions on push to main

---

## [R2.3] — Schema bump and type-aware allow-set

**Date:** 2026-05-04

### Added
- `Numero_Producto` column on `04_DEUDAS` (column AI) — explicit product number for matching Vision-parsed statements to debts. Schema version bumped to `2.1.0`.
- **Type-aware allow-set in `atlas/estados_cuenta`** ([ADR-004](docs/decisions/ADR-004-type-aware-allow-set.md)). Statement updates now respect the debt taxonomy:
  - `TC` (credit card): balance + statement date + payment date
  - `LINEA` (line of credit): payment date + installment amount
  - `PRESTAMO` (fixed-installment loan): balance + installments paid + fixed installment
  - `TBD` (unclassified): strict fallback (balance + installments only)
- Rollback ladder formalized: 4 Cloud Run revisions kept warm at all times.

### Changed
- `atlas/db.py` dispatch table extended to 19 functions.
- `audit_log` is now an instance method of `SheetsOperations`, not a top-level function.

### Fixed
- Statement update flow no longer silently writes contractual fields on fixed-installment loans. The class of bug that prompted ADR-004.

### Engineering notes
- 50/50 unit tests passing across 6 suites.
- Deployment cadence: ~3 production deploys per week, rollback path validated weekly.

---

## [R2.2] — Sheets-first migration complete

**Date:** 2026-04-15

### Added
- `atlas/sheets/` package: `client.py`, `operations.py`, `retry.py`, `schema.py`.
- `ATLAS_BACKEND` env var routing in `atlas/db.py`.
- Apps Script daily backup trigger (23:00 local time).

### Changed
- **Source of truth migrated from local `.xlsx` to Google Sheets** ([ADR-005](docs/decisions/ADR-005-google-sheets-as-source-of-truth.md)).
- Migration completed in 3 days end-to-end, courtesy of the dispatcher pattern already being in place from R2.1.
- Cloud Run service spec: cpu=2, mem=2Gi, concurrency=1.

### Removed
- `atlas/excel_io.py` is retained as legacy reference but no caller exercises it. The dispatcher raises `NotImplementedError` if `ATLAS_BACKEND=xlsx` is set.

---

## [R2.1] — Dispatcher introduced

**Date:** 2026-03-20

### Added
- `atlas/db.py` dispatcher with stable function signatures ([ADR-001](docs/decisions/ADR-001-sheets-first-dispatcher.md)).
- Verify-on-use pattern for every write operation ([ADR-002](docs/decisions/ADR-002-verify-on-use.md)).
- Append-only `09_AUDIT` log with idempotency keys (200-row dedup window).

### Changed
- All callers (bot, scripts, tests) now go through `atlas.db` instead of touching `atlas/excel_io.py` directly. This was the foundation for the R2.2 backend migration.

---

## [R2.0] — Vision API integration

**Date:** 2026-02-10

### Added
- `atlas/vision.py` — Anthropic Claude Vision parser for bank statements (PDF and photo).
- **Preview-confirm flow** for every Vision-driven update ([ADR-003](docs/decisions/ADR-003-preview-confirm-vision.md)).
- `atlas/balance_app.py` — multi-update from a single in-app banking screenshot.

### Engineering notes
- This release was the inflection point. Before R2.0 the user had to type every balance manually. After R2.0 the user sends a photo and confirms a preview.

---

## [R1.0] — Initial working version

**Date:** 2025-12-01

### Added
- Telegram bot with two authorized users.
- Local `.xlsx` as source of truth.
- Basic CRUD on debts, income, fixed expenses, daily journal.
- Manual data entry only.

### Notes
- This version was production for two months. It worked but didn't scale: the user fatigue from typing balances killed adoption by the second user.

---

## Conventions

- **R-series** (R1.0, R2.0, R2.1, ...) tracks **architectural** releases — major capability changes or backend migrations.
- **Lessons learned** (L1, L2, ..., L260+) are an internal numbering used in commit messages and ADRs to reference specific decisions. They are not formal release tags.
- **Rules** (R1-R25) are codified invariants enforced by tests and code review.

## Versioning the schema

The data schema (Google Sheets structure) is versioned independently of the application code in `10_METADATA.schema_version`. The application checks the schema version at startup and refuses to run if it doesn't match the expected version.

| Schema version | Notes |
|---|---|
| 1.0.0 | Initial 11-tab structure (R1.0) |
| 2.0.0 | Added `09_AUDIT` and `10_METADATA` tabs (R2.1) |
| 2.1.0 | Added `Numero_Producto` column on `04_DEUDAS` (R2.3) |
