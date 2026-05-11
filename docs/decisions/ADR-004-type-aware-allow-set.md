# ADR-004 · Type-aware allow-set for statement updates

**Status:** Accepted · **Date:** 2026-05-04 · **Related:** ADR-002, ADR-003

## Context

In R2.3 we added a flow for parsing a credit card statement (PDF) and applying the parsed values to the matching debt. The first implementation used a generic update function that wrote every field the parser produced into the corresponding column on the `04_DEUDAS` sheet.

This worked correctly for credit cards. It silently corrupted fixed-installment loans.

The root cause: a credit card "statement" and a loan "statement" mean different things in the underlying contract. A credit card statement contains *current state* (balance, this period's minimum, this period's payment due date). A loan statement contains *the unchanging contract terms* (the fixed installment amount, the maturity date, the rate) plus a current balance.

When the generic update function wrote the fields it found on a loan statement, it overwrote the *contractual* due date with this month's *payment* due date — which moved every subsequent month's due date by however many days the bank's reporting cycle was off. This was caught at the next month's projection because the projected payment dates were wrong, but a less alert user would have missed it.

This was the bug that produced lesson L231 — a class of error that can't be prevented by tests alone (the test exercised credit cards, where the behavior is correct). It's prevented by making the *contract* explicit at the type level.

## Decision

`atlas/estados_cuenta.apply_update` enforces a **type-aware allow-set**: each debt type has a hard-coded set of columns that are allowed to be written from a statement parse. Columns outside the allow-set are silently dropped from the update payload, and a warning is logged.

```python
ALLOW_SETS = {
    "TC": {       # credit card
        "saldo",                  # column H
        "fecha_corte",            # column V
        "fecha_limite_pago",      # column W
    },
    "LINEA": {    # line of credit
        "fecha_limite_pago",      # column W
        "cuota_actual",           # column P
    },
    "PRESTAMO": { # fixed-installment loan
        "saldo",                  # column H
        "cuotas_pagadas",         # column D
        "cuota_fija",             # column O
    },
    "TBD": {      # unclassified — strict fallback
        "saldo",
        "cuotas_pagadas",
    },
}

def apply_update(debt: Debt, parsed: dict) -> dict:
    allow = ALLOW_SETS[debt.tipo]
    filtered = {k: v for k, v in parsed.items() if k in allow}
    dropped = {k: v for k, v in parsed.items() if k not in allow}

    if dropped:
        log.warning(
            "Dropped fields outside allow-set for debt #%d (tipo=%s): %s",
            debt.id, debt.tipo, list(dropped.keys()),
        )

    return _write(debt.id, filtered)
```

The taxonomy `{TC, LINEA, PRESTAMO, TBD}` is stored in the `tipo` column of `04_DEUDAS` and is **not** inferred from the bank or the debt name. It is set explicitly by a human when the debt is created.

## Consequences

### Positive

- **The class of bug from L231 cannot recur.** A statement parse for a fixed-installment loan that includes a `fecha_limite_pago` field is filtered before it touches the cell.
- **The taxonomy makes the *intent* of each debt explicit.** Looking at a debt's `tipo` column is now informative — "is this credit-card-like or loan-like?" is a question the system can answer.
- **The allow-set is auditable.** Any contributor adding a new debt type or a new field has to update one place in the codebase and one test.

### Negative

- **The taxonomy is rigid.** A future hybrid product (e.g. a credit line that converts to fixed installments on demand) wouldn't fit cleanly. The `TBD` fallback exists for this case but is intentionally minimal.
- **Silent drops are silent.** A warning is logged, but the user is not told that some parsed fields were ignored. We considered surfacing this in the preview-confirm message (ADR-003) and decided against it — it's noise for the common case. If the warning rate ever climbs, we revisit.

### Neutral

- **Doesn't validate values.** The allow-set says *which* fields can be written, not *what values are valid*. A negative balance, for example, would pass the allow-set and be caught by a separate value validator. The two concerns are deliberately separated.

## Alternatives considered

- **Subclasses per debt type.** Pure OOP solution: a `CreditCard` class and a `Loan` class with different `apply_update` methods. Considered, but the debt is fundamentally a row in a sheet, not an object with behavior. The allow-set is the same information in a more direct form.
- **Implicit type detection from the parsed statement.** "If the parse includes a credit limit, this is a credit card." Rejected because it makes the type implicit and fragile — a statement layout change at the bank could flip the inferred type silently.
- **No allow-set, validate fields at write time.** Equivalent in effect but spreads the logic across every column's validator. The allow-set is the same information in one place.

## Lessons referenced

- L231 — initial bug observation (loan due date silently corrupted).
- L249-L260 — the iteration history of the allow-set, including a rollback that reactivated a related bug and the subsequent introduction of regression tests that catch it.

## See also

- ADR-003 — preview-confirm. ADR-004 protects against the case where the user *did* confirm but the parse included fields that should not have been allowed in the first place.
