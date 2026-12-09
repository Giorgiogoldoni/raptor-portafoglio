#!/usr/bin/env python3
"""Separate TAX-ETP digest. Reads only TAX-ETP-MANAGER repository data."""
from __future__ import annotations

import hashlib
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
STATE_PATH = ROOT / "data" / "tax_email_digest_state.json"
BASE = "https://raw.githubusercontent.com/Giorgiogoldoni/TAX-ETP-MANAGER/main/data/"


def fetch_json(name: str) -> dict:
    request = urllib.request.Request(BASE + name, headers={"User-Agent": "Giorgio-TAX-Email-Digest"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def signature(value: object) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def send_email(subject: str, body: str) -> None:
    user = os.environ.get("EMAIL_USER", "").strip()
    password = os.environ.get("EMAIL_PASS", "").strip()
    if not user or not password:
        raise RuntimeError("EMAIL_USER/EMAIL_PASS mancanti nei secrets del workflow.")
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = user
    message["To"] = user
    message.set_content(body)
    message.add_alternative(
        "<html><body style='font-family:Arial,sans-serif;line-height:1.5'>"
        + "".join("<p>" + html.escape(line) + "</p>" for line in body.splitlines() if line)
        + "</body></html>",
        subtype="html",
    )
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(user, password)
        smtp.send_message(message)


def main() -> None:
    now = datetime.now(ZoneInfo("Europe/Rome"))
    targets = fetch_json("targets.json")
    portfolio = fetch_json("portfolio.json")
    ledger = fetch_json("tax_ledger.json")
    history = fetch_json("history.json")

    positions = portfolio.get("positions") or []
    models = targets.get("portfolios") or []
    losses = ledger.get("available_losses") or []
    gains = ledger.get("realized_gains") or []
    distributions = ledger.get("cash_distributions") or []
    instruments = history.get("instruments") or {}
    tickers = sorted({p.get("ticker") for p in positions if p.get("ticker")})
    covered = []
    missing = []
    for ticker in tickers:
        series = instruments.get(ticker, {}).get("prices") or []
        if series:
            covered.append(ticker)
        else:
            missing.append(ticker)

    def age_days(value: str) -> int | None:
        try:
            return (now.date() - datetime.strptime(value[:10], "%Y-%m-%d").date()).days
        except (TypeError, ValueError):
            return None

    portfolio_date = portfolio.get("as_of", "n/d")
    market_date = history.get("latest_date", "n/d")
    portfolio_age = age_days(portfolio_date)
    market_age = age_days(market_date)
    unverified = [
        p for p in positions
        if p.get("identification_status") not in ("verified", None, "")
    ]
    flags = []
    if portfolio_age is None or portfolio_age > 10:
        flags.append("posizioni personali non aggiornate")
    if history.get("status") != "ok" or market_age is None or market_age > 5:
        flags.append("storico prezzi non aggiornato")
    if missing:
        flags.append("copertura prezzi incompleta")
    if unverified:
        flags.append("strumenti da confermare")

    signatures = {
        "portfolio": signature(positions),
        "targets": signature(models),
        "ledger": signature(ledger),
    }
    previous = {}
    if STATE_PATH.exists():
        try:
            previous = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            previous = {}
    first_run = not previous.get("initialized")
    old_signatures = previous.get("signatures", {})
    changed = {key: not first_run and old_signatures.get(key) != value
               for key, value in signatures.items()}
    new_flags = sorted(set(flags) - set(previous.get("flags", [])))
    weekly_due = (
        now.weekday() == 0 and now.hour == 12 and now.minute >= 40
        and previous.get("weekly_report_date") != now.date().isoformat()
    )

    should_send = first_run or any(changed.values()) or bool(new_flags) or weekly_due
    if should_send:
        reasons = []
        if first_run:
            reasons.append("prima verifica")
        if changed.get("portfolio"):
            reasons.append("variazione posizioni personali")
        if changed.get("targets"):
            reasons.append("variazione portafogli modello")
        if changed.get("ledger"):
            reasons.append("variazione registro fiscale")
        if new_flags:
            reasons.append("nuovo avviso qualità dati")
        if weekly_due:
            reasons.append("riepilogo settimanale")

        lines = [
            "TAX-ETP-MANAGER — REPORT SEPARATO",
            f"Elaborazione: {now.strftime('%d/%m/%Y %H:%M')} (Europe/Rome)",
            "",
            "PORTAFOGLIO PERSONALE",
            f"Data del file posizioni: {portfolio_date} — anzianità: {portfolio_age if portfolio_age is not None else 'n/d'} giorni.",
            f"Strumenti registrati: {len(positions)}; identificati: {len(positions) - len(unverified)}; da verificare: {len(unverified)}.",
            "Il file rappresenta una fotografia registrata nel repository, NON una conferma delle posizioni attuali presso il broker.",
        ]
        if unverified:
            lines.append("Da verificare: " + ", ".join(
                f"{p.get('ticker') or p.get('raw_name', 'strumento')} ({p.get('identification_status')})"
                for p in unverified
            ))
        if changed.get("portfolio"):
            lines.append("È cambiato il contenuto delle posizioni registrate: verificare quantità e prezzi di carico.")
        lines += [
            "",
            "QUALITÀ E FRESCHEZZA DEI DATI",
            f"Storico: stato {history.get('status', 'n/d')}; ultima seduta {market_date}; scaricato {history.get('fetched_at', 'n/d')}.",
            f"Copertura prezzi sui ticker registrati: {len(covered)}/{len(tickers)}.",
        ]
        if missing:
            lines.append("Senza serie prezzi: " + ", ".join(missing))
        lines.append("AVVISI: " + ("; ".join(flags) if flags else "nessuno"))
        lines += [
            "",
            "PORTAFOGLI MODELLO — NON SONO POSIZIONI DETENUTE",
            f"Data obiettivi: {targets.get('as_of', 'n/d')}; modelli: {len(models)}.",
        ]
        for model in models:
            allocations = model.get("allocations") or []
            detail = ", ".join(
                f"{a.get('ticker', a.get('name', 'strumento'))} {a.get('weight', '?')}%"
                for a in allocations
            )
            lines.append(f"{model.get('name', model.get('id', 'Modello'))}: {detail}")
        if changed.get("targets"):
            lines.append("Sono cambiate le allocazioni modello: ciò NON equivale a operazioni effettuate sul dossier.")
        lines += [
            "",
            "REGISTRO FISCALE",
            f"Minusvalenze registrate: {len(losses)}; plusvalenze realizzate: {len(gains)}; distribuzioni: {len(distributions)}.",
        ]
        if not (losses or gains or distributions):
            lines.append("Registro vuoto: non si possono dedurre minusvalenze compensabili o imposte dovute.")
        if changed.get("ledger"):
            lines.append("Registro fiscale modificato: controllare le nuove registrazioni con i documenti del broker.")
        lines += [
            "",
            "Questa email segnala cambiamenti e qualità dei dati del repository. Non impartisce ordini, non certifica le posizioni del broker e non sostituisce il calcolo fiscale definitivo.",
        ]
        send_email("TAX-ETP — " + " · ".join(reasons), "\n".join(lines))
        print("Email TAX separata inviata: " + ", ".join(reasons))
    else:
        print("TAX: nessun cambiamento rilevante; nessuna email inviata.")

    state = {
        "initialized": True,
        "signatures": signatures,
        "flags": flags,
        "last_checked": now.isoformat(),
        "weekly_report_date": now.date().isoformat() if weekly_due else previous.get("weekly_report_date", ""),
    }
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERRORE TAX EMAIL: {exc}", file=sys.stderr)
        raise
