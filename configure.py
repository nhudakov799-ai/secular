"""Pair the SECULAR bot with its owner from the VPS console."""
import getpass
import os
import re
import secrets
import subprocess
import time
from pathlib import Path

from bot import Telegram

CONFIG = Path("/etc/secular-tracking")
DROPIN = Path("/etc/systemd/system/secular-tracking.service.d/bot.conf")


def write_secret(path, value):
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(value + "\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def pair(bot):
    nonce = "setup-" + secrets.token_hex(8)
    print(f"Send this exact text to @secularadmin_bot in a private chat: {nonce}", flush=True)
    end = time.monotonic() + 240
    offset = 0
    while time.monotonic() < end:
        for update in bot.call("getUpdates", offset=offset, timeout=15, allowed_updates=["message"]):
            offset = update["update_id"] + 1
            message = update.get("message", {})
            owner = message.get("from", {}).get("id")
            if owner and message.get("chat", {}).get("type") == "private" and message.get("text") == nonce:
                return owner
    raise SystemExit("Pairing expired. Run the command again to retry.")


def main():
    if os.geteuid() != 0:
        raise SystemExit("Run from the root console.")
    if (CONFIG / "telegram-token").exists() or DROPIN.exists():
        raise SystemExit("Bot configuration already exists. Inspect it before changing it.")
    token = getpass.getpass("BotFather token (hidden): ").strip()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise SystemExit("Invalid token format.")
    bot = Telegram(token, 0)
    if bot.call("getMe")["username"].lower() != "secularadmin_bot":
        raise SystemExit("The token belongs to a different bot.")
    if bot.call("getWebhookInfo").get("url"):
        raise SystemExit("This bot already has a webhook.")
    owner = pair(bot)

    CONFIG.mkdir(mode=0o700, exist_ok=True)
    DROPIN.parent.mkdir(mode=0o755, exist_ok=True)
    sheets_token = getpass.getpass("Sheets sync token (32+ characters, hidden, Enter to skip): ").strip()
    if sheets_token and len(sheets_token) < 32:
        raise SystemExit("Sheets sync token must have at least 32 characters.")
    write_secret(CONFIG / "telegram-token", token)
    if len(sheets_token) >= 32:
        write_secret(CONFIG / "sheets-token", sheets_token)
    DROPIN.write_text(f"""[Service]
ExecStart=
ExecStart=/usr/bin/python3 /opt/secular-tracking/bot.py
Environment=SECULAR_TELEGRAM_OWNER_ID={owner}
LoadCredential=telegram-token:/etc/secular-tracking/telegram-token
""" + ("LoadCredential=sheets-token:/etc/secular-tracking/sheets-token\n" if len(sheets_token) >= 32 else ""))
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "restart", "secular-tracking"], check=True)
    print("Bot paired. Open @secularadmin_bot and send /start.")


if __name__ == "__main__":
    main()
