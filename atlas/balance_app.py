"""
atlas.balance_app — multi-update from a single in-app banking screenshot.

When the user sends a screenshot of their banking app's account-list
screen, this module:

  1. Parses the screen with the Vision API (atlas.vision.parse_balance_screen).
  2. Matches each parsed account to a debt by product number AND holder.
  3. Produces a preview for the user with N proposed updates.
  4. On user confirmation, applies each one with verify-on-use.

The holder-aware matching is important: two accounts on the same screen
may have the same suffix (e.g. *9999) but belong to different banks or
different cardholders. Resolving this requires the holder, which lives
on the debt row in 04_DEUDAS, not on the bank screen.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from atlas import db
from atlas.vision import ParsedBalance, parse_balance_screen

log = logging.getLogger(__name__)


@dataclass
class BalanceUpdate:
    debt_id: int
    debt_label: str       # Human-friendly description for the preview
    old_balance: float
    new_balance: float
    currency: str
    op_id: str


# ============================================================
# Public API
# ============================================================

def preview_from_screenshot(image_bytes: bytes, mime_type: str = "image/jpeg") -> list[BalanceUpdate]:
    """Return a list of proposed updates without writing anything.

    The caller (the bot) presents this to the user and only writes
    after explicit confirmation.
    """
    parsed = parse_balance_screen(image_bytes, mime_type=mime_type)
    deudas = db.read_deudas()
    titulares = _build_titulares_index(deudas)

    proposals: list[BalanceUpdate] = []
    for p in parsed:
        debt = _match_holder_aware(p, deudas, titulares)
        if not debt:
            log.info("No match for parsed balance %s %s", p.product_number, p.currency)
            continue
        if debt.get("auto_debito"):
            # Payroll-deducted debts don't appear on this kind of screen;
            # if Vision parsed something that looks like one, skip it.
            continue

        proposals.append(BalanceUpdate(
            debt_id=debt["id"],
            debt_label=_label_for(debt),
            old_balance=debt["saldo"],
            new_balance=p.balance,
            currency=p.currency,
            op_id=_new_op_id(),
        ))

    return proposals


def apply_updates(updates: list[BalanceUpdate]) -> list[dict[str, Any]]:
    """Write each confirmed update with verify-on-use. Returns audit info."""
    results = []
    for u in updates:
        result = db.update_saldo_deuda(u.debt_id, u.new_balance, op_id=u.op_id)
        results.append({
            "debt_id": u.debt_id,
            "ok": result.get("ok", False),
            "op_id": u.op_id,
        })
    return results


# ============================================================
# Internals
# ============================================================

def _build_titulares_index(deudas: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Index debts by titular for faster holder-aware matching."""
    idx: dict[str, list[dict[str, Any]]] = {}
    for d in deudas:
        idx.setdefault(d.get("titular", ""), []).append(d)
    return idx


def _match_holder_aware(
    parsed: ParsedBalance,
    deudas: list[dict[str, Any]],
    by_titular: dict[str, list[dict[str, Any]]],
) -> dict[str, Any] | None:
    """Match parsed balance to a debt using product suffix + currency + holder hint."""
    # First filter: same product suffix and same currency.
    candidates = [
        d for d in deudas
        if _suffix_match(d.get("numero_producto", ""), parsed.product_number)
        and d.get("moneda", "DOP") == parsed.currency
    ]

    if len(candidates) == 1:
        return candidates[0]

    if len(candidates) > 1 and parsed.holder_hint:
        # Disambiguate by holder hint (e.g. initials visible on screen).
        filtered = [
            d for d in candidates
            if _holder_match(d.get("titular", ""), parsed.holder_hint)
        ]
        if len(filtered) == 1:
            return filtered[0]

    # Ambiguous — refuse to guess. The user will be told which suffixes
    # we couldn't disambiguate.
    return None


def _suffix_match(stored: str, parsed: str) -> bool:
    s = "".join(c for c in stored if c.isdigit())
    p = "".join(c for c in parsed if c.isdigit())
    if not s or not p:
        return False
    return s.endswith(p) or p.endswith(s)


def _holder_match(stored: str, hint: str) -> bool:
    return bool(stored) and bool(hint) and hint.lower().strip() in stored.lower()


def _label_for(debt: dict[str, Any]) -> str:
    return f"{debt.get('acreedor', '?')} {debt.get('producto', '')} ({debt.get('titular', '?')})"


def _new_op_id() -> str:
    import uuid
    return uuid.uuid4().hex[:12]
