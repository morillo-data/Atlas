"""
atlas.sheets.operations — Sheets-backed implementation of the data layer.

Implements every function exposed by atlas.db. Each write performs a
read-back (verify-on-use, ADR-002) and appends to the audit log.

The audit_log method is intentionally an instance method, not a top-level
function. Calling it without a SheetsOperations instance is a programming
error caught at type-check time.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from atlas.sheets.client import SheetsClient
from atlas.sheets.retry import with_retry

log = logging.getLogger(__name__)

# ============================================================
# Schema invariants
# ============================================================

# Columns whose values are computed by Sheet formulas. NEVER written by the bot.
COLUMNAS_FORMULA = {"I", "K", "M", "P", "R", "S", "T", "U", "AD", "AE"}

# Column with the append-only notes/audit-trail per debt row.
COL_NOTAS = "AF"

# Column tracking installments paid. Increment-only.
COL_CUOTAS_PAGADAS = "D"

# Column for the current minimum payment.
COL_PAGO_MINIMO = "O"

# Idempotency window: how far back to look for duplicate op_ids.
AUDIT_DEDUP_WINDOW_DEFAULT = 200

# Tolerance for verify-on-use on float values.
VERIFY_TOLERANCE = 0.01

# How many times to retry a verification read on append (eventual consistency).
APPEND_VERIFY_RETRIES = 3
APPEND_VERIFY_DELAY_MS = 200


# ============================================================
# Exceptions
# ============================================================

class WriteVerificationError(Exception):
    """Raised when a post-write read-back does not match the intended value."""

    def __init__(self, cell: str, expected: Any, actual: Any):
        self.cell = cell
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"Write verification failed at {cell}: "
            f"expected={expected!r}, actual={actual!r}"
        )


class SchemaMismatchError(Exception):
    """Raised when the Sheet's schema version doesn't match what the app expects."""
    pass


# ============================================================
# Main operations class
# ============================================================

class SheetsOperations:
    """Encapsulates all Sheet read/write operations.

    A single instance is created per request in production and shared.
    The instance owns the Sheets API client and the audit context.
    """

    def __init__(self, client: SheetsClient | None = None):
        self.client = client or SheetsClient.default()

    # ----------------------------------------
    # Reads
    # ----------------------------------------

    @with_retry()
    def read_caja(self) -> float:
        raw = self.client.values_get("01_CONFIG!B2")
        return float(raw)

    @with_retry()
    def read_deudas(self) -> list[dict[str, Any]]:
        rows = self.client.values_get_range("04_DEUDAS!A2:AI100")
        return [self._row_to_deuda(r) for r in rows if r and r[0]]

    @with_retry()
    def read_deuda_by_id(self, deuda_id: int) -> dict[str, Any]:
        row = self._row_for_debt(deuda_id)
        raw = self.client.values_get_range(f"04_DEUDAS!A{row}:AI{row}")
        if not raw or not raw[0]:
            raise ValueError(f"Debt #{deuda_id} not found")
        return self._row_to_deuda(raw[0])

    @with_retry()
    def read_kpis(self) -> dict[str, float]:
        cells = self.client.values_get_range("01_CONFIG!B2:B10")
        keys = ["caja", "buffer_7d", "burn_real", "tipo_cambio",
                "total_deuda", "total_sobregiros", "total_gastos_fijos",
                "total_ingresos_recurrentes", "schema_version"]
        return dict(zip(keys, cells))

    @with_retry()
    def read_config_value(self, key: str) -> Any:
        row = self._row_for_config_key(key)
        return self.client.values_get(f"01_CONFIG!B{row}")

    # ----------------------------------------
    # Writes — every write calls verify_on_use and audit_log
    # ----------------------------------------

    def update_saldo_deuda(
        self,
        deuda_id: int,
        nuevo_saldo: float,
        op_id: str | None = None,
    ) -> dict[str, Any]:
        op_id = op_id or self._new_op_id()
        row = self._row_for_debt(deuda_id)
        cell = f"04_DEUDAS!H{row}"

        before = self._read_cell_float(cell)
        self._write_cell(cell, nuevo_saldo)
        self._verify_on_use(cell, nuevo_saldo)

        self.audit_log(
            op="update_saldo_deuda",
            sheet="04_DEUDAS",
            range=cell,
            before=before,
            after=nuevo_saldo,
            op_id=op_id,
            notes=f"debt_id={deuda_id}",
        )
        return {"ok": True, "cell": cell, "value": nuevo_saldo, "op_id": op_id}

    def update_cuotas_pagadas(
        self,
        deuda_id: int,
        nuevas_cuotas: int,
        op_id: str | None = None,
    ) -> dict[str, Any]:
        op_id = op_id or self._new_op_id()
        row = self._row_for_debt(deuda_id)
        cell = f"04_DEUDAS!{COL_CUOTAS_PAGADAS}{row}"

        before = self._read_cell_int(cell)
        if nuevas_cuotas < before:
            raise ValueError(
                f"Installments-paid must be monotonic: cannot decrement "
                f"from {before} to {nuevas_cuotas} on debt #{deuda_id}"
            )

        self._write_cell(cell, nuevas_cuotas)
        self._verify_on_use(cell, nuevas_cuotas)

        self.audit_log(
            op="update_cuotas_pagadas",
            sheet="04_DEUDAS",
            range=cell,
            before=before,
            after=nuevas_cuotas,
            op_id=op_id,
        )
        return {"ok": True, "cell": cell, "value": nuevas_cuotas, "op_id": op_id}

    def append_gasto(
        self,
        date: str,
        person: str,
        category: str,
        vendor: str,
        amount: float,
        notes: str = "",
        op_id: str | None = None,
    ) -> dict[str, Any]:
        op_id = op_id or self._new_op_id()
        row_data = [date, person, category, vendor, amount, notes, op_id]
        self._append_row("07_DIARIO", row_data)

        # Verify append: read last row, confirm op_id matches
        self._verify_append_op_id("07_DIARIO", op_id_col=6, op_id=op_id)

        self.audit_log(
            op="append_gasto",
            sheet="07_DIARIO",
            range="(append)",
            before=None,
            after=row_data,
            op_id=op_id,
        )
        return {"ok": True, "op_id": op_id, "amount": amount}

    def clear_minimo_tc(self, deuda_id: int, op_id: str | None = None) -> dict[str, Any]:
        op_id = op_id or self._new_op_id()
        row = self._row_for_debt(deuda_id)
        cell = f"04_DEUDAS!{COL_PAGO_MINIMO}{row}"

        before = self._read_cell_float(cell)
        self._write_cell(cell, 0)
        self._verify_on_use(cell, 0)

        self.audit_log(
            op="clear_minimo_tc",
            sheet="04_DEUDAS",
            range=cell,
            before=before,
            after=0,
            op_id=op_id,
        )
        return {"ok": True, "cell": cell, "value": 0, "op_id": op_id}

    # ----------------------------------------
    # Audit
    # ----------------------------------------

    def audit_log(
        self,
        op: str,
        sheet: str,
        range: str,
        before: Any,
        after: Any,
        op_id: str,
        notes: str = "",
    ) -> None:
        """Append an audit row. Dedups against the recent window by op_id.

        Note: this is an *instance method* on purpose. The previous design
        exposed it as a top-level function and we discovered a class of
        bugs where modules called audit_log() without instance context
        and the operation succeeded silently without auditing. Forcing
        an instance makes that error impossible.
        """
        # Dedup check
        recent = self._recent_audit_op_ids(AUDIT_DEDUP_WINDOW_DEFAULT)
        if op_id in recent:
            log.warning("Audit dedup hit: op_id=%s already logged", op_id)
            return

        idem_key = f"{op}|{sheet}|{range}|{op_id}"
        row = [
            self._now_iso(),
            "system",
            op,
            sheet,
            range,
            str(before) if before is not None else "",
            str(after) if after is not None else "",
            "atlas.sheets.operations",
            op_id,
            idem_key,
            notes,
        ]
        self._append_row("09_AUDIT", row)

    # ----------------------------------------
    # Schema
    # ----------------------------------------

    def schema_version(self) -> str:
        return self.client.values_get("10_METADATA!B2")

    def verify_schema(self) -> bool:
        from atlas import config
        expected = config.schema_version()
        actual = self.schema_version()
        if actual != expected:
            raise SchemaMismatchError(
                f"Schema mismatch: expected {expected}, sheet has {actual}. "
                f"Either redeploy with SCHEMA_VERSION={actual} or bump the sheet."
            )
        return True

    # ----------------------------------------
    # Internals
    # ----------------------------------------

    def _row_for_debt(self, deuda_id: int) -> int:
        # Debts live in rows 2..N of 04_DEUDAS, ID in column A.
        # We rely on the invariant that debts are not reordered.
        return deuda_id + 1

    def _row_for_config_key(self, key: str) -> int:
        # Simplified: config keys are in fixed rows. In production, a
        # named-range lookup is used.
        mapping = {"caja": 2, "buffer_7d": 3, "burn_real": 4, "tipo_cambio": 5}
        return mapping[key]

    def _row_to_deuda(self, row: list[Any]) -> dict[str, Any]:
        # Sanitized: the real implementation maps 35 columns. Demo schema.
        if len(row) < 9:
            row = row + [""] * (9 - len(row))
        return {
            "id": int(row[0]) if row[0] else None,
            "acreedor": row[1],
            "producto": row[2],
            "cuotas_pagadas": int(row[3]) if row[3] else 0,
            "tipo": row[4],
            "moneda": row[5],
            "titular": row[6],
            "saldo": float(row[7]) if row[7] else 0.0,
            "auto_debito": row[8] == "SI",
        }

    def _new_op_id(self) -> str:
        return uuid.uuid4().hex[:12]

    def _now_iso(self) -> str:
        from datetime import datetime
        return datetime.utcnow().isoformat(timespec="seconds") + "Z"

    @with_retry()
    def _read_cell_float(self, cell: str) -> float:
        raw = self.client.values_get(cell)
        return float(raw) if raw not in (None, "") else 0.0

    @with_retry()
    def _read_cell_int(self, cell: str) -> int:
        raw = self.client.values_get(cell)
        return int(raw) if raw not in (None, "") else 0

    @with_retry()
    def _write_cell(self, cell: str, value: Any) -> None:
        self.client.values_update(cell, value)

    def _verify_on_use(self, cell: str, expected: Any) -> None:
        """Read the cell back and assert it matches the intended value."""
        actual = self.client.values_get(cell)
        try:
            if isinstance(expected, (int, float)):
                if abs(float(actual) - float(expected)) > VERIFY_TOLERANCE:
                    raise WriteVerificationError(cell, expected, actual)
            else:
                if str(actual) != str(expected):
                    raise WriteVerificationError(cell, expected, actual)
        except (TypeError, ValueError):
            raise WriteVerificationError(cell, expected, actual)

    @with_retry()
    def _append_row(self, sheet: str, row: list[Any]) -> None:
        self.client.values_append(f"{sheet}!A:Z", [row])

    def _verify_append_op_id(self, sheet: str, op_id_col: int, op_id: str) -> None:
        """For appends, verify the last row contains the expected op_id.

        The Sheets API has eventual-consistency on append, so we retry
        a few times with a short delay before declaring failure.
        """
        col_letter = chr(ord("A") + op_id_col)
        for attempt in range(APPEND_VERIFY_RETRIES):
            rows = self.client.values_get_range(f"{sheet}!{col_letter}:{col_letter}")
            if rows and rows[-1] and rows[-1][0] == op_id:
                return
            time.sleep(APPEND_VERIFY_DELAY_MS / 1000)

        raise WriteVerificationError(
            f"{sheet} (last row, {col_letter})",
            expected=op_id,
            actual="<not found after retries>",
        )

    def _recent_audit_op_ids(self, n: int) -> set[str]:
        rows = self.client.values_get_range(f"09_AUDIT!I:I")  # op_id column
        return {r[0] for r in rows[-n:] if r and r[0]}


# ============================================================
# Module-level convenience (delegates to a default instance)
# ============================================================
# These mirror the dispatcher signature so atlas/db.py can import them
# as top-level functions. They create an SheetsOperations on demand.

_default_ops: SheetsOperations | None = None


def _ops() -> SheetsOperations:
    global _default_ops
    if _default_ops is None:
        _default_ops = SheetsOperations()
    return _default_ops


def read_caja() -> float: return _ops().read_caja()
def read_deudas() -> list[dict[str, Any]]: return _ops().read_deudas()
def read_deuda_by_id(deuda_id: int) -> dict[str, Any]: return _ops().read_deuda_by_id(deuda_id)
def read_kpis() -> dict[str, float]: return _ops().read_kpis()
def read_config_value(key: str): return _ops().read_config_value(key)
def schema_version() -> str: return _ops().schema_version()
def verify_schema() -> bool: return _ops().verify_schema()
def audit_recent(limit: int = 50): return _ops().client.values_get_range(f"09_AUDIT!A:K")[-limit:]


def update_saldo_deuda(deuda_id: int, nuevo_saldo: float, op_id: str | None = None):
    return _ops().update_saldo_deuda(deuda_id, nuevo_saldo, op_id)


def update_cuotas_pagadas(deuda_id: int, nuevas_cuotas: int, op_id: str | None = None):
    return _ops().update_cuotas_pagadas(deuda_id, nuevas_cuotas, op_id)


def append_gasto(date, person, category, vendor, amount, notes="", op_id=None):
    return _ops().append_gasto(date, person, category, vendor, amount, notes, op_id)


def clear_minimo_tc(deuda_id: int, op_id: str | None = None):
    return _ops().clear_minimo_tc(deuda_id, op_id)


# Placeholders for the rest of the dispatcher surface (sanitized stubs):
def read_ingresos_recurrentes() -> list[dict[str, Any]]: return []
def read_gastos_fijos() -> list[dict[str, Any]]: return []
def read_proyeccion() -> list[dict[str, Any]]: return []
def append_ingreso(*args, **kwargs): raise NotImplementedError("see atlas/sheets/operations.py")
def update_config_value(*args, **kwargs): raise NotImplementedError("see atlas/sheets/operations.py")
def set_titular(*args, **kwargs): raise NotImplementedError("see atlas/sheets/operations.py")
