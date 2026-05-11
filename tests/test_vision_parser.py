"""
Tests for atlas.vision — the Anthropic Vision parser.

These tests exercise the JSON-extraction logic and the result-typing
without making live API calls. Integration tests against the real
Vision API are run separately and require credentials.
"""

from __future__ import annotations

import pytest

from atlas.vision import (
    ParsedBalance,
    ParsedStatement,
    VisionParseError,
    _extract_json,
    _safe_float,
)


# ============================================================
# _extract_json — robust to LLM response wrapping
# ============================================================

def test_extract_json_plain_object():
    s = '{"product_number": "9999", "balance": 15000.50}'
    result = _extract_json(s)
    assert result["product_number"] == "9999"
    assert result["balance"] == 15000.50


def test_extract_json_with_code_fence():
    s = '```json\n{"product_number": "9999", "balance": 15000.50}\n```'
    result = _extract_json(s)
    assert result["balance"] == 15000.50


def test_extract_json_with_bare_fence():
    s = '```\n{"product_number": "9999"}\n```'
    result = _extract_json(s)
    assert result["product_number"] == "9999"


def test_extract_json_with_leading_whitespace():
    s = '   \n  {"balance": 100.0}  \n'
    result = _extract_json(s)
    assert result["balance"] == 100.0


def test_extract_json_invalid_raises():
    with pytest.raises(VisionParseError, match="not valid JSON"):
        _extract_json("not valid json at all")


def test_extract_json_partial_response_raises():
    with pytest.raises(VisionParseError):
        _extract_json('{"product_number": "9999", "balance":')


# ============================================================
# _safe_float — robust to messy LLM number formatting
# ============================================================

def test_safe_float_plain_number():
    assert _safe_float(15000.50) == 15000.50


def test_safe_float_string_number():
    assert _safe_float("15000.50") == 15000.50


def test_safe_float_with_comma_thousands():
    assert _safe_float("15,000.50") == 15000.50


def test_safe_float_none_returns_none():
    assert _safe_float(None) is None


def test_safe_float_empty_string_returns_none():
    assert _safe_float("") is None


def test_safe_float_garbage_returns_none():
    assert _safe_float("abc") is None
    assert _safe_float("$ ???") is None


# ============================================================
# Result dataclasses
# ============================================================

def test_parsed_statement_is_a_dataclass():
    p = ParsedStatement(
        product_number="9999",
        balance=15000.50,
        statement_date="2026-04-20",
        payment_due_date="2026-05-12",
        minimum_payment=750.0,
        currency="DOP",
        confidence="high",
        raw={"some": "thing"},
    )
    assert p.product_number == "9999"
    assert p.balance == 15000.50


def test_parsed_balance_minimal_fields():
    b = ParsedBalance(
        product_number="9999",
        balance=15000.50,
        currency="DOP",
        holder_hint=None,
    )
    assert b.holder_hint is None
    assert b.balance == 15000.50
