"""SECULAR order tracking service and local manager commands."""
import argparse
import html
import os
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server

DATABASE = os.environ.get("TRACKING_DB", "/var/lib/secular-tracking/orders.db")
STAGES = {
    "accepted": "Заказ принят",
    "purchased": "Товар выкуплен",
    "warehouse": "На зарубежном складе",
    "transit": "В пути в Россию",
    "russia": "На складе в России",
    "cdek": "Передан в СДЭК",
    "delivered": "Заказ получен",
}
DELIVERY_STAGES = tuple(STAGES)
STAGES["cancelled"] = "Заказ отменён"
CODE = re.compile(r"[A-F0-9]{24}")
CLIENT_CODE = re.compile(r"[A-Za-z0-9]{15}")


def database():
    connection = sqlite3.connect(DATABASE)
    connection.execute("""CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY,
        code TEXT NOT NULL,
        stage TEXT NOT NULL,
        recorded TEXT NOT NULL
    )""")
    connection.execute("CREATE INDEX IF NOT EXISTS events_code ON events(code, id)")
    connection.execute("""CREATE TABLE IF NOT EXISTS client_codes (
        client_code TEXT PRIMARY KEY, order_code TEXT NOT NULL UNIQUE
    )""")
    connection.commit()
    return connection


def record(connection, code, stage):
    connection.execute(
        "INSERT INTO events(code, stage, recorded) VALUES (?, ?, ?)",
        (code, stage, datetime.now().astimezone().isoformat(timespec="seconds")),
    )


def events(connection, code):
    return connection.execute(
        "SELECT stage, recorded FROM events WHERE code = ? ORDER BY id DESC", (code,)
    ).fetchall()


def display_code(code):
    return "-".join(code[i:i + 6] for i in range(0, len(code), 6))


def normalize(code):
    return code.strip().upper().replace("-", "")


def resolve_code(connection, value):
    value = value.strip()
    if CLIENT_CODE.fullmatch(value):
        result = connection.execute(
            "SELECT order_code FROM client_codes WHERE client_code = ?", (value,),
        ).fetchone()
        return result[0] if result else None
    code = normalize(value)
    return code if CODE.fullmatch(code) else None


def render_progress(history):
    current_stage = history[0][0]
    recorded_by_stage = dict(reversed(history))
    current_index = (
        DELIVERY_STAGES.index(current_stage)
        if current_stage in DELIVERY_STAGES else None
    )
    rows = []
    for index, stage in enumerate(DELIVERY_STAGES):
        label = html.escape(STAGES[stage])
        selected = ' aria-current="step"' if stage == current_stage else ""
        if stage in recorded_by_stage:
            recorded = recorded_by_stage[stage]
            detail = datetime.fromisoformat(recorded).strftime("%d.%m.%Y") if recorded else "Отмечено"
        elif current_index is not None and index > current_index:
            detail = "Ожидается"
        else:
            detail = "Этап не отмечен"
        rows.append(f"<li{selected}>{label}<small>{detail}</small></li>")
    status_text = html.escape(STAGES[current_stage])
    return (
        "<article><h2>Этапы доставки</h2>"
        f"<p>Текущий статус: <strong>{status_text}</strong></p>"
        f"<ol>{''.join(rows)}</ol></article>"
    )


def page(result):
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Отслеживание заказа · SECULAR</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#0a0a0b;color:#f2efe9;font:16px/1.5 system-ui,sans-serif}}
main{{max-width:680px;margin:auto;padding:40px 20px}}a{{color:inherit}}
header a{{text-decoration:none;font-weight:900;letter-spacing:.08em}}header a::before{{content:"";display:inline-block;width:10px;height:10px;background:#ff2a2a;border-radius:100%;margin-right:10px}}
h1{{line-height:1.04;font-size:clamp(34px,8vw,60px);margin:38px 0 16px}}
p,small{{color:#b7b2aa}}form,article{{background:#121214;border:1px solid #303036;border-radius:22px;padding:24px;margin-top:24px}}
label{{display:block;font-weight:700;margin-bottom:8px}}input,button{{font:inherit;border-radius:12px;padding:11px 14px}}input{{width:100%;color:#fff;background:#0a0a0b;border:1px solid #555}}
button{{background:#ff2a2a;color:#080808;border:0;font-weight:800;margin-top:14px;cursor:pointer}}
ol{{padding-left:22px}}li{{margin:10px 0}}li::marker{{color:#ff2a2a}}small{{display:block}}
li[aria-current="step"]{{font-weight:800}}li[aria-current="step"] small{{font-weight:400}}
</style></head>
<body><main><header><a href="/">SECULAR</a></header>
<h1>Отследить заказ</h1><p>Введите код, который менеджер прислал после оформления.</p>
<form action="/tracking/" method="post">
<label for="code">Код заказа</label>
<input id="code" name="code" maxlength="27" required autocomplete="off" spellcheck="false">
<button>Проверить статус</button></form>
{result}
<p><a href="https://t.me/BalenciagaPariz">Написать менеджеру</a></p>
</main></body></html>"""


def app(env, start_response):
    if env.get("PATH_INFO") != "/tracking/":
        start_response("404 Not Found", [("Content-Type", "text/plain")])
        return [b"Not found"]
    status = "200 OK"
    result = ""
    if env["REQUEST_METHOD"] == "POST":
        size = env.get("CONTENT_LENGTH") or "0"
        if not size.isdecimal() or int(size) > 1024:
            start_response("413 Payload Too Large", [])
            return [b""]
        data = parse_qs(env["wsgi.input"].read(int(size)).decode("ascii", "replace"))
        with closing(database()) as connection:
            code = resolve_code(connection, data.get("code", [""])[0])
            history = events(connection, code) if code else []
        if history:
            result = render_progress(history)
        else:
            result = "<article><p>Заказ не найден. Проверьте код или уточните его у менеджера.</p></article>"
    elif env["REQUEST_METHOD"] != "GET":
        status = "405 Method Not Allowed"
    start_response(status, [
        ("Content-Type", "text/html; charset=utf-8"),
        ("Cache-Control", "no-store"),
        ("Referrer-Policy", "no-referrer"),
        ("X-Content-Type-Options", "nosniff"),
        ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"),
    ])
    return [page(result).encode()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve")
    commands.add_parser("create")
    update = commands.add_parser("update")
    update.add_argument("code")
    update.add_argument("stage", choices=STAGES)
    args = parser.parse_args()
    with closing(database()) as connection:
        if args.command == "create":
            code = secrets.token_hex(12).upper()
            with connection:
                record(connection, code, "accepted")
            print(display_code(code))
        if args.command == "update":
            code = normalize(args.code)
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                history = events(connection, code)
                if not history:
                    parser.error("order not found")
                if history[0][0] != args.stage:
                    record(connection, code, args.stage)
            print(STAGES[args.stage])
    if args.command == "serve":
        with make_server("127.0.0.1", 8765, app) as server:
            server.serve_forever()


if __name__ == "__main__":
    main()
