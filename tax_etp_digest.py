#!/usr/bin/env python3
"""Independent TAX-ETP-MANAGER email monitor.

Reads only the user's TAX-ETP-MANAGER GitHub JSON files.
Sends to EMAIL_USER using the SMTP credentials already used by RAPTOR.
Never interprets model target portfolios as actual personal holdings.
"""
from __future__ import annotations

import hashlib
import json
import os
import smtplib
import sys
import urllib.request
from datetime import date, datetime
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "data" / "tax_etp_digest_state.json"
BASE = "https://raw.githubusercontent.com/Giorgiogoldoni/TAX-ETP-MANAGER/main/data"
URLS = {
    "portfolio": f"{BASE}/portfolio.json",
    "ledger": f"{BASE}/tax_ledger.json",
    "market": f"{BASE}/market_snapshot.json",
}


def fetch_json(url: str) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "Giorgiogoldoni-TAX-ETP-Digest"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def digest(value: dict) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def age_days(value: str) -> int | None:
    try:
        return (date.today() - date.fromisoformat(value[:10])).days
    except (TypeError, ValueError):
        return None


def load_state() -> dict:
    if not STATE_PATH.exists():
        return {}
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def build_snapshot() -> dict:
    portfolio = fetch_json(URLS["portfolio"])
    ledger = fetch_json(URLS["ledger"])
    market = fetch_json(URLS["market"])

    portfolio_date = portfolio.get("as_of", "")
    market_date = market.get("as_of", "")
    portfolio_age = age_days(portfolio_date)
    market_age = age_days(market_date)
    positions = portfolio.get("positions") or []
    ledger_empty = not any(ledger.get(k) for k in ("available_losses", "realized_gains", "cash_distributions"))

    quality = {
        "portfolio_stale": portfolio_age is None or portfolio_age > 7,
        "market_stale": market_age is None or market_age > 5,
        "market_partial": market.get("status") != "complete",
        "ledger_empty": ledger_empty,
    }
    return {
        "portfolio_hash": digest(portfolio),
        "ledger_hash": digest(ledger),
        "portfolio_as_of": portfolio_date or "n/d",
        "portfolio_age_days": portfolio_age,
        "position_count": len(positions),
        "unverified_positions": [
            p.get("ticker") or p.get("raw_name", p.get("id", "strumento"))
            for p in positions if p.get("identification_status") != "verified"
        ],
        "ledger_counts": {
            "minusvalenze": len(ledger.get("available_losses") or []),
            "plusvalenze_realizzate": len(ledger.get("realized_gains") or []),
            "distribuzioni": len(ledger.get("cash_distributions") or []),
        },
        "market_as_of": market_date or "n/d",
        "market_age_days": market_age,
        "market_status": market.get("status", "unknown"),
        "market_instrument_count": len(market.get("instruments") or []),
        "quality": quality,
    }


def send_email(subject: str, body: str) -> None:
    user = os.environ.get("EMAIL_USER", "").strip()
    password = os.environ.get("EMAIL_PASS", "").strip()
    if not user or not password:
        raise RuntimeError("EMAIL_USER/EMAIL_PASS mancanti nei secrets del repository raptor-portafoglio.")
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = user
    message["To"] = user
    message.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(user, password)
        smtp.send_message(message)


def render(current: dict, events: list[str], now: datetime) -> str:
    lines = [
        "TAX-ETP-MANAGER — CONTROLLO FISCALE E PORTAFOGLIO",
        f"Controllo: {now.strftime('%d/%m/%Y %H:%M')} Europe/Rome",
        "",
        "EVENTI RILEVATI",
    ]
    lines.extend(f"- {event}" for event in events)
    lines += [
        "",
        "PORTAFOGLIO PERSONALE (NON PORTAFOGLI MODELLO)",
        f"- Data dichiarata: {current['portfolio_as_of']}",
        f"- Età del dato: {current['portfolio_age_days'] if current['portfolio_age_days'] is not None else 'n/d'} giorni",
        f"- Strumenti registrati: {current['position_count']}",
        f"- Identificazione da verificare: {', '.join(current['unverified_positions']) if current['unverified_positions'] else 'nessuna'}",
        "",
        "REGISTRO FISCALE",
        f"- Minusvalenze disponibili: {current['ledger_counts']['minusvalenze']}",
        f"- Plusvalenze realizzate: {current['ledger_counts']['plusvalenze_realizzate']}",
        f"- Distribuzioni: {current['ledger_counts']['distribuzioni']}",
        "",
        "QUALITÀ DEI DATI DI MERCATO",
        f"- Snapshot: {current['market_as_of']} | età {current['market_age_days'] if current['market_age_days'] is not None else 'n/d'} giorni",
        f"- Stato: {current['market_status']} | strumenti con quotazione: {current['market_instrument_count']}",
    ]
    q = current["quality"]
    if q["portfolio_stale"]:
        lines.append("- ATTENZIONE: portafoglio personale non aggiornato da oltre 7 giorni (o data assente).")
    if q["market_stale"]:
        lines.append("- ATTENZIONE: quotazioni non aggiornate da oltre 5 giorni (o data assente).")
    if q["market_partial"]:
        lines.append("- ATTENZIONE: copertura delle quotazioni dichiarata parziale.")
    if q["ledger_empty"]:
        lines.append("- ATTENZIONE: registro fiscale vuoto; non risultano caricate minusvalenze, plusvalenze o distribuzioni.")
    lines += [
        "",
        "REGOLE DI LETTURA",
        "- I portafogli modello e le watchlist non sono trattati come investimenti effettivamente detenuti.",
        "- Nessuna minusvalenza o plusvalenza viene stimata usando quotazioni vecchie o incomplete.",
        "- Questa email segnala variazioni e qualità dei dati; non impartisce ordini e non sostituisce la verifica fiscale.",
    ]
    return "\n".join(lines)


def main() -> None:
    now = datetime.now(ZoneInfo("Europe/Rome"))
    current = build_snapshot()
    previous = load_state()
    events: list[str] = []

    if not previous.get("initialized"):
        events.append("Attivazione del monitor TAX: prima fotografia dei dati.")
    else:
        if current["portfolio_hash"] != previous.get("portfolio_hash"):
            events.append("È cambiato il file del portafoglio personale: verificare quantità, prezzi medi e operazioni.")
        if current["ledger_hash"] != previous.get("ledger_hash"):
            events.append("È cambiato il registro fiscale: verificare nuove minusvalenze, plusvalenze o distribuzioni.")
        old_quality = previous.get("quality", {})
        for key, label in (
            ("portfolio_stale", "aggiornamento portafoglio personale"),
            ("market_stale", "aggiornamento quotazioni"),
            ("market_partial", "completezza delle quotazioni"),
            ("ledger_empty", "presenza di dati nel registro fiscale"),
        ):
            if current["quality"].get(key) != old_quality.get(key):
                events.append(f"È cambiato lo stato di controllo: {label}.")

    if events:
        body = render(current, events, now)
        subject = f"TAX-ETP-MANAGER — {len(events)} aggiornamento/i da verificare"
        send_email(subject, body)
        print(f"Email TAX inviata: {len(events)} evento/i.")
    else:
        print("Nessuna variazione fiscale o di qualità: email non inviata.")

    current["initialized"] = True
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERRORE TAX ETP DIGEST: {exc}", file=sys.stderr)
        raise
