"""
atlas.estados_cuenta — apply a parsed bank statement to the data layer.

This module is where the type-aware allow-set lives (ADR-004 / R23).

The flow:
  1. Vision parser produces a ParsedStatement (atlas.vision).
  2. We match it to a debt in 04_DEUDAS by product number.
  3. We filter the parsed fields by the debt's type (allow-set).
  4. We write only the allowed fields.

The allow-set prevents a class of bug observed in early R2.3 where a
generic "update from statement" function silently corrupted fixed-
installment loans by overwriting their contractual due dates with this
month's payment due dates.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from atlas import db
from atlas.vision import ParsedStatement

log = logging.getLogger(__name__)


# ============================================================
# Allow-sets by debt type (R23 v4)
# ============================================================
# Each set lists the *logical* field names that may be written from a
# statement parse. Anything else is silently dropped with a warning.

ALLOW_SETS: dict[str, set[str]] = {
    "TC": {                       # credit card
        "balance",
        "statement_date",
        "payment_due_date",
    },
    "LINEA": {                    # line of credit
        "payment_due_date",
        "cuota_actual",
    },
    "PRESTAMO": {                 # fixed-installment loan
        "balance",
        "cuotas_pagadas",
        "cuota_fija",
    },
    "TBD": {                      # strict fallback for unclassified debts
        "balance",
        "cuotas_pagadas",
    },
}


# ============================================================
# Public API
# ============================================================

@dataclass
class StatementUpdateResult:
    debt_id: int
    fields_applied: dict[str, Any]
    fields_dropped: dict[str, Any]
    op_id: str


def apply_statement(
    parsed: ParsedStatement,
    op_id: str | None = None,
) -> StatementUpdateResult:
    """Apply a parsed statement to the matched debt.

    Caller (the bot) is responsible for the preview-confirm flow.
    This function should only be called after the user has confirmed.
    """
    debt = _match_debt(parsed.product_number)
    if not debt:
        raise NoMatchError(f"No debt matched product '{parsed.product_number}'")

    tipo = debt["tipo"]
    if tipo not in ALLOW_SETS:
        log.warning("Unknown debt type '%s' for debt #%d, falling back to TBD",
                    tipo, debt["id"])
        tipo = "TBD"

    allow = ALLOW_SETS[tipo]
    candidate = _candidate_fields(parsed)
    filtered = {k: v for k, v in candidate.items() if k in allow and v is not None}
    dropped = {k: v for k, v in candidate.items() if k not in allow or v is None}

    if dropped:
        log.info(
            "Dropped fields outside allow-set for debt #%d (tipo=%s): %s",
            debt["id"], tipo, list(dropped.keys()),
        )

    op_id = op_id or _new_op_id()
    _write_filtered(debt["id"], filtered, op_id=op_id)

    return StatementUpdateResult(
        debt_id=debt["id"],
        fields_applied=filtered,
        fields_dropped=dropped,
        op_id=op_id,
    )


# ============================================================
# Internals
# ============================================================

def _match_debt(product_number: str) -> dict[str, Any] | None:
    """Match by Numero_Producto suffix. Returns the first match or None.

    The Numero_Producto column was added in R2.3 (L236) specifically to
    enable robust matching. Before that, matching was done by guessing
    from the acreedor + last 4 digits, which was brittle.
    """
    deudas = db.read_deudas()
    for d in deudas:
        if _matches_product(d.get("numero_producto", ""), product_number):
            return d
    return None


def _matches_product(stored: str, parsed: str) -> bool:
    """Loose suffix match. The Vision parser may return different lengths."""
    if not stored or not parsed:
        return False
    s = "".join(c for c in stored if c.isdigit())
    p = "".join(c for c in parsed if c.isdigit())
    if not s or not p:
        return False
    return s.endswith(p) or p.endswith(s)


def _candidate_fields(parsed: ParsedStatement) -> dict[str, Any]:
    """Extract logical field names from a ParsedStatement."""
    return {
        "balance": parsed.balance,
        "statement_date": parsed.statement_date,
        "payment_due_date": parsed.payment_due_date,
        # The following are computed/derived in some bank's statements
        # but are not always present:
        "cuotas_pagadas": None,
        "cuota_actual": None,
        "cuota_fija": None,
    }


def _write_filtered(debt_id: int, fields: dict[str, Any], op_id: str) -> None:
    """Write only the fields in the (already allow-set-filtered) dict."""
    if "balance" in fields:
        db.update_saldo_deuda(debt_id, fields["balance"], op_id=op_id)
    if "cuotas_pagadas" in fields:
        db.update_cuotas_pagadas(debt_id, fields["cuotas_pagadas"], op_id=op_id)
    # Other writes are stubbed in this public version. The full
    # implementation handles statement_date, payment_due_date,
    # cuota_actual, and cuota_fija — each with its own verify-on-use.


def _new_op_id() -> str:
    import uuid
    return uuid.uuid4().hex[:12]


# ============================================================
# Exceptions
# ============================================================

class NoMatchError(Exception):
    """Raised when a parsed statement cannot be matched to any known debt."""
    pass
