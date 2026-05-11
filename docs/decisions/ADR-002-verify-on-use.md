# ADR-002 · Verify-on-use after every write

**Status:** Accepted · **Date:** 2026-03-22 · **Related:** ADR-001

## Context

The Google Sheets API has the following characteristics that make it different from a transactional database:

- `values_append` is eventually consistent. A row appended at T+0 may not be visible to a read at T+50ms, but is reliably visible at T+1s.
- `values_update` is synchronous but can return success while the actual cell write fails on the backend (rare, but observed in our error logs).
- There is no `UPDATE ... RETURNING` equivalent. A write returns metadata about the operation, not the new value of the cell.
- The Sheets API can throttle (HTTP 429) or hit a transient backend error (HTTP 500). Our retry layer handles these, but a "success" status after retries is not a guarantee that the value is what we expect.

The cost of a silent write failure to a financial ledger is high. The user runs `/pago_deuda id=2 monto=16402.19`, the bot replies "✓ logged," the projection now shows a lower balance — and the actual cell value is unchanged. The user discovers this only at the next month's reconciliation. By then they've made decisions based on the wrong number.

## Decision

Every write operation in `atlas/sheets/operations.py` performs a **read-back immediately after the write** and asserts that the cell value matches the intended value. If it doesn't, the operation raises `WriteVerificationError` before returning success to the caller.

```python
def update_saldo_deuda(self, deuda_id: int, nuevo_saldo: float):
    row = self._row_for_debt(deuda_id)
    cell = f"04_DEUDAS!H{row}"

    # 1) Write
    self.client.values_update(cell, nuevo_saldo)

    # 2) Verify (the load-bearing line of this ADR)
    actual = self.client.values_get(cell)
    if abs(float(actual) - nuevo_saldo) > 0.01:
        raise WriteVerificationError(
            cell=cell, expected=nuevo_saldo, actual=actual,
        )

    # 3) Audit
    self.audit_log(op="update_saldo_deuda", ...)
    return {"ok": True, "cell": cell, "value": nuevo_saldo}
```

For appends, the verification reads back the last row of the affected sheet and confirms its primary key matches the row we intended to append.

## Consequences

### Positive

- **Silent corruption is impossible.** The class of bug that the user discovers a month later cannot happen.
- **The audit log only ever reflects successful writes.** If verification fails, the audit row is not appended. This keeps the audit log a clean source of truth.
- **Useful diagnostic when verification fails.** The exception carries `cell`, `expected`, `actual` — enough to reproduce.

### Negative

- **An extra Sheets API call for every write** — roughly doubles the latency of write operations (from ~150ms to ~300ms end to end). Acceptable for a low-volume household system; would be a problem at scale.
- **Sheets API quota burn** is roughly 2x for writes. Free tier still comfortable at this volume (a few hundred operations per day).
- **Eventual-consistency edge case for appends.** A bare-metal append-then-read can occasionally not see the new row immediately. The implementation handles this by retrying the verification read up to 3 times with 200ms backoff before declaring failure.

### Neutral

- **Doesn't help with logical bugs.** If the application computes the *wrong* value and writes that, verify-on-use happily confirms the wrong value matches the intended (wrong) value. This pattern protects against transport-level corruption, not application-level errors. Tests catch those.

## Alternatives considered

- **Trust the API status code.** Rejected based on observed silent failures in error logs.
- **Periodic reconciliation job.** A nightly script that reads the entire Sheet and compares to the audit log. Considered as a complement (and we may add it), but it doesn't prevent the bad reply to the user in the moment.
- **Write to a staging area first, verify, then promote.** Overkill for the volume; adds complexity without removing any failure mode that verify-on-use doesn't already cover.

## Lessons referenced

- L29 — first observed silent write failure (cell update succeeded by HTTP status, actual value unchanged).
- L41 — verify-on-use pattern formalized after L29.
- L67 — three-retry policy added after observing append eventual-consistency in production.
