"""
Quota ricarica Golf nelle bollette luce Octopus.

La bolletta luce si divide in due movimenti:
- "Bolletta Luce" (Fatture, tag luce): totale meno quota Golf, divisa col partner come prima;
- "Ricarica EV Golf" (Trasporti, tag ricarica_ev/golf): la quota Golf, non divisa.

I kWh Golf giorno per giorno li calcola Home Assistant (sensor.quota_golf_giornaliera:
contatore Octopus meno Shelly dell'appartamento meno consumo base della cantina).
Periodo, kWh fatturati e totale arrivano dal PDF. Prezzo = totale / kWh fatturati.
"""
import datetime as dt
import json
import os
import re
import urllib.request

SENSOR = "sensor.quota_golf_giornaliera"
EV_CATEGORY = "Trasporti"
EV_TAGS = ["ricarica_ev", "golf"]
EV_DESCRIPTION = "Ricarica EV Golf"


class EVSplitError(Exception):
    """Quota Golf non calcolabile (configurazione, rete o dati di Home Assistant)."""


def _num(s):
    return float(s.replace(".", "").replace(",", "."))


def _date(s):
    return dt.datetime.strptime(s, "%d/%m/%Y").date()


def parse_octopus_luce(text):
    """Dati della bolletta luce Octopus dal testo delle prime pagine, o None se non lo è."""
    if not text or "BOLLETTA LUCE" not in text.upper():
        return None
    numero = re.search(r"\b(KE-\d{2}-[A-Z0-9]+-\d+)\b", text)
    periodo = re.search(r"dal\s+(\d{2}/\d{2}/\d{4})\s+al\s+(\d{2}/\d{2}/\d{4})", text, re.I)
    kwh = re.search(r"CONSUMO FATTURATO:\s*([\d.]+(?:,\d+)?)\s*kWh", text, re.I)
    totale = re.search(r"TOTALE DA PAGARE\s*([\d.]+,\d{2})", text, re.I)
    if not (numero and periodo and kwh and totale):
        return None
    return {"numero": numero.group(1), "dal": _date(periodo.group(1)), "al": _date(periodo.group(2)),
            "kwh": _num(kwh.group(1)), "totale": _num(totale.group(1))}


def fetch_golf_daily(url=None, token=None, timeout=10):
    """{giorno: kWh Golf} dal sensore di Home Assistant. Il token non finisce mai nei messaggi d'errore."""
    url = (url if url is not None else os.environ.get("HA_URL", "")).rstrip("/")
    token = token if token is not None else os.environ.get("HA_TOKEN", "")
    if not url or not token:
        raise EVSplitError("HA_URL o HA_TOKEN mancanti nel file .env")
    req = urllib.request.Request(f"{url}/api/states/{SENSOR}", headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = json.load(r)
    except Exception as e:  # rete, HTTP 401/404, JSON
        raise EVSplitError(f"Home Assistant non raggiungibile o sensore assente ({type(e).__name__})") from None
    giorni = (payload.get("attributes") or {}).get("giorni")
    if not isinstance(giorni, dict) or not giorni:
        raise EVSplitError(f"{SENSOR} senza dati (stato: {payload.get('state')})")
    try:
        return {dt.date.fromisoformat(k): float(v) for k, v in giorni.items()}
    except (TypeError, ValueError):
        raise EVSplitError(f"{SENSOR}: dati non validi") from None


def golf_share(daily, bill):
    """kWh e euro Golf nel periodo della bolletta; i giorni senza dati sono elencati, non stimati."""
    days = [bill["dal"] + dt.timedelta(n) for n in range((bill["al"] - bill["dal"]).days + 1)]
    golf_kwh = round(sum(daily[d] for d in days if d in daily), 1)
    prezzo = round(bill["totale"] / bill["kwh"], 4) if bill["kwh"] else 0.0
    quota = round(min(bill["totale"], max(0.0, golf_kwh * prezzo)), 2)
    return {"golf_kwh": golf_kwh, "prezzo": prezzo, "quota": quota,
            "mancanti": [d for d in days if d not in daily]}


def split_amounts(totale, quota):
    """(importo luce, importo ricarica): sommano sempre al totale."""
    quota = round(min(max(quota, 0.0), totale), 2)
    return round(totale - quota, 2), quota


def note_text(bill, golf_kwh, prezzo, quota):
    return (f"Bolletta {bill['numero']} ({bill['dal']:%d/%m}–{bill['al']:%d/%m/%Y}): {bill['kwh']:.0f} kWh, "
            f"{bill['totale']:.2f} €. Golf {golf_kwh} kWh × {prezzo:.4f} €/kWh = {quota:.2f} € "
            f"(stima Home Assistant).")
