"""
bot.server — Flask webhook receiver for Cloud Run deploys.

The Cloud Run service binds to $PORT; Telegram is configured to POST
incoming updates to /webhook. This module exposes the Flask `app` that
gunicorn binds to (see Procfile).

For local development, run `python -m bot.main` instead — it uses
polling and doesn't need a webhook URL.
"""

from __future__ import annotations

import asyncio
import logging

from flask import Flask, request
from telegram import Update

from atlas import config, db
from bot.main import build_application

log = logging.getLogger(__name__)


app = Flask(__name__)
_application = None


def _get_app():
    """Lazy-build the bot application on first request."""
    global _application
    if _application is None:
        logging.basicConfig(level=config.log_level())
        db.verify_schema()
        _application = build_application()
        # Initialize (necessary for webhook mode)
        asyncio.get_event_loop().run_until_complete(_application.initialize())
    return _application


@app.route("/", methods=["GET"])
def health() -> tuple[str, int]:
    return "ATLAS bot is alive\n", 200


@app.route("/webhook", methods=["POST"])
def webhook() -> tuple[str, int]:
    """Receive a Telegram update via webhook and dispatch to the bot."""
    application = _get_app()
    update_data = request.get_json(force=True)
    update = Update.de_json(update_data, application.bot)

    # Process the update synchronously (Cloud Run concurrency=1).
    asyncio.get_event_loop().run_until_complete(
        application.process_update(update)
    )

    return "ok", 200


if __name__ == "__main__":
    # Local debugging (Cloud Run uses gunicorn via Procfile).
    import os
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False)
