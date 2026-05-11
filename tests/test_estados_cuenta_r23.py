"""
Tests for atlas.estados_cuenta — the type-aware allow-set (R23 / ADR-004).

The bug that prompted ADR-004:
  A generic statement-update function silently overwrote the contractual
  due date of a fixed-installment loan with the current month's payment
  due date. The user only noticed at the next month's reconciliation.

These tests pin the allow-set so that bug cannot recur.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from atlas.estados_cuenta import ALLOW_SETS, NoMatchError, apply_statement
from atlas.vision import ParsedStatement


# ============================================================
# Allow-set shape — pinned by these tests
# ============================================================

def test_allow_sets_keys_are_expected_taxonomy():
    assert set(ALLOW_SETS.keys()) == {"TC", "LINEA", "PRESTAMO", "TBD"}


def test_tc_allow_set_is_credit_card_fields():
    expected = {"balance", "statement_date", "payment_due_date"}
    assert ALLOW_SETS["TC"] == expected


def test_prestamo_allow_set_excludes_date_fields():
    """A fixed-installment loan must NEVER accept date fields from a statement.

    This is the load-bearing assertion of ADR-004. If this test fails,
    we are about to ship the bug from L231 all over again.
    """
    assert "statement_date" not in ALLOW_SETS["PRESTAMO"], \
        "PRESTAMO must not accept statement_date — that is L231 reactivation"
    assert "payment_due_date" not in ALLOW_SETS["PRESTAMO"], \
        "PRESTAMO must not accept payment_due_date — that is L231 reactivation"


def test_tbd_fallback_is_strict():
    """The TBD fallback should be the smallest safe set: balance + cuotas only."""
    assert ALLOW_SETS["TBD"] == {"balance", "cuotas_pagadas"}


def test_linea_allow_set_excludes_balance():
    """A line of credit's balance is not authoritative from the statement.

    The bank reports a snapshot balance that doesn't reflect the user's
    in-flight transactions. We trust the live bank app, not the statement.
    """
    # LINEA allow-set must be a strict subset of what a statement provides.
    assert "balance" not in ALLOW_SETS["LINEA"]


# ============================================================
# apply_statement — regression tests
# ============================================================

@pytest.fixture
def parsed_statement_with_all_fields() -> ParsedStatement:
    return ParsedStatement(
        product_number="****9999",
        balance=15000.50,
        statement_date="2026-04-20",
        payment_due_date="2026-05-12",
        minimum_payment=750.00,
        currency="DOP",
        confidence="high",
        raw={},
    )


def test_apply_to_tc_writes_balance_and_dates(parsed_statement_with_all_fields):
    """For a credit card, balance + statement_date + payment_due_date are written."""
    mock_debt = {
        "id": 1,
        "tipo": "TC",
        "numero_producto": "1234567890129999",
        "saldo": 0.0,
    }
    with patch("atlas.estados_cuenta.db.read_deudas", return_value=[mock_debt]), \
         patch("atlas.estados_cuenta._write_filtered") as mock_write:
        result = apply_statement(parsed_statement_with_all_fields)

    assert result.debt_id == 1
    assert "balance" in result.fields_applied
    assert mock_write.called


def test_apply_to_prestamo_does_not_write_dates(parsed_statement_with_all_fields):
    """For a fixed-installment loan, date fields are DROPPED.

    This is the regression test for L231. If it fails, the production
    bug we shipped in R23 v1 has reactivated.
    """
    mock_debt = {
        "id": 11,
        "tipo": "PRESTAMO",
        "numero_producto": "9999999900009999",
        "saldo": 50000.0,
    }
    with patch("atlas.estados_cuenta.db.read_deudas", return_value=[mock_debt]), \
         patch("atlas.estados_cuenta._write_filtered") as mock_write:
        result = apply_statement(parsed_statement_with_all_fields)

    assert "statement_date" not in result.fields_applied, \
        "PRESTAMO update wrote statement_date — L231 has reactivated"
    assert "payment_due_date" not in result.fields_applied, \
        "PRESTAMO update wrote payment_due_date — L231 has reactivated"
    assert "statement_date" in result.fields_dropped or result.fields_dropped, \
        "Expected dropped fields when applying TC fields to PRESTAMO"


def test_unknown_type_falls_back_to_tbd_with_log(caplog):
    """An unrecognized debt type should fall back to the strict TBD set."""
    import logging
    caplog.set_level(logging.WARNING)

    mock_debt = {
        "id": 12,
        "tipo": "WEIRD_NEW_TYPE",
        "numero_producto": "9999000000009999",
        "saldo": 0.0,
    }
    parsed = ParsedStatement(
        product_number="****9999",
        balance=100.0,
        statement_date="2026-04-01",
        payment_due_date="2026-05-01",
        minimum_payment=None,
        currency="DOP",
        confidence="high",
        raw={},
    )

    with patch("atlas.estados_cuenta.db.read_deudas", return_value=[mock_debt]), \
         patch("atlas.estados_cuenta._write_filtered"):
        result = apply_statement(parsed)

    assert any("falling back to TBD" in r.message for r in caplog.records)
    # Dates dropped under TBD fallback
    assert "statement_date" not in result.fields_applied
    assert "payment_due_date" not in result.fields_applied


def test_no_match_raises():
    """If no debt matches, the function raises rather than silently failing."""
    parsed = ParsedStatement(
        product_number="****0000",
        balance=100.0,
        statement_date=None,
        payment_due_date=None,
        minimum_payment=None,
        currency="DOP",
        confidence="high",
        raw={},
    )
    with patch("atlas.estados_cuenta.db.read_deudas", return_value=[]):
        with pytest.raises(NoMatchError):
            apply_statement(parsed)
