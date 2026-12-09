"""Manager bot for SECULAR. Run under the same service user as the tracker."""
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import tracker
from sheet_import import with_sheet_import

LOG = logging.getLogger("secular.bot")
HELP = (
    "Пришлите код заказа, и я покажу кнопки для обновления доставки.\n"
    "/new — создать заказ и получить код вручную."
)


def add_order(connection, code, added_at):
    """Register the first event once, keeping previous delivery history."""
    if added_at.tzinfo is None or added_at.utcoffset() is None:
        raise ValueError("An order timestamp needs an explicit time zone")
    if not tracker.CODE.fullmatch(code):
        raise ValueError("Expected a SECULAR tracking code")
    if tracker.events(connection, code):
        return
    connection.execute(
        "INSERT INTO events(code, stage, recorded) VALUES (?, ?, ?)",
        (code, "accepted", added_at.isoformat(timespec="seconds")),
    )


class Telegram:
    def __init__(self, token, owner):
        self.token = token
        self.owner = owner

    def call(self, method, **payload):
        request = Request(
            f"https://api.telegram.org/bot{self.token}/{method}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=40) as response:
                result = json.load(response)
        except (HTTPError, URLError, TimeoutError, ValueError) as exc:
            # Avoid logging the URL because it contains the token.
            raise RuntimeError(f"Telegram {method} failed ({type(exc).__name__})") from None
        if not result.get("ok"):
            raise RuntimeError(f"Telegram {method} was rejected")
        return result["result"]

    def send(self, chat, text, **params):
        return self.call("sendMessage", chat_id=chat, text=text, **params)

    def show_order(self, chat, code, label):
        with closing(tracker.database()) as connection:
            history = tracker.events(connection, code)
        if not history:
            self.send(chat, "Заказ не найден. Проверьте код или дождитесь его добавления.")
            return
        current = tracker.STAGES[history[0][0]]
        accepted = datetime.fromisoformat(history[-1][1]).strftime("%d.%m.%Y %H:%M %Z") if history[-1][1] else "время не указано"
        buttons = [
            [{"text": label, "callback_data": f"{code}:{stage}"}]
            for stage, label in tracker.STAGES.items() if stage != history[0][0]
        ]
        self.send(
            chat, f"{label}\nПринят: {accepted}\nСейчас: {current}\nВыберите новый этап.",
            reply_markup={"inline_keyboard": buttons},
        )

    def message(self, message, update_id):
        chat = message.get("chat", {})
        sender = message.get("from", {})
        if chat.get("type") != "private" or sender.get("id") != self.owner:
            return
        text = message.get("text", "").strip()
        if text in ("/start", "/help"):
            self.send(chat["id"], HELP)
            return
        if text == "/new":
            with closing(tracker.database()) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("CREATE TABLE IF NOT EXISTS bot_orders(update_id INTEGER PRIMARY KEY, code TEXT NOT NULL)")
                existing = connection.execute("SELECT code FROM bot_orders WHERE update_id = ?", (update_id,)).fetchone()
                code = existing[0] if existing else secrets.token_hex(12).upper()
                if not existing:
                    add_order(connection, code, datetime.now().astimezone())
                    connection.execute("INSERT INTO bot_orders VALUES (?, ?)", (update_id, code))
            self.send(chat["id"], f"Код для клиента: {tracker.display_code(code)}\nhttps://secular.online/tracking/")
            return
        with closing(tracker.database()) as connection:
            code = tracker.resolve_code(connection, text)
        if code:
            label = text if tracker.CLIENT_CODE.fullmatch(text) else tracker.display_code(code)
            self.show_order(chat["id"], code, label)
        elif tracker.CLIENT_CODE.fullmatch(text):
            self.send(chat["id"], "Код пока не зарегистрирован для отслеживания.")
        elif text:
            self.send(chat["id"], HELP)

    def callback(self, callback):
        chat = callback.get("message", {}).get("chat", {})
        if chat.get("type") != "private" or callback.get("from", {}).get("id") != self.owner:
            return
        code, _, stage = callback.get("data", "").partition(":")
        if not tracker.CODE.fullmatch(code) or stage not in tracker.STAGES:
            return
        with closing(tracker.database()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("CREATE TABLE IF NOT EXISTS bot_actions(callback_id TEXT PRIMARY KEY)")
            history = tracker.events(connection, code)
            if history:
                fresh = connection.execute(
                    "INSERT OR IGNORE INTO bot_actions VALUES (?)", (callback["id"],),
                ).rowcount
                if fresh and history[0][0] != stage:
                    tracker.record(connection, code, stage)
        if not history:
            self.call("answerCallbackQuery", callback_query_id=callback["id"], text="Заказ не найден")
            return
        self.call("answerCallbackQuery", callback_query_id=callback["id"], text="Сохранено")
        self.call(
            "editMessageText", chat_id=chat["id"], message_id=callback["message"]["message_id"],
            text=f"Статус на сайте: {tracker.STAGES[stage]}",
        )

    def run(self):
        offset = 0
        while True:
            try:
                for update in self.call("getUpdates", offset=offset, timeout=25, allowed_updates=["message", "callback_query"]):
                    update_id = update["update_id"]
                    try:
                        if "message" in update:
                            self.message(update["message"], update_id)
                        elif "callback_query" in update:
                            self.callback(update["callback_query"])
                    except RuntimeError as exc:
                        LOG.warning("%s", exc)
                    offset = update_id + 1
            except (RuntimeError, sqlite3.Error) as exc:
                LOG.warning("Bot paused (%s)", type(exc).__name__)
                time.sleep(5)


def main():
    credential_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    owner = os.environ.get("SECULAR_TELEGRAM_OWNER_ID", "")
    if credential_dir and owner.isdecimal():
        token_file = Path(credential_dir) / "telegram-token"
        if token_file.is_file():
            token = token_file.read_text().strip()
            if re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
                threading.Thread(target=Telegram(token, int(owner)).run, daemon=True).start()
    site = tracker.app
    if credential_dir:
        secret_file = Path(credential_dir) / "sheets-token"
        if secret_file.is_file():
            secret = secret_file.read_text().strip()
            if len(secret) >= 32:
                site = with_sheet_import(site, secret)
    with tracker.make_server("127.0.0.1", 8765, site) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
