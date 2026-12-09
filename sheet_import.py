"""Accept individual order codes from the owner's Google Sheets script."""
import hmac
import json
import secrets
from contextlib import closing
from datetime import datetime

import tracker


def register(client_code, added_at):
    if not tracker.CLIENT_CODE.fullmatch(client_code):
        raise ValueError("unsupported code format")
    if added_at:
        stamp = datetime.fromisoformat(added_at)
        if stamp.utcoffset() is None:
            raise ValueError("timestamp requires a time zone")
        added_at = stamp.isoformat(timespec="seconds")
    with closing(tracker.database()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        code = connection.execute(
            "SELECT order_code FROM client_codes WHERE client_code = ?", (client_code,),
        ).fetchone()
        if code:
            if added_at:
                connection.execute(
                    "UPDATE events SET recorded = ? WHERE code = ? AND stage = 'accepted' AND recorded = ''",
                    (added_at, code[0]),
                )
            return
        order_code = secrets.token_hex(12).upper()
        connection.execute("INSERT INTO client_codes VALUES (?, ?)", (client_code, order_code))
        connection.execute(
            "INSERT INTO events(code, stage, recorded) VALUES (?, 'accepted', ?)",
            (order_code, added_at),
        )


def with_sheet_import(site, secret):
    expected = ("Bearer " + secret).encode()

    def app(env, respond):
        if (
            env.get("PATH_INFO") != "/tracking/"
            or env.get("REQUEST_METHOD") != "POST"
            or env.get("CONTENT_TYPE", "").partition(";")[0] != "application/json"
        ):
            return site(env, respond)
        header = env.get("HTTP_AUTHORIZATION", "").encode()
        if not hmac.compare_digest(expected, header):
            respond("403 Forbidden", [("Cache-Control", "no-store")])
            return [b""]
        length = env.get("CONTENT_LENGTH") or "0"
        if not length.isdecimal() or not 1 <= int(length) <= 1024:
            respond("400 Bad Request", [("Cache-Control", "no-store")])
            return [b""]
        try:
            body = json.loads(env["wsgi.input"].read(int(length)))
            code = body["code"]
            date = body.get("addedAt", "")
            if not isinstance(code, str) or not isinstance(date, str):
                raise ValueError("invalid field types")
            register(code, date)
        except (TypeError, KeyError, AttributeError, ValueError):
            respond("400 Bad Request", [("Cache-Control", "no-store")])
            return [b""]
        respond("204 No Content", [("Cache-Control", "no-store")])
        return [b""]

    return app
