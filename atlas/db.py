"""
atlas.db — sheets-first dispatcher.

This module is the only public interface for reading and writing the
master data. Every caller (the bot, the projection scripts, the tests)
goes through here.

Internally, each function checks `config.backend()` and routes to the
appropriate implementation. Today the only supported backend is "sheets";
the xlsx path is retained as a legacy reference and raises if invoked.

The dispatcher exposes 19 functions covering:

  - Reads:      read_caja, read_deudas, read_deuda_by_id,
                read_ingresos_recurrentes, read_gastos_fijos,
                read_proyeccion, read_kpis, read_config_value
  - Writes:     append_gasto, append_ingreso, update_saldo_deuda,
                update_cuotas_pagadas, update_config_value,
                clear_minimo_tc, set_titular
  - Maintenance: audit_recent, schema_version, verify_schema

ADR-001 (docs/decisions/) documents the design choice.
"""

from __future__ import annotations

import logging
from typing import Any

from atlas import config
from atlas.sheets import operations as sheets_ops

log = logging.getLogger(__name__)


# ============================================================
# Reads
# ============================================================

def read_caja() -> float:
    """Current cash position from 01_CONFIG."""
    _require_sheets()
    return sheets_ops.read_caja()


def read_deudas() -> list[dict[str, Any]]:
    """All debts as a list of dicts. Excludes payroll-deducted from cash calcs."""
    _require_sheets()
    return sheets_ops.read_deudas()


def read_deuda_by_id(deuda_id: int) -> dict[str, Any]:
    """Read a single debt by its row ID. Raises if not found."""
    _require_sheets()
    return sheets_ops.read_deuda_by_id(deuda_id)


def read_ingresos_recurrentes() -> list[dict[str, Any]]:
    """Monthly recurring income from 02_INGRESOS_RECURRENTES."""
    _require_sheets()
    return sheets_ops.read_ingresos_recurrentes()


def read_gastos_fijos() -> list[dict[str, Any]]:
    """Fixed monthly expenses from 05_GASTOS_FIJOS."""
    _require_sheets()
    return sheets_ops.read_gastos_fijos()


def read_proyeccion() -> list[dict[str, Any]]:
    """12-month projection from 08_RESUMEN (read-only, formula-driven)."""
    _require_sheets()
    return sheets_ops.read_proyeccion()


def read_kpis() -> dict[str, float]:
    """Top-level KPIs: cash, total debt, total income, etc."""
    _require_sheets()
    return sheets_ops.read_kpis()


def read_config_value(key: str) -> Any:
    """Read a named value from 01_CONFIG. Use this instead of cell refs."""
    _require_sheets()
    return sheets_ops.read_config_value(key)


# ============================================================
# Writes
# ============================================================

def append_gasto(
    date: str,
    person: str,
    category: str,
    vendor: str,
    amount: float,
    notes: str = "",
    op_id: str | None = None,
) -> dict[str, Any]:
    """Append a row to 07_DIARIO. Verifies on use. Audits the operation."""
    _require_sheets()
    return sheets_ops.append_gasto(
        date=date,
        person=person,
        category=category,
        vendor=vendor,
        amount=amount,
        notes=notes,
        op_id=op_id,
    )


def append_ingreso(
    date: str,
    person: str,
    concept: str,
    amount: float,
    recurring: bool = False,
    op_id: str | None = None,
) -> dict[str, Any]:
    """Append income to 02_INGRESOS_RECURRENTES or 03_INGRESOS_EVENTOS."""
    _require_sheets()
    return sheets_ops.append_ingreso(
        date=date,
        person=person,
        concept=concept,
        amount=amount,
        recurring=recurring,
        op_id=op_id,
    )


def update_saldo_deuda(
    deuda_id: int,
    nuevo_saldo: float,
    op_id: str | None = None,
) -> dict[str, Any]:
    """Update the current balance of a debt. Verifies on use."""
    _require_sheets()
    return sheets_ops.update_saldo_deuda(
        deuda_id=deuda_id, nuevo_saldo=nuevo_saldo, op_id=op_id
    )


def update_cuotas_pagadas(
    deuda_id: int,
    nuevas_cuotas: int,
    op_id: str | None = None,
) -> dict[str, Any]:
    """Set the installments-paid count for a debt. Must be monotonic."""
    _require_sheets()
    return sheets_ops.update_cuotas_pagadas(
        deuda_id=deuda_id, nuevas_cuotas=nuevas_cuotas, op_id=op_id
    )


def update_config_value(key: str, value: Any, op_id: str | None = None) -> dict[str, Any]:
    """Update a named value in 01_CONFIG. Use this instead of cell refs."""
    _require_sheets()
    return sheets_ops.update_config_value(key=key, value=value, op_id=op_id)


def clear_minimo_tc(
    deuda_id: int,
    op_id: str | None = None,
) -> dict[str, Any]:
    """Clear the minimum payment cell for a credit card after settling it.

    The bank's API and our Sheet model both leave the minimum at 0 after
    a card has been paid + reused within the same cycle. This sets that
    state explicitly.
    """
    _require_sheets()
    return sheets_ops.clear_minimo_tc(deuda_id=deuda_id, op_id=op_id)


def set_titular(
    deuda_id: int,
    titular: str,
    op_id: str | None = None,
) -> dict[str, Any]:
    """Set the holder of a debt. Holder is immutable in normal operations.

    This function is the back door used only during initial debt creation
    or correcting a data-entry error. It logs a high-severity audit row.
    """
    _require_sheets()
    log.warning("set_titular called for debt #%d → '%s' (op_id=%s)",
                deuda_id, titular, op_id)
    return sheets_ops.set_titular(deuda_id=deuda_id, titular=titular, op_id=op_id)


# ============================================================
# Maintenance
# ============================================================

def audit_recent(limit: int = 50) -> list[dict[str, Any]]:
    """Return the most recent rows of 09_AUDIT."""
    _require_sheets()
    return sheets_ops.audit_recent(limit=limit)


def schema_version() -> str:
    """Return the schema version stored in 10_METADATA."""
    _require_sheets()
    return sheets_ops.schema_version()


def verify_schema() -> bool:
    """Verify the live Sheet schema matches the version the app expects.

    Called at application startup. Raises SchemaMismatchError if the
    versions differ. This catches the class of bug where someone bumped
    the schema in the Sheet but didn't redeploy the application.
    """
    _require_sheets()
    return sheets_ops.verify_schema()


# ============================================================
# Internal
# ============================================================

def _require_sheets() -> None:
    """Guard. The xlsx backend is no longer supported in production."""
    b = config.backend()
    if b != "sheets":
        raise NotImplementedError(
            f"Backend '{b}' is not supported. Set ATLAS_BACKEND=sheets."
        )
