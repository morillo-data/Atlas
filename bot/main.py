"""
bot.main — Telegram bot entrypoint.

Wires up handlers, enforces auth, dispatches commands to atlas.db.
Runs in polling mode for local dev; bot.server provides the webhook
endpoint for Cloud Run.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from atlas import balance_app, config, db, vision
from atlas.estados_cuenta import NoMatchError, apply_statement

log = logging.getLogger(__name__)


# ============================================================
# Auth gate
# ============================================================

def _authorized(update: Update) -> bool:
    """Return True if the sender is in TELEGRAM_AUTHORIZED_USERS."""
    if not update.effective_user:
        return False
    return update.effective_user.id in config.telegram_authorized_users()


async def _reject(update: Update) -> None:
    """Polite rejection for unauthorized senders."""
    log.warning(
        "Unauthorized message from user_id=%s",
        update.effective_user.id if update.effective_user else None,
    )
    if update.message:
        await update.message.reply_text(
            "This bot is private. Your message has been logged."
        )


def _gate(handler):
    """Decorator that drops the call if the sender is not authorized."""
    async def wrapped(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not _authorized(update):
            return await _reject(update)
        return await handler(update, ctx)
    return wrapped


# ============================================================
# Command handlers
# ============================================================

@_gate
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "ATLAS is online.\n\n"
        "Try:\n"
        "  /saldo — current cash position\n"
        "  /deudas — list all debts\n"
        "  /gasto <amount> <category> <vendor> — log an expense\n"
        "  send a photo of a statement — parse it and confirm before update"
    )


@_gate
async def cmd_saldo(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    kpis = db.read_kpis()
    msg = (
        f"💰 Cash:           RD$ {kpis['caja']:>12,.2f}\n"
        f"🛟 Buffer (7d):    RD$ {kpis['buffer_7d']:>12,.2f}\n"
        f"📉 Burn (real):    RD$ {kpis['burn_real']:>12,.2f}/mo\n"
        f"💵 USD rate:           {kpis['tipo_cambio']:>12,.2f}\n"
    )
    await update.message.reply_text(f"```\n{msg}```", parse_mode="MarkdownV2")


@_gate
async def cmd_deudas(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    deudas = db.read_deudas()
    lines = ["📋 Active debts:\n"]
    for d in deudas:
        lines.append(
            f"#{d['id']:>2}  {d['acreedor']:<14}  "
            f"{d['producto']:<18}  "
            f"{d['moneda']} {d['saldo']:>12,.2f}  "
            f"({d['titular']})"
        )
    await update.message.reply_text("```\n" + "\n".join(lines) + "\n```",
                                    parse_mode="MarkdownV2")


@_gate
async def cmd_gasto(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Usage: /gasto <amount> <category> <vendor> [notes...]"""
    parts = (update.message.text or "").split(maxsplit=4)
    if len(parts) < 4:
        await update.message.reply_text(
            "Usage: /gasto <amount> <category> <vendor> [notes]"
        )
        return

    try:
        amount = float(parts[1])
    except ValueError:
        await update.message.reply_text(f"Bad amount: {parts[1]}")
        return

    category = parts[2]
    vendor = parts[3]
    notes = parts[4] if len(parts) >= 5 else ""

    result = db.append_gasto(
        date=datetime.now().date().isoformat(),
        person=update.effective_user.first_name or "?",
        category=category,
        vendor=vendor,
        amount=amount,
        notes=notes,
    )

    new_caja = db.read_caja()
    await update.message.reply_text(
        f"✓ Logged. Cash position now: RD$ {new_caja:,.2f}\n"
        f"  op_id={result['op_id']}"
    )


# ============================================================
# Photo handler — preview-confirm flow (ADR-003)
# ============================================================

# In-memory pending-confirm store. In production this would be Redis or
# Sheet-backed; for a 2-user system, an in-process dict is fine because
# Cloud Run runs with concurrency=1.
_PENDING: dict[int, dict[str, Any]] = {}


@_gate
async def on_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """A photo arrived. Decide if it's a statement or a balance screen."""
    photo = update.message.photo[-1]  # highest resolution
    file = await photo.get_file()
    image_bytes = bytes(await file.download_as_bytearray())

    caption = (update.message.caption or "").lower()

    # Simple routing: caption "estado" → statement parse; otherwise → balance screen
    if "estado" in caption or "statement" in caption:
        await _handle_statement(update, image_bytes)
    else:
        await _handle_balance_screen(update, image_bytes)


