#!/usr/bin/env python3
"""Consolidated RAPTOR signal digest.

Reads only JSON artifacts published by Giorgiogoldoni GitHub repositories.
It reports signal transitions, not actual holdings or broker orders.
"""
from __future__ import annotations

import html
import json
import os
import smtplib
import sys
import urllib.request
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "data" / "raptor_signal_digest_state.json"
SOURCES = {
    "RAPTOR One": "https://raw.githubusercontent.com/Giorgiogoldoni/raptor-one/main/raptor_data.json",
    "RAPTOR Two": "https://raw.githubusercontent.com/Giorgiogoldoni/raptor-two/main/raptor_two.json",
}
ONE_ALERTS = {
    ("", "BUY1"), ("WATCH", "BUY1"), ("EXIT1", "BUY1"), ("EXIT2", "BUY1"),
    ("", "BUY2"), ("WATCH", "BUY2"), ("EXIT1", "BUY2"), ("EXIT2", "BUY2"),
    ("", "BUY3"), ("WATCH", "BUY3"),
    ("BUY1", "EXIT1"), ("BUY2", "EXIT1"), ("BUY3", "EXIT1"),
    ("BUY1", "EXIT2"), ("BUY2", "EXIT2"), ("BUY3", "EXIT2"),
}
TWO_ALERTS = {
    ("USCITA", "LONG_CONF"), ("STOP", "LONG_CONF"), ("GRIGIA", "LONG_CONF"),
    ("LONG_EARLY", "LONG_CONF"), ("USCITA", "LONG_EARLY"), ("STOP", "LONG_EARLY"),
    ("GRIGIA", "LONG_EARLY"), ("LONG_CONF", "USCITA"), ("LONG_EARLY", "USCITA"),
    ("LONG_CONF", "STOP"), ("LONG_EARLY", "STOP"),
}


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Giorgiogoldoni-RAPTOR-Digest"})
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def load_state() -> dict:
    if not STATE_PATH.exists():
        return {}
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def snapshot_one(data: dict) -> dict:
    symbols = {}
    for item in data.get("data", []):
        ticker = item.get("ticker")
        if ticker:
            symbols[ticker] = {
                "signal": item.get("segnale", ""),
                "score": item.get("score"),
                "price": item.get("prezzo"),
                "name": item.get("nome", ""),
                "entry": item.get("entryDate", ""),
            }
    return {"timestamp": data.get("timestamp", ""), "regime": data.get("regime", ""), "symbols": symbols}


def snapshot_two(data: dict) -> dict:
    symbols = {}
    for item in data.get("data", []):
        ticker = item.get("ticker")
        if ticker:
            symbols[ticker] = {
                "zone": item.get("zona", ""),
                "quality": bool(item.get("quality")),
                "score": item.get("score"),
                "price": item.get("prezzo"),
                "name": item.get("nome", ""),
                "entry": item.get("entryDate", ""),
            }
    return {"timestamp": data.get("timestamp", ""), "regime": data.get("regime", ""), "symbols": symbols}


def action_for_one(new: str) -> str:
    return {"BUY1": "ACQUISTA", "BUY2": "ACQUISTA", "BUY3": "ACQUISTA",
            "EXIT1": "ALLEGGERISCI", "EXIT2": "VENDI"}.get(new, "VERIFICA")


def action_for_two(new: str) -> str:
    return {"LONG_CONF": "ACQUISTA", "LONG_EARLY": "ACQUISTA",
            "USCITA": "VENDI", "STOP": "STOP"}.get(new, "VERIFICA")


def build_events(previous: dict, current: dict) -> list[dict]:
    events = []
    old_one = previous.get("sources", {}).get("RAPTOR One", {})
    old_two = previous.get("sources", {}).get("RAPTOR Two", {})

    if old_one.get("timestamp") != current["RAPTOR One"]["timestamp"]:
        old_symbols = old_one.get("symbols", {})
        for ticker, item in current["RAPTOR One"]["symbols"].items():
            old = old_symbols.get(ticker, {}).get("signal", "")
            new = item.get("signal", "")
            try:
                score_ok = float(item.get("score") or 0) >= 50
            except (TypeError, ValueError):
                score_ok = False
            if old != new and (old, new) in ONE_ALERTS and score_ok:
                events.append({
                    "ticker": ticker, "name": item.get("name", ""), "source": "RAPTOR One",
                    "action": action_for_one(new), "transition": f"{old or '—'} → {new}",
                    "score": item.get("score"), "price": item.get("price"), "entry": item.get("entry"),
                })

    if old_two.get("timestamp") != current["RAPTOR Two"]["timestamp"]:
        old_symbols = old_two.get("symbols", {})
        for ticker, item in current["RAPTOR Two"]["symbols"].items():
            old = old_symbols.get(ticker, {}).get("zone", "")
            new = item.get("zone", "")
            try:
                score_ok = float(item.get("score") or 0) >= 55
            except (TypeError, ValueError):
                score_ok = False
            if item.get("quality") and old and new and old != new and (old, new) in TWO_ALERTS and score_ok:
                events.append({
                    "ticker": ticker, "name": item.get("name", ""), "source": "RAPTOR Two",
                    "action": action_for_two(new), "transition": f"{old} → {new}",
                    "score": item.get("score"), "price": item.get("price"), "entry": item.get("entry"),
                })
    return events


