#!/usr/bin/env python3
"""Service launcher for the APEX Telegram bot on the Muse VM.

The real bot token never leaves the Muse Secure Vault. This launcher
fetches a dynamic credential surrogate (``hsurr:...``) from authd at
startup, exposes it to main.py as the TOKEN environment variable (in
process memory only), and lets the Muse egress proxy swap the surrogate
for the real token on requests to api.telegram.org.

Verified 2026-12-19: the egress swap matches the RAW surrogate in the
URL path (``/bothsurr:.../method``); a percent-quoted surrogate is not
swapped. pyTelegramBotAPI builds ``https://api.telegram.org/bot{token}/``
URLs, so the raw surrogate works as the token value.

If the surrogate rotates while the bot runs, API calls start failing
with 401/404; the patched request helper below fetches a fresh
surrogate, updates the bot token, and retries once. systemd's
Restart=always covers full process restarts.

No secret is written to disk, env files, or logs by this launcher.
"""

from __future__ import annotations

import logging
import os
import sys

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")

from dynamic_credentials import dynamic_credential_entry  # noqa: E402

CREDENTIAL = "custom.telegram"

logger = logging.getLogger("apex-telegram-bot.launcher")


def fetch_surrogate() -> str:
    entry = dynamic_credential_entry(CREDENTIAL)
    surrogate = str(entry["surrogate"]).strip()
    if not surrogate.startswith("hsurr:"):
        raise RuntimeError("authd returned a non-surrogate credential value")
    return surrogate


def fetch_bot_id(surrogate: str) -> int:
    """Resolve the numeric bot id via getMe (telebot parses it from the
    token prefix, which a surrogate does not provide)."""
    import json
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            raise RuntimeError("redirect refused")

    url = f"https://api.telegram.org/bot{surrogate}/getMe"
    request = urllib.request.Request(url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(), NoRedirect())
    with opener.open(request, timeout=30) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not payload.get("ok"):
        raise RuntimeError(f"getMe failed: {payload.get('description', 'unknown error')}")
    return int(payload["result"]["id"])


def patch_bot_id_extraction(bot_id: int) -> None:
    """telebot derives bot_id from int(token.split(':')[0]); with a
    surrogate token that raises ValueError. Return the real id instead."""
    from telebot import util

    original = util.extract_bot_id

    def extract_bot_id(token: str):
        if isinstance(token, str) and token.startswith("hsurr:"):
            return bot_id
        return original(token)

    util.extract_bot_id = extract_bot_id


def install_token_refresh(bot) -> None:
    """Refresh the surrogate and retry once when Telegram rejects auth."""
    from telebot import apihelper
    from telebot.apihelper import ApiTelegramException

    original_make_request = apihelper._make_request

    def make_request_with_refresh(token, method_name, method="get", params=None, files=None):
        try:
            return original_make_request(token, method_name, method, params, files)
        except ApiTelegramException as exc:
            if exc.error_code not in (401, 404):
                raise
            fresh = fetch_surrogate()
            if fresh == bot.token:
                raise
            logger.warning("Telegram auth rejected; refreshed credential surrogate")
            bot.token = fresh
            return original_make_request(fresh, method_name, method, params, files)

    apihelper._make_request = make_request_with_refresh


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # telebot's debug logging prints request URLs; keep it quiet so no
    # credential material can reach the journal.
    logging.getLogger("telebot").setLevel(logging.WARNING)

    surrogate = fetch_surrogate()
    os.environ["TOKEN"] = surrogate
    os.environ.setdefault("BOT_MODE", "polling")
    logger.info("Credential surrogate loaded (value not logged)")

    bot_id = fetch_bot_id(surrogate)
    patch_bot_id_extraction(bot_id)

    import main as bot_main  # noqa: E402  (reads TOKEN at import time)

    bot, _service = bot_main.get_bot()
    install_token_refresh(bot)

    me = bot.get_me()
    logger.info("Authenticated as @%s (id %s)", me.username, me.id)

    bot_main.main()


if __name__ == "__main__":
    main()
