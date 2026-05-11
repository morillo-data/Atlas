# ADR-001 · Sheets-first dispatcher pattern

**Status:** Accepted · **Date:** 2026-03-20 · **Supersedes:** —

## Context

ATLAS started as a single-user system with a local `.xlsx` file as the source of truth. Read and write operations were direct calls to `openpyxl` from any module that needed data: the bot, the daily journal logic, the projection calculator, the audit script, etc.

By the time we had ~20 call sites scattered across the codebase, the cost of any change to the storage backend was prohibitive. Specifically: migrating from local `.xlsx` to Google Sheets — a migration we knew we needed within a few months to enable two-user editing — looked like a multi-week rewrite touching every module.

## Decision

Introduce a single dispatcher module, `atlas/db.py`, that exposes a stable interface of ~19 functions (`read_caja()`, `update_saldo_deuda(id, value)`, `append_gasto(...)`, etc.). Every caller goes through the dispatcher. The dispatcher reads an environment variable (`ATLAS_BACKEND`) and routes to the appropriate implementation module.

```python
def update_saldo_deuda(deuda_id: int, nuevo_saldo: float) -> dict:
    backend = config.backend()
    if backend == "sheets":
        return sheets_ops.update_saldo_deuda(deuda_id, nuevo_saldo)
    elif backend == "xlsx":
        return excel_io.update_saldo_deuda(deuda_id, nuevo_saldo)
    raise ConfigError(f"Unknown backend: {backend}")
```

No caller touches `atlas/sheets/` or `atlas/excel_io.py` directly. The dispatcher is the only public interface.

## Consequences

### Positive

- **The Sheets migration took 3 days, not 3 weeks.** Day 1: build `atlas/sheets/operations.py` with matching signatures. Day 2: migrate the data + run tests. Day 3: deploy with `ATLAS_BACKEND=sheets`. The xlsx code path stayed warm as a rollback option.
- **Single chokepoint for cross-cutting concerns.** Audit logging, idempotency keys, schema validation, and op_id propagation all live in or are invoked from the dispatcher. None of this has to be threaded through 20+ call sites.
- **Testability.** Tests can swap the backend by setting the env var. The same test suite exercises both paths if both are present.

### Negative

- **One extra indirection** for every operation. Negligible in practice but real in principle — a junior reader of the code sees `atlas.db.update_X` and has to look up where the implementation lives.
- **Risk of dispatcher drift.** If a contributor adds a function to `atlas/sheets/operations.py` and forgets to wire it into the dispatcher, the function is invisible to callers. Mitigation: a test asserts that every public function in the backend modules is exposed by the dispatcher.

### Neutral

- **The dispatcher is not a generalized abstraction.** It's deliberately a list of functions with concrete signatures, not an ORM. Adding a new operation requires editing the dispatcher. This is the correct cost for the size of the system.

## Alternatives considered

- **No dispatcher, direct calls everywhere.** Rejected for the migration cost reason above.
- **Full ORM-like abstraction** (e.g. SQLAlchemy-style models with a backend adapter). Rejected as massive overkill for a 19-function surface area.
- **Adapter pattern with a `Backend` ABC and two implementations.** Considered, but the dispatcher is simpler and matches the way Python codebases are typically structured. The ABC version is more "correct" OOP but harder to read.

## Lessons referenced

- L8 — backend coupling discovered when first sheets-only feature was attempted in R1.x.
- L11-L14 — naming conventions for dispatcher functions (always `verb_noun_qualifier`).