def render(events: list[dict], current: dict, now: datetime) -> tuple[str, str]:
    # Deduplicate the same ticker/action across engines while retaining provenance.
    grouped = {}
    for event in events:
        key = (event["ticker"], event["action"])
        if key not in grouped:
            grouped[key] = dict(event)
            grouped[key]["sources"] = [event["source"]]
            grouped[key]["transitions"] = [event["transition"]]
        else:
            if event["source"] not in grouped[key]["sources"]:
                grouped[key]["sources"].append(event["source"])
            grouped[key]["transitions"].append(event["transition"])

    rows = []
    for event in grouped.values():
        rows.append(
            f"- {event['action']} — {event['ticker']} ({event['name']}) | "
            f"{' / '.join(event['sources'])} | {'; '.join(event['transitions'])} | "
            f"score {event.get('score', 'n/d')} | prezzo {event.get('price', 'n/d')} | "
            f"riferimento ingresso {event.get('entry') or 'n/d'}"
        )

    source_lines = [
        f"- {name}: dati {snap.get('timestamp') or 'n/d'} | regime {snap.get('regime') or 'n/d'}"
        for name, snap in current.items()
    ]
    text_body = (
        "RAPTOR — RIEPILOGO SEGNALI CONSOLIDATO\n"
        f"{now.strftime('%d/%m/%Y %H:%M')} Europe/Rome\n\n"
        + ("\n".join(rows) if rows else "Nessun nuovo cambio operativo.")
        + "\n\nAGGIORNAMENTO FONTI\n" + "\n".join(source_lines)
        + "\n\nNOTA: sono transizioni dei motori, non posizioni effettivamente detenute né ordini impartiti. "
          "MANTIENI riguarda solo posizioni reali/PAPER registrate nei rispettivi portafogli."
    )
    html_rows = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            html.escape(e["action"]), html.escape(e["ticker"]), html.escape(e["name"]),
            html.escape(" / ".join(e["sources"])), html.escape("; ".join(e["transitions"])),
            html.escape(str(e.get("score", "n/d"))),
        ) for e in grouped.values()
    )
    if not html_rows:
        html_rows = "<tr><td colspan='6'>Nessun nuovo cambio operativo</td></tr>"
    html_body = (
        "<html><body style='font-family:Arial,sans-serif;line-height:1.45'>"
        "<h2>RAPTOR — Riepilogo segnali consolidato</h2>"
        f"<p>{now.strftime('%d/%m/%Y %H:%M')} Europe/Rome</p>"
        "<table cellpadding='7' cellspacing='0' border='1' style='border-collapse:collapse'>"
        "<tr><th>Azione</th><th>Ticker</th><th>Strumento</th><th>Motore</th><th>Transizione</th><th>Score</th></tr>"
        + html_rows + "</table><h3>Aggiornamento fonti</h3><ul>"
        + "".join(f"<li>{html.escape(line[2:])}</li>" for line in source_lines)
        + "</ul><p><b>Nota:</b> transizioni dei motori, non posizioni detenute né ordini. "
          "MANTIENI riguarda solo posizioni reali/PAPER registrate nei rispettivi portafogli.</p>"
        "</body></html>"
    )
    return text_body, html_body


def send_email(subject: str, text_body: str, html_body: str) -> None:
    user = os.environ.get("EMAIL_USER", "").strip()
    password = os.environ.get("EMAIL_PASS", "").strip()
    if not user or not password:
        raise RuntimeError("EMAIL_USER/EMAIL_PASS mancanti nei secrets di raptor-portafoglio.")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = user
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(user, password)
        smtp.send_message(msg)


def main() -> None:
    now = datetime.now(ZoneInfo("Europe/Rome"))
    current_raw = {name: fetch_json(url) for name, url in SOURCES.items()}
    current = {
        "RAPTOR One": snapshot_one(current_raw["RAPTOR One"]),
        "RAPTOR Two": snapshot_two(current_raw["RAPTOR Two"]),
    }
    previous = load_state()
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)

    if not previous.get("initialized"):
        STATE_PATH.write_text(json.dumps({"initialized": True, "sources": current}, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Baseline iniziale registrata: nessuna email inviata per non trasformare i segnali già esistenti in nuovi alert.")
        return

    events = build_events(previous, current)
    regime_events = []
    for name, snap in current.items():
        old_regime = previous.get("sources", {}).get(name, {}).get("regime", "")
        if old_regime and snap.get("regime") and old_regime != snap["regime"]:
            regime_events.append(f"{name}: {old_regime} → {snap['regime']}")

    if events or regime_events:
        text_body, html_body = render(events, current, now)
        if regime_events:
            text_body += "\n\nCAMBI DI REGIME\n" + "\n".join(f"- {x}" for x in regime_events)
            html_body = html_body.replace("</body>", "<h3>Cambi di regime</h3><ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in regime_events) + "</ul></body>")
        subject = f"RAPTOR consolidato — {len(events)} transizioni · {len(regime_events)} cambi regime"
        send_email(subject, text_body, html_body)
        print(f"Email consolidata inviata: {len(events)} transizioni; {len(regime_events)} cambi regime.")
    else:
        print("Nessuna nuova transizione: email non inviata.")

    STATE_PATH.write_text(json.dumps({"initialized": True, "sources": current}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERRORE RAPTOR DIGEST: {exc}", file=sys.stderr)
        raise