async def _handle_statement(update: Update, image_bytes: bytes) -> None:
    try:
        parsed = vision.parse_statement(image_bytes)
    except vision.VisionParseError as e:
        await update.message.reply_text(f"Parse failed: {e}")
        return

    preview = (
        "📄 Parsed statement:\n"
        f"  • Product: {parsed.product_number}\n"
        f"  • Balance: {parsed.currency} {parsed.balance:,.2f}\n"
        f"  • Statement date: {parsed.statement_date}\n"
        f"  • Payment due: {parsed.payment_due_date}\n"
        f"  • Minimum: {parsed.minimum_payment}\n"
        f"  • Confidence: {parsed.confidence}\n\n"
        "Confirm update? [yes/no]"
    )
    user_id = update.effective_user.id
    _PENDING[user_id] = {"kind": "statement", "parsed": parsed}
    await update.message.reply_text(preview)


async def _handle_balance_screen(update: Update, image_bytes: bytes) -> None:
    try:
        proposals = balance_app.preview_from_screenshot(image_bytes)
    except Exception as e:
        await update.message.reply_text(f"Parse failed: {e}")
        return

    if not proposals:
        await update.message.reply_text(
            "No matchable balances found on this screen."
        )
        return

    lines = ["📱 Detected balances:\n"]
    for i, p in enumerate(proposals, 1):
        delta = p.new_balance - p.old_balance
        sign = "↑" if delta > 0 else "↓" if delta < 0 else "="
        lines.append(
            f"  {i}. {p.debt_label}\n"
            f"     {p.currency} {p.old_balance:,.2f} → {p.new_balance:,.2f}  "
            f"{sign} {abs(delta):,.2f}"
        )
    lines.append("\nConfirm with: yes [N N N ...] or yes all  /  no")

    user_id = update.effective_user.id
    _PENDING[user_id] = {"kind": "balance_screen", "proposals": proposals}
    await update.message.reply_text("\n".join(lines))


@_gate
async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Generic text handler — looks for pending confirmations."""
    text = (update.message.text or "").strip().lower()
    user_id = update.effective_user.id

    pending = _PENDING.get(user_id)
    if not pending:
        return  # No pending action; ignore

    if text.startswith("no"):
        _PENDING.pop(user_id, None)
        await update.message.reply_text("Cancelled. Nothing was written.")
        return

    if not text.startswith(("yes", "si", "sí", "dale", "confirmo")):
        return  # Not a confirmation; ignore (could be unrelated chatter)

    # Confirmed. Apply.
    kind = pending["kind"]
    if kind == "statement":
        try:
            result = apply_statement(pending["parsed"])
            await update.message.reply_text(
                f"✓ Applied. Debt #{result.debt_id}. "
                f"Fields: {list(result.fields_applied.keys())}. "
                f"op_id={result.op_id}"
            )
        except NoMatchError as e:
            await update.message.reply_text(f"⚠️ {e}")
    elif kind == "balance_screen":
        proposals = pending["proposals"]
        # Parse "yes 1 3 5" or "yes all"
        rest = text.split()[1:]
        if rest and rest[0] != "all":
            indices = {int(x) - 1 for x in rest if x.isdigit()}
            selected = [p for i, p in enumerate(proposals) if i in indices]
        else:
            selected = proposals

        results = balance_app.apply_updates(selected)
        ok = sum(1 for r in results if r["ok"])
        await update.message.reply_text(f"✓ Applied {ok}/{len(results)} updates.")

    _PENDING.pop(user_id, None)


# ============================================================
# Entrypoint
# ============================================================

def build_application() -> Application:
    """Construct the python-telegram-bot Application and register handlers."""
    app = Application.builder().token(config.telegram_bot_token()).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("saldo", cmd_saldo))
    app.add_handler(CommandHandler("deudas", cmd_deudas))
    app.add_handler(CommandHandler("gasto", cmd_gasto))
    app.add_handler(MessageHandler(filters.PHOTO, on_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    return app


def main() -> None:
    """Run in polling mode. Use bot.server for webhook mode."""
    logging.basicConfig(level=config.log_level())
    db.verify_schema()  # Aborts if Sheet schema doesn't match
    app = build_application()
    log.info("ATLAS bot starting in polling mode")
    app.run_polling()


if __name__ == "__main__":
    main()
