"""Regelset C: verwerkt de laatste dag, maakt de website en stuurt meldingen. Alleen nepgeld."""
import json, os, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pandas as pd
import requests

API = "https://api.bitvavo.com/v2"
LOG = Path("papertrade_logboek.json")
STABIEL = {"USDT", "USDC", "DAI", "EURC", "EUROP", "EURQ", "PYUSD", "FDUSD", "TUSD", "USDS"}
START, KOSTEN = 3000.0, 0.0045
nu = datetime.now(timezone.utc).date()


def haal(pad, **params):
    r = requests.get(f"{API}/{pad}", params=params, timeout=20)
    r.raise_for_status()
    return r.json()


def dagen(munt):
    df = pd.DataFrame(haal(f"{munt}-EUR/candles", interval="1d", limit=400),
                      columns=["tijd", "open", "hoog", "laag", "slot", "volume"])
    df.index = pd.to_datetime(df.pop("tijd"), unit="ms")
    df = df.sort_index().astype(float)
    df = df[df.index.date < nu]  # alleen afgesloten dagen
    df["sma50"] = df.slot.rolling(50).mean()
    df["sma200"] = df.slot.rolling(200).mean()
    df["uitbraak"] = df.slot > df.slot.shift().rolling(20).max()
    df["momentum"] = df.slot.pct_change(30)
    return df


def telegram(tekst):
    token, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT")
    if token and chat:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": chat, "text": tekst}, timeout=20)
        if not r.ok:
            print("Telegram mislukt, controleer de twee secrets")


s = json.loads(LOG.read_text()) if LOG.exists() else {
    "cash": START, "posities": {}, "trades": [], "dag": None, "reeks": 0,
    "pauze": None, "start": str(nu)}
koersen = {}
for t in haal("ticker/24h"):
    munt, _, valuta = t["market"].partition("-")
    if valuta == "EUR" and munt not in STABIEL and t.get("last"):
        koersen[munt] = (float(t["last"]), float(t.get("volumeQuote") or 0))
btc = dagen("BTC")
dag, mag = str(btc.index[-1].date()), bool(btc.slot.iloc[-1] > btc.sma200.iloc[-1])


def waarde():
    return s["cash"] + sum(p["stuks"] * koersen.get(m, (p["koop"], 0))[0]
                           for m, p in s["posities"].items())


if s["dag"] != dag:
    voor = len(s["trades"])
    top = sorted(koersen, key=lambda m: koersen[m][1], reverse=True)[:30]
    data = {}
    for munt in dict.fromkeys(list(s["posities"]) + top):
        try:
            df = dagen(munt)
            if len(df) >= 260:
                data[munt] = df
        except (requests.RequestException, ValueError):
            if munt in s["posities"]:
                raise  # later opnieuw proberen
        time.sleep(0.2)
    for munt, p in list(s["posities"].items()):
        hoogste, reden = p["koop"], None
        for r in data[munt][data[munt].index >= p["datum"]].itertuples():
            hoogste = max(hoogste, r.slot)
            if r.slot <= hoogste * 0.85:
                reden = "meebewegende stop"
            elif r.slot < r.sma50:
                reden = "slot onder SMA50"
            if reden:
                break
        if reden:
            koers = koersen[munt][0]
            opbrengst = p["stuks"] * koers * (1 - KOSTEN)
            winst = opbrengst - p["inleg"]
            s["cash"] += opbrengst
            del s["posities"][munt]
            s["trades"].append({"datum": str(nu), "actie": "VERKOOP", "munt": munt, "koers": koers,
                                "bedrag": round(opbrengst, 2), "winst": round(winst, 2),
                                "reden": reden})
            s["reeks"] = s["reeks"] + 1 if winst < 0 else 0
            if s["reeks"] >= 4:
                s["pauze"], s["reeks"] = str(nu + timedelta(days=30)), 0
    if mag and (not s["pauze"] or str(nu) >= s["pauze"]):
        kandidaten = [m for m in top if m in data and m not in s["posities"]
                      and data[m].uitbraak.iloc[-1]]
        for munt in sorted(kandidaten, key=lambda m: data[m].momentum.iloc[-1], reverse=True):
            totaal = waarde()
            bedrag = min(totaal * 0.01 / 0.15, s["cash"])
            if len(s["posities"]) >= 5 or bedrag < 10:
                break
            koers = koersen[munt][0]
            s["cash"] -= bedrag
            s["posities"][munt] = {"stuks": bedrag * (1 - KOSTEN) / koers, "inleg": bedrag,
                                   "koop": koers, "datum": str(nu)}
            s["trades"].append({"datum": str(nu), "actie": "KOOP", "munt": munt, "koers": koers,
                                "bedrag": round(bedrag, 2), "reden": "uitbraak"})
    s["dag"] = dag
    regels = [f"{t['actie']} (nep): {t['munt']} rond € {t['koers']:g}, € {t['bedrag']:.0f}"
              for t in s["trades"][voor:]]
    telegram("\n".join(regels) or "Vandaag niets te kopen of te verkopen.")
    LOG.write_text(json.dumps(s, indent=1))


def tabel(rijen, leeg):
    if not rijen:
        return f"<p>{leeg}</p>"
    return "<div>" + pd.DataFrame(rijen).fillna("").to_html(index=False, border=0) + "</div>"


posities = [{"Munt": m, "Gekocht": p["datum"], "Aankoop": p["koop"],
             "Nu": koersen.get(m, (p["koop"],))[0],
             "Resultaat %": round((koersen.get(m, (p["koop"],))[0] / p["koop"] - 1) * 100, 1)}
            for m, p in s["posities"].items()]
vandaag = [t for t in s["trades"] if t["datum"] == str(nu)]
Path("site").mkdir(exist_ok=True)
Path("site/index.html").write_text(f"""<!doctype html><html lang="nl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Crypto signalen</title><style>
:root{{color-scheme:light dark}}body{{font:16px system-ui;max-width:860px;margin:auto;padding:20px}}
section{{border:1px solid #8884;border-radius:12px;padding:4px 16px;margin:16px 0}}
div{{overflow-x:auto}}table{{border-collapse:collapse;width:100%}}
td,th{{padding:8px;border-bottom:1px solid #8884;text-align:right}}</style></head><body>
<h1>Crypto signalen</h1>
<section><h2>Vandaag</h2>{tabel(vandaag, "Niets te doen.")}</section>
<section><h2>Nepportefeuille: &euro; {waarde():,.2f}</h2>
<p>{(waarde() / START - 1) * 100:+.1f}% sinds de start. Vrij: &euro; {s["cash"]:,.2f}.
Markt (BTC-filter): <strong>{"kopen mag" if mag else "niet kopen"}</strong>.</p></section>
<section><h2>Open posities</h2>{tabel(posities, "Geen.")}</section>
<section><h2>Logboek</h2>{tabel(s["trades"][::-1], "Nog geen transacties.")}</section>
<p>Bijgewerkt {datetime.now(timezone.utc):%d-%m %H:%M} UTC. Oefenen met nepgeld, geen financieel advies.</p>
</body></html>""", encoding="utf-8")
