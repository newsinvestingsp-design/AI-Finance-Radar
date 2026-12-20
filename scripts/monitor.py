#!/usr/bin/env python3
"""AI Finance Radar - monitor rynku.

Pobiera ceny BTC (CoinGecko) i S&P 500 (yfinance), zapisuje historię w
data/prices.json, a przy istotnym ruchu ceny prosi Claude (z narzędziem
web_search) o ustalenie przyczyny i zapisuje polski artykuł w data/news.json.

Użycie:
    python scripts/monitor.py            # normalny skan
    python scripts/monitor.py --force    # wymuś alert dla wszystkich aktywów (test)
    python scripts/monitor.py --force BTC
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
PRICES_FILE = DATA_DIR / "prices.json"
NEWS_FILE = DATA_DIR / "news.json"

MODEL = "claude-sonnet-4-6"
HISTORY_LIMIT = 700  # ~7 dni przy skanie co 15 min
NEWS_LIMIT = 200

ASSETS = {
    "BTC": {"name": "Bitcoin", "symbol": "BTC/USD", "threshold": 1.5},
    "SPX": {"name": "S&P 500", "symbol": "^GSPC", "threshold": 0.8},
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("radar")


# --------------------------------------------------------------------------- #
# Pomocnicze I/O
# --------------------------------------------------------------------------- #
def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_json(path: Path, default):
    try:
        with path.open(encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    tmp.replace(path)


def pct(new: float, old: float) -> float | None:
    if not old:
        return None
    return round((new - old) / old * 100, 4)


# --------------------------------------------------------------------------- #
# Pobieranie cen
# --------------------------------------------------------------------------- #
def fetch_btc() -> dict:
    url = "https://api.coingecko.com/api/v3/coins/markets"
    params = {
        "vs_currency": "usd",
        "ids": "bitcoin",
        "price_change_percentage": "1h,24h",
    }
    r = requests.get(url, params=params, timeout=20, headers={"Accept": "application/json"})
    r.raise_for_status()
    d = r.json()[0]
    return {
        "price": float(d["current_price"]),
        "change_1h": round(float(d.get("price_change_percentage_1h_in_currency") or 0), 4),
        "change_24h": round(float(d.get("price_change_percentage_24h_in_currency") or 0), 4),
        "high_24h": d.get("high_24h"),
        "low_24h": d.get("low_24h"),
        "currency": "USD",
        "source": "CoinGecko",
    }


def fetch_spx() -> dict:
    import yfinance as yf

    ticker = yf.Ticker("^GSPC")
    intraday = ticker.history(period="5d", interval="5m", prepost=False)
    daily = ticker.history(period="10d", interval="1d")
    if intraday.empty or daily.empty:
        raise RuntimeError("yfinance zwrócił puste dane dla ^GSPC")

    closes = intraday["Close"].dropna()
    price = float(closes.iloc[-1])
    last_ts = closes.index[-1]

    # Zmiana 1h: ostatnia cena vs cena sprzed ~60 minut (w ramach notowań)
    hour_ago = closes[closes.index <= last_ts - _timedelta_minutes(60)]
    price_1h = float(hour_ago.iloc[-1]) if not hour_ago.empty else float(closes.iloc[0])

    # Zmiana 24h: vs zamknięcie poprzedniej sesji
    daily_closes = daily["Close"].dropna()
    last_day = last_ts.date()
    prev_days = daily_closes[[idx.date() < last_day for idx in daily_closes.index]]
    prev_close = float(prev_days.iloc[-1]) if not prev_days.empty else float(daily_closes.iloc[0])

    minutes_since = (datetime.now(timezone.utc) - last_ts.to_pydatetime().astimezone(timezone.utc)).total_seconds() / 60
    return {
        "price": round(price, 2),
        "change_1h": pct(price, price_1h) or 0.0,
        "change_24h": pct(price, prev_close) or 0.0,
        "prev_close": round(prev_close, 2),
        "market_open": minutes_since < 20,
        "quote_time": last_ts.to_pydatetime().astimezone(timezone.utc).replace(microsecond=0).isoformat(),
        "currency": "USD",
        "source": "Yahoo Finance",
    }


def _timedelta_minutes(m: int):
    import pandas as pd

    return pd.Timedelta(minutes=m)


FETCHERS = {"BTC": fetch_btc, "SPX": fetch_spx}


# --------------------------------------------------------------------------- #
# Claude: analiza przyczyny ruchu
# --------------------------------------------------------------------------- #
SYSTEM_PROMPT = """Jesteś starszym analitykiem rynków finansowych i redaktorem serwisu \
„AI Finance Radar”. Piszesz wyłącznie po polsku, rzeczowo i profesjonalnie, jak \
w Bloomberg lub Reuters. Zanim odpowiesz, użyj narzędzia web_search, aby znaleźć \
najnowsze (z ostatnich godzin) wiadomości wyjaśniające ruch ceny. Nie zmyślaj faktów \
ani liczb; jeśli przyczyna nie jest jednoznaczna, napisz to wprost i wskaż najbardziej \
prawdopodobne czynniki. Nie udzielaj porad inwestycyjnych."""

ARTICLE_SCHEMA_HINT = """Zwróć odpowiedź końcową WYŁĄCZNIE jako jeden blok ```json o strukturze:
{
  "title": "konkretny, informacyjny tytuł (maks. 110 znaków)",
  "summary": "3-4 zdania wyjaśniające główną przyczynę ruchu",
  "market_impact": "2-3 zdania o wpływie na rynek i na co zwrócić uwagę",
  "key_factors": ["krótki czynnik 1", "krótki czynnik 2", "krótki czynnik 3"],
  "sentiment": "byczy | niedźwiedzi | neutralny",
  "sources": [{"title": "tytuł źródła", "url": "https://..."}]
}"""


def build_user_prompt(asset_key: str, data: dict, move_pct: float, prev_price: float | None) -> str:
    a = ASSETS[asset_key]
    direction = "wzrost" if move_pct >= 0 else "spadek"
    return f"""Radar wykrył istotny ruch ceny.

Aktywo: {a['name']} ({a['symbol']})
Czas wykrycia (UTC): {now_iso()}
Cena bieżąca: {data['price']:,.2f} USD
Poprzedni odczyt radaru: {f'{prev_price:,.2f} USD' if prev_price else 'brak'}
Zmiana względem poprzedniego odczytu: {move_pct:+.2f}% ({direction})
Zmiana 1h: {data.get('change_1h', 0):+.2f}%
Zmiana 24h: {data.get('change_24h', 0):+.2f}%

Wyszukaj najświeższe wiadomości finansowe na świecie (dane makro, decyzje banków \
centralnych, geopolityka, regulacje, przepływy ETF, wyniki spółek, likwidacje itp.) \
i ustal główną przyczynę tego ruchu. Następnie zredaguj krótki artykuł.

{ARTICLE_SCHEMA_HINT}"""


def extract_json(text: str) -> dict:
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    raw = m.group(1) if m else text[text.find("{"): text.rfind("}") + 1]
    return json.loads(raw)


def collect_search_sources(content) -> list[dict]:
    """Zbiera adresy URL z wyników web_search jako zapasowe źródła."""
    out, seen = [], set()
    for block in content:
        if getattr(block, "type", None) != "web_search_tool_result":
            continue
        results = getattr(block, "content", None)
        if not isinstance(results, list):  # obiekt błędu narzędzia
            continue
        for r in results:
            url = getattr(r, "url", None)
            if url and url not in seen:
                seen.add(url)
                out.append({"title": getattr(r, "title", url) or url, "url": url})
    return out


def get_api_key() -> str:
    """Zwraca ANTHROPIC_API_KEY bez białych znaków (np. wklejonego znaku nowej linii)."""
    return (os.environ.get("ANTHROPIC_API_KEY") or "").strip()


def log_api_key_status() -> None:
    raw = os.environ.get("ANTHROPIC_API_KEY")
    api_key = get_api_key()
    if raw is None:
        log.warning("ANTHROPIC_API_KEY: zmienna NIE istnieje w środowisku (len=0).")
    elif not api_key:
        log.warning("ANTHROPIC_API_KEY: zmienna istnieje, ale jest pusta (len(raw)=%d, len(api_key)=0).", len(raw))
    else:
        log.info("ANTHROPIC_API_KEY: wykryto klucz, len(api_key)=%d, prefiks=%s",
                 len(api_key), api_key[:7] + "…")
        if len(raw) != len(api_key):
            log.warning("ANTHROPIC_API_KEY zawierał białe znaki na początku/końcu (len(raw)=%d) - usunięto je.", len(raw))


def ask_claude(asset_key: str, data: dict, move_pct: float, prev_price: float | None) -> dict | None:
    api_key = get_api_key()
    if not api_key:
        log.warning("Brak ANTHROPIC_API_KEY (len=0) - pomijam generowanie artykułu.")
        return None

    import anthropic

    client = anthropic.Anthropic(api_key=api_key)
    messages = [{"role": "user", "content": build_user_prompt(asset_key, data, move_pct, prev_price)}]
    tools = [{"type": "web_search_20260318", "name": "web_search", "max_uses": 6}]

    all_content = []
    response = None
    for _ in range(5):  # obsługa pause_turn przy długich wyszukiwaniach
        try:
            response = client.messages.create(
                model=MODEL,
                max_tokens=16000,
                system=SYSTEM_PROMPT,
                thinking={"type": "adaptive"},
                output_config={"effort": "medium"},
                tools=tools,
                messages=messages,
            )
        except anthropic.RateLimitError as e:
            log.error("Limit zapytań Anthropic API: %s", e)
            return None
        except anthropic.APIStatusError as e:
            log.error("Błąd Anthropic API (%s): %s", e.status_code, e.message)
            return None
        except anthropic.APIConnectionError as e:
            log.error("Brak połączenia z Anthropic API: %s", e)
            return None

        all_content.extend(response.content)
        if response.stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": response.content})
            continue
        break

    if response is None or response.stop_reason == "refusal":
        log.error("Model odmówił odpowiedzi lub brak odpowiedzi.")
        return None

    text = "".join(b.text for b in response.content if b.type == "text")
    try:
        article = extract_json(text)
    except (json.JSONDecodeError, ValueError):
        log.error("Nie udało się sparsować JSON z odpowiedzi modelu:\n%s", text[:2000])
        return None

    sources = [s for s in article.get("sources", []) if isinstance(s, dict) and s.get("url")]
    if not sources:
        sources = collect_search_sources(all_content)
    article["sources"] = sources[:6]
    log.info("Claude: %s (in=%s, out=%s tokenów)", article.get("title"),
             response.usage.input_tokens, response.usage.output_tokens)
    return article


# --------------------------------------------------------------------------- #
# Główna logika
# --------------------------------------------------------------------------- #
def main() -> int:
    parser = argparse.ArgumentParser(description="AI Finance Radar - monitor")
    parser.add_argument("--force", nargs="*", metavar="ASSET",
                        help="wymuś alert (bez argumentów: wszystkie aktywa, np. --force BTC)")
    args = parser.parse_args()

    forced: set[str] = set()
    if args.force is not None:
        forced = {a.upper() for a in args.force} or set(ASSETS)
        unknown = forced - set(ASSETS)
        if unknown:
            parser.error(f"nieznane aktywa: {', '.join(sorted(unknown))}")

    log_api_key_status()

    prices = load_json(PRICES_FILE, {})
    prices.setdefault("assets", {})
    prices.setdefault("history", {})
    news = load_json(NEWS_FILE, [])
    scan_time = now_iso()
    errors: list[str] = []
    new_articles = 0

    for key, meta in ASSETS.items():
        try:
            data = FETCHERS[key]()
        except Exception as e:  # noqa: BLE001 - jeden błąd źródła nie zatrzymuje radaru
            log.error("Nie udało się pobrać %s: %s", key, e)
            errors.append(f"{key}: {e}")
            continue

        history = prices["history"].setdefault(key, [])
        prev_price = history[-1]["price"] if history else None
        move = pct(data["price"], prev_price) if prev_price else 0.0
        move = move or 0.0
        threshold = meta["threshold"]
        triggered = abs(move) > threshold
        is_forced = key in forced

        log.info("%s: %.2f USD | vs poprzedni odczyt %+.3f%% (próg %.1f%%) | 1h %+.2f%% | 24h %+.2f%%",
                 key, data["price"], move, threshold, data["change_1h"], data["change_24h"])

        alert = None
        if triggered or is_forced:
            # Przy wymuszeniu bez dużego ruchu opisujemy ruch 1h (bardziej informacyjny)
            effective_move = move if triggered else (data["change_1h"] or move)
            log.info("%s: %s - pytam Claude o przyczynę...", key, "ALERT" if triggered else "WYMUSZENIE")
            article = ask_claude(key, data, effective_move, prev_price)
            if article:
                alert = {
                    "id": uuid.uuid4().hex[:12],
                    "asset": key,
                    "asset_name": meta["name"],
                    "title": article.get("title", f"{meta['name']}: istotny ruch ceny"),
                    "change_pct": round(effective_move, 2),
                    "change_basis": "poprzedni odczyt" if triggered else "1h",
                    "direction": "up" if effective_move >= 0 else "down",
                    "price": data["price"],
                    "change_1h": data["change_1h"],
                    "change_24h": data["change_24h"],
                    "timestamp": scan_time,
                    "summary": article.get("summary", ""),
                    "market_impact": article.get("market_impact", ""),
                    "key_factors": article.get("key_factors", [])[:5],
                    "sentiment": article.get("sentiment", "neutralny"),
                    "sources": article["sources"],
                    "forced": is_forced and not triggered,
                    "model": MODEL,
                }
                news.insert(0, alert)
                new_articles += 1

        prices["assets"][key] = {
            **data,
            "name": meta["name"],
            "symbol": meta["symbol"],
            "threshold": threshold,
            "change_since_last_scan": round(move, 4),
            "updated": scan_time,
        }
        history.append({"t": scan_time, "price": data["price"]})
        del history[:-HISTORY_LIMIT]

    prices["last_scan"] = scan_time
    prices["status"] = "error" if len(errors) == len(ASSETS) else ("degraded" if errors else "ok")
    prices["errors"] = errors
    prices["scan_interval_minutes"] = 15
    save_json(PRICES_FILE, prices)

    if new_articles:
        save_json(NEWS_FILE, news[:NEWS_LIMIT])
    elif not NEWS_FILE.exists():
        save_json(NEWS_FILE, [])

    log.info("Skan zakończony: status=%s, nowe artykuły=%d", prices["status"], new_articles)
    return 1 if prices["status"] == "error" else 0


if __name__ == "__main__":
    sys.exit(main())
