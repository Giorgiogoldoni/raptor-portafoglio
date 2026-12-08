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
SNIPER_STATE_URL = "https://raw.githubusercontent.com/Giorgiogoldoni/sniperchatgpt/main/data/paper_state.json"
SNIPER_SCAN_URL = "https://raw.githubusercontent.com/Giorgiogoldoni/sniperchatgpt/main/data/last_scan_report.json"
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


def snapshot_sniper(state: dict, scan: dict) -> dict:
    positions = state.get("positions") or {}
    entries = state.get("pending_entries") or {}
    exits = state.get("pending_exits") or {}
    signals = {x.get("symbol"): x for x in state.get("signals", []) if x.get("symbol")}
    return {
        "timestamp": scan.get("generated_at") or scan.get("run_at_utc", ""),
        "paper_only": state.get("paper_only") is True,
        "freshness": scan.get("market_data_freshness", "NON DISPONIBILE"),
        "expected_last_market_date": scan.get("expected_last_market_date", "n/d"),
        "observed_last_market_date": scan.get("observed_last_market_date") or scan.get("last_completed_market_date") or "n/d",
        "positions": positions,
        "pending_entries": entries,
        "pending_exits": exits,
        "signals": signals,
    }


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
    old_paper = previous.get("sources", {}).get("SniperChatGPT PAPER", {})
    paper = current.get("SniperChatGPT PAPER", {})
    if old_paper.get("timestamp") and old_paper.get("timestamp") != paper.get("timestamp"):
        old_entries = old_paper.get("pending_entries", {})
        for ticker, entry in paper.get("pending_entries", {}).items():
            if ticker not in old_entries or old_entries.get(ticker) != entry:
                sig = paper.get("signals", {}).get(ticker, {})
                events.append({
                    "ticker": ticker, "name": sig.get("name", ""), "source": "SniperChatGPT PAPER",
                    "action": "ACQUISTA PAPER", "transition": "nuovo ingresso in attesa",
                    "score": sig.get("score"), "price": sig.get("close"), "entry": entry.get("signal_date", ""),
                })
        old_exits = old_paper.get("pending_exits", {})
        for ticker, reason in paper.get("pending_exits", {}).items():
            if ticker not in old_exits or old_exits.get(ticker) != reason:
                pos = paper.get("positions", {}).get(ticker, {})
                events.append({
                    "ticker": ticker, "name": pos.get("name", ""), "source": "SniperChatGPT PAPER",
                    "action": "VENDI PAPER", "transition": str(reason),
                    "score": "", "price": pos.get("latest_close"), "entry": pos.get("entry_date", ""),
                })
        old_positions = old_paper.get("positions", {})
        for ticker, pos in paper.get("positions", {}).items():
            if ticker not in old_positions:
                events.append({
                    "ticker": ticker, "name": pos.get("name", ""), "source": "SniperChatGPT PAPER",
                    "action": "MANTIENI PAPER", "transition": "nuova posizione PAPER aperta",
                    "score": "", "price": pos.get("latest_close"), "entry": pos.get("entry_date", ""),
                })
        for ticker, pos in old_positions.items():
            if ticker not in paper.get("positions", {}):
                events.append({
                    "ticker": ticker, "name": pos.get("name", ""), "source": "SniperChatGPT PAPER",
                    "action": "POSIZIONE CHIUSA PAPER", "transition": "non più presente nello stato PAPER",
                    "score": "", "price": pos.get("latest_close"), "entry": pos.get("entry_date", ""),
                })
        if old_paper.get("freshness") == "OK" and paper.get("freshness") != "OK":
            events.append({
                "ticker": "QUALITÀ DATI", "name": "SniperChatGPT", "source": "SniperChatGPT PAPER",
                "action": "ALERT DATI", "transition": f"freschezza {paper.get('freshness')}",
                "score": "", "price": "", "entry": "",
            })
    if paper and paper.get("paper_only") is not True:
        events.append({
            "ticker": "PAPER_ONLY", "name": "SniperChatGPT", "source": "SniperChatGPT PAPER",
            "action": "BLOCCO SICUREZZA", "transition": "stato PAPER_ONLY non confermato",
            "score": "", "price": "", "entry": "",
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
    paper = current.get("SniperChatGPT PAPER", {})
    paper_entries = paper.get("pending_entries", {})
    paper_positions = paper.get("positions", {})
    paper_exits = paper.get("pending_exits", {})
    signals = paper.get("signals", {})
    buy_lines = [
        f"- {ticker} — {signals.get(ticker, {}).get('name', 'n/d')} | data segnale {entry.get('signal_date', 'n/d')} | motivo {signals.get(ticker, {}).get('reason', 'breakout/strategia PAPER')}"
        for ticker, entry in sorted(paper_entries.items())
    ]
    hold_lines = [
        f"- {ticker} — {pos.get('name', 'n/d')} | entrata {pos.get('entry_date', 'n/d')} @ {pos.get('entry_price', 'n/d')} | ultimo close {pos.get('latest_close', 'n/d')} ({pos.get('latest_price_date', 'n/d')}) | P/L {pos.get('unrealized_return_pct', 'n/d')}% | stop {pos.get('stop_price', 'n/d')}"
        for ticker, pos in sorted(paper_positions.items())
    ]
    sell_lines = [
        f"- {ticker} — {paper_positions.get(ticker, {}).get('name', 'n/d')} | motivo {reason}"
        for ticker, reason in sorted(paper_exits.items())
    ]
    paper_sections = (
        "\n\nSNIPERCHATGPT — ACQUISTA (PAPER)\n" + ("\n".join(buy_lines) if buy_lines else "Nessun ingresso in attesa.")
        + "\n\nSNIPERCHATGPT — MANTIENI (PAPER)\n" + ("\n".join(hold_lines) if hold_lines else "Nessuna posizione aperta.")
        + "\n\nSNIPERCHATGPT — VENDI (PAPER)\n" + ("\n".join(sell_lines) if sell_lines else "Nessuna uscita in attesa.")
        + f"\n\nControllo dati PAPER: {paper.get('freshness', 'n/d')} | seduta attesa {paper.get('expected_last_market_date', 'n/d')} | osservata {paper.get('observed_last_market_date', 'n/d')}."
    )
    text_body = (
        "RAPTOR — RIEPILOGO SEGNALI CONSOLIDATO\n"
        f"{now.strftime('%d/%m/%Y %H:%M')} Europe/Rome\n\n"
        + ("\n".join(rows) if rows else "Nessun nuovo cambio operativo.")
        + "\n\nAGGIORNAMENTO FONTI\n" + "\n".join(source_lines)
        + paper_sections
        + "\n\nNOTA: le transizioni RAPTOR non sono posizioni effettivamente detenute né ordini impartiti. "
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
        + "</ul><h3>SniperChatGPT — ACQUISTA (PAPER)</h3><ul>"
        + ("".join(f"<li>{html.escape(x[2:])}</li>" for x in buy_lines) if buy_lines else "<li>Nessun ingresso in attesa.</li>")
        + "</ul><h3>SniperChatGPT — MANTIENI (PAPER)</h3><ul>"
        + ("".join(f"<li>{html.escape(x[2:])}</li>" for x in hold_lines) if hold_lines else "<li>Nessuna posizione aperta.</li>")
        + "</ul><h3>SniperChatGPT — VENDI (PAPER)</h3><ul>"
        + ("".join(f"<li>{html.escape(x[2:])}</li>" for x in sell_lines) if sell_lines else "<li>Nessuna uscita in attesa.</li>")
        + f"</ul><p>Controllo dati PAPER: {html.escape(str(paper.get('freshness', 'n/d')))} | seduta attesa {html.escape(str(paper.get('expected_last_market_date', 'n/d')))} | osservata {html.escape(str(paper.get('observed_last_market_date', 'n/d')))}.</p>"
        + "<p><b>Nota:</b> le transizioni RAPTOR non sono posizioni effettive né ordini. Le sezioni SniperChatGPT sono esclusivamente simulazioni PAPER.</p>"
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
    sniper_state = fetch_json(SNIPER_STATE_URL)
    sniper_scan = fetch_json(SNIPER_SCAN_URL)
    current = {
        "RAPTOR One": snapshot_one(current_raw["RAPTOR One"]),
        "RAPTOR Two": snapshot_two(current_raw["RAPTOR Two"]),
        "SniperChatGPT PAPER": snapshot_sniper(sniper_state, sniper_scan),
    }
    previous = load_state()
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)

    if not previous.get("initialized"):
        STATE_PATH.write_text(json.dumps({"initialized": True, "sources": current}, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Baseline iniziale registrata: nessuna email inviata per non trasformare i segnali già esistenti in nuovi alert.")
        return

    events = build_events(previous, current)
    daily_report_date = now.date().isoformat()
    daily_report_due = now.hour == 12 and now.minute >= 40 and previous.get("daily_report_date") != daily_report_date
    regime_events = []
    for name, snap in current.items():
        old_regime = previous.get("sources", {}).get(name, {}).get("regime", "")
        if old_regime and snap.get("regime") and old_regime != snap["regime"]:
            regime_events.append(f"{name}: {old_regime} → {snap['regime']}")

    if events or regime_events or daily_report_due:
        text_body, html_body = render(events, current, now)
        if regime_events:
            text_body += "\n\nCAMBI DI REGIME\n" + "\n".join(f"- {x}" for x in regime_events)
            html_body = html_body.replace("</body>", "<h3>Cambi di regime</h3><ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in regime_events) + "</ul></body>")
        daily_tag = " · riepilogo giornaliero" if daily_report_due else ""
        subject = f"RAPTOR consolidato — {len(events)} transizioni · {len(regime_events)} cambi regime{daily_tag}"
        send_email(subject, text_body, html_body)
        print(f"Email consolidata inviata: {len(events)} transizioni; {len(regime_events)} cambi regime; daily={daily_report_due}.")
    else:
        print("Nessuna nuova transizione: email non inviata.")

    new_state = {"initialized": True, "sources": current}
    if daily_report_due:
        new_state["daily_report_date"] = daily_report_date
    elif previous.get("daily_report_date"):
        new_state["daily_report_date"] = previous["daily_report_date"]
    STATE_PATH.write_text(json.dumps(new_state, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERRORE RAPTOR DIGEST: {exc}", file=sys.stderr)
        raise
