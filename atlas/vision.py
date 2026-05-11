"""
atlas.vision — Anthropic Claude Vision parser for bank statements.

Two entry points:
  - parse_statement(image_bytes)   → ParsedStatement
  - parse_balance_screen(image)    → list[ParsedBalance]

The first is for PDFs and photos of formal statements; the second is
for in-app banking screens showing multiple accounts at once.

Every parse goes through a preview-confirm step at the bot layer
(see bot/main.py and ADR-003). This module is just the parser; it
never writes to the data layer.
"""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass
from typing import Any

import anthropic

from atlas import config

log = logging.getLogger(__name__)


# ============================================================
# Result types
# ============================================================

@dataclass
class ParsedStatement:
    product_number: str          # Card or account number (last 4 or last 8)
    balance: float | None
    statement_date: str | None   # ISO date
    payment_due_date: str | None
    minimum_payment: float | None
    currency: str                # "DOP" or "USD"
    confidence: str              # "high" | "medium" | "low"
    raw: dict[str, Any]          # Full model response for audit


@dataclass
class ParsedBalance:
    product_number: str
    balance: float
    currency: str
    holder_hint: str | None      # If visible on screen


# ============================================================
# Public API
# ============================================================

def parse_statement(image_bytes: bytes, mime_type: str = "image/jpeg") -> ParsedStatement:
    """Parse a single bank statement image or PDF.

    The caller is responsible for taking the result through a
    preview-confirm flow before applying it to the data layer.
    """
    client = anthropic.Anthropic(api_key=config.anthropic_api_key())

    message = client.messages.create(
        model=config.anthropic_model(),
        max_tokens=1024,
        system=SYSTEM_PROMPT_STATEMENT,
        messages=[{
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": mime_type,
                        "data": base64.b64encode(image_bytes).decode("ascii"),
                    },
                },
                {"type": "text", "text": "Extract the structured data per the system prompt."},
            ],
        }],
    )

    raw_text = message.content[0].text
    data = _extract_json(raw_text)

    return ParsedStatement(
        product_number=str(data.get("product_number", "")),
        balance=_safe_float(data.get("balance")),
        statement_date=data.get("statement_date"),
        payment_due_date=data.get("payment_due_date"),
        minimum_payment=_safe_float(data.get("minimum_payment")),
        currency=data.get("currency", "DOP").upper(),
        confidence=data.get("confidence", "medium").lower(),
        raw=data,
    )


def parse_balance_screen(image_bytes: bytes, mime_type: str = "image/jpeg") -> list[ParsedBalance]:
    """Parse an in-app banking screen showing multiple accounts.

    Returns one ParsedBalance per visible account. The caller groups
    them for the preview-confirm flow.
    """
    client = anthropic.Anthropic(api_key=config.anthropic_api_key())

    message = client.messages.create(
        model=config.anthropic_model(),
        max_tokens=2048,
        system=SYSTEM_PROMPT_BALANCE_SCREEN,
        messages=[{
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": mime_type,
                        "data": base64.b64encode(image_bytes).decode("ascii"),
                    },
                },
                {"type": "text", "text": "Extract every visible account balance per the system prompt."},
            ],
        }],
    )

    raw_text = message.content[0].text
    data = _extract_json(raw_text)
    items = data.get("accounts", [])

    return [
        ParsedBalance(
            product_number=str(item.get("product_number", "")),
            balance=_safe_float(item.get("balance")) or 0.0,
            currency=item.get("currency", "DOP").upper(),
            holder_hint=item.get("holder_hint"),
        )
        for item in items
    ]


# ============================================================
# System prompts
# ============================================================

SYSTEM_PROMPT_STATEMENT = """You are a structured-data extractor for bank statements.

Given an image of a credit card or loan statement, extract:
  - product_number: the card or account number, last 4-8 digits, as a string
  - balance: the current balance, as a number (no currency symbols)
  - statement_date: ISO date YYYY-MM-DD
  - payment_due_date: ISO date YYYY-MM-DD
  - minimum_payment: the minimum payment due this cycle, as a number
  - currency: "DOP" or "USD"
  - confidence: "high" | "medium" | "low" — your subjective confidence

Return ONLY a JSON object with these fields. No prose.

Critical rules:
  - Do not confuse the credit limit with the balance.
  - Do not confuse the statement date with the payment due date.
  - If a field is not visible, use null. Do not invent.
  - Pay attention to currency symbols: RD$ is DOP, US$ or $ alone in DR context is usually USD.
  - For loan statements, the "balance" is the remaining principal, not the cuota.
"""

SYSTEM_PROMPT_BALANCE_SCREEN = """You are a structured-data extractor for in-app banking screens.

Given an image of a banking app's account-list screen, extract every visible account
as an "accounts" array of objects, each with:
  - product_number: last 4-8 digits as visible
  - balance: current balance as a number
  - currency: "DOP" or "USD"
  - holder_hint: if a name or initial is visible, include it; otherwise null

Return ONLY a JSON object: {"accounts": [...]}

Critical rules:
  - Only include accounts whose balance you can read with high confidence.
  - If a balance is partially obscured or ambiguous, exclude that account.
  - Distinguish credit card balances (you owe the bank) from deposit balances (the bank owes you).
"""


# ============================================================
# Internals
# ============================================================

def _extract_json(text: str) -> dict[str, Any]:
    """Extract the first JSON object from a text response."""
    # Handle responses that wrap JSON in ```json ... ``` blocks.
    text = text.strip()
    if text.startswith("```"):
        # Find the next ``` and use what's in between
        end = text.find("```", 3)
        if end > 0:
            text = text[3:end]
            # Strip leading "json\n" if present
            if text.startswith("json\n"):
                text = text[5:]
            text = text.strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        log.error("Vision response was not valid JSON: %s", e)
        log.debug("Raw text: %s", text[:500])
        raise VisionParseError(f"Model response was not valid JSON: {e}") from e


def _safe_float(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


class VisionParseError(Exception):
    """Raised when the Vision API response cannot be parsed."""
    pass
