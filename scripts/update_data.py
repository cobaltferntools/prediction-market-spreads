#!/usr/bin/env python3
"""Build the live Polymarket + Kalshi tracker data for GitHub Pages.

Writes docs/data.json, docs/data.csv and docs/meta.json (docs/index.html is static and reads data.json).

Data sources (public, logged-out, no API key):
  * Polymarket Gamma API: /events/keyset, active events, highest 24h volume first.
  * Kalshi public trade API: /markets?limit=1000&status=open&mve_filter=exclude, sequential pages with
    200 ms spacing (the same pattern as cobaltfern/prediction-markets-feed 0.1.6), plus one /series lookup.

Python 3.8+ standard library only. Built by Cobaltfern Tools.
"""
import csv
import gzip
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(ROOT, "docs")

UA = "CobaltfernTools-prediction-market-spreads/1.0 (+https://github.com/cobaltferntools/prediction-market-spreads)"
TIMEOUT = 20

KALSHI_API = "https://api.elections.kalshi.com/trade-api/v2"
KALSHI_SPACING_S = 0.2          # 200 ms between sequential Kalshi requests
KALSHI_MAX_PAGES = 200         # safety cap; the full open catalogue is ~80-130 pages

POLY_API = "https://gamma-api.polymarket.com"
POLY_PAGES = 12                # 12 x 100 events, ordered by 24h volume desc

TOP_N = 50
PER_VENUE_VOLUME = 15          # top by 24h volume, per venue
PER_VENUE_MOVERS = 10          # top by |24h move|, per venue (volume floor applied)
MOVER_MIN_VOLUME = {"polymarket": 5000.0, "kalshi": 500.0}   # USD / contracts traded in 24h

FIELDS = [
    "rank", "venue", "venueName", "marketId", "question", "outcomeLabel", "probabilityOf",
    "probability", "yesBid", "yesAsk", "spread", "priceChange24h", "volume24h", "volumeUnit",
    "totalVolume", "liquidity", "closeTime", "category", "url", "selectedFor",
]


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def get_json(url, retries=3):
    """GET JSON with gzip support and bounded retries (429 backs off harder)."""
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={
            "User-Agent": UA,
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        })
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
                raw = res.read()
                if (res.headers.get("Content-Encoding") or "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as err:
            last = err
            if err.code in (401, 403, 404):
                break
            wait = (2.0 * (attempt + 1)) if err.code == 429 else (1.0 * (attempt + 1))
        except Exception as err:  # network error, timeout, bad JSON
            last = err
            wait = 1.0 * (attempt + 1)
        if attempt < retries:
            log("  retry {} in {:.0f}s ({})".format(url, wait, last))
            time.sleep(wait)
    raise RuntimeError("GET failed: {} ({})".format(url, last))


def num(v):
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n == n and abs(n) != float("inf") else None


def rnd(n, d=4):
    return None if n is None else round(n, d)


def clean(s):
    if not isinstance(s, str):
        return None
    t = " ".join(s.split()).strip()
    return t or None


def iso(v):
    if not v:
        return None
    s = str(v)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = datetime.strptime(s[:10], "%Y-%m-%d")
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def json_array(v):
    if isinstance(v, list):
        return v
    if isinstance(v, str) and v.strip():
        try:
            a = json.loads(v)
            return a if isinstance(a, list) else []
        except ValueError:
            return []
    return []


# ---------------------------------------------------------------- Polymarket

def fetch_polymarket():
    rows, cursor, pages, events_seen = [], None, 0, 0
    for _ in range(POLY_PAGES):
        q = {"limit": "100", "active": "true", "closed": "false",
             "order": "volume24hr", "ascending": "false"}
        if cursor:
            q["after_cursor"] = cursor
        data = get_json(POLY_API + "/events/keyset?" + urllib.parse.urlencode(q))
        events = data.get("events") if isinstance(data, dict) else None
        if not isinstance(events, list):
            raise RuntimeError("Unexpected Polymarket response shape")
        pages += 1
        events_seen += len(events)
        for e in events:
            labels = [clean(t.get("label")) for t in (e.get("tags") or []) if isinstance(t, dict)]
            labels = [x for x in labels if x]
            for m in e.get("markets") or []:
                if not m or m.get("id") is None:
                    continue
                if m.get("active") is False or m.get("closed") is True or m.get("archived") is True:
                    continue
                rows.append(norm_poly(m, e, labels))
        cursor = data.get("next_cursor")
        if not cursor or not events:
            break
        time.sleep(0.15)
    return rows, {"pages": pages, "events": events_seen, "markets": len(rows)}


def norm_poly(m, e, labels):
    outcomes = [str(x) for x in json_array(m.get("outcomes"))]
    prices = [num(x) for x in json_array(m.get("outcomePrices"))]
    bid, ask = num(m.get("bestBid")), num(m.get("bestAsk"))
    spread = num(m.get("spread"))
    if spread is None and bid is not None and ask is not None and ask >= bid:
        spread = ask - bid
    prob = prices[0] if prices else None
    event_slug, market_slug = clean(e.get("slug")), clean(m.get("slug"))
    url = "https://polymarket.com"
    if event_slug:
        url += "/event/" + event_slug
        if market_slug and market_slug != event_slug:
            url += "/" + market_slug
    elif market_slug:
        url += "/market/" + market_slug
    is_yes_no = len(outcomes) == 2 and outcomes[0].lower() == "yes"
    return {
        "venue": "polymarket",
        "venueName": "Polymarket",
        "marketId": str(m.get("id")),
        "question": clean(m.get("question")) or clean(e.get("title")) or str(m.get("id")),
        "outcomeLabel": clean(m.get("groupItemTitle")) or (None if is_yes_no else (outcomes[0] if outcomes else None)),
        "probabilityOf": outcomes[0] if outcomes else "Yes",
        "probability": rnd(prob),
        "yesBid": rnd(bid),
        "yesAsk": rnd(ask),
        "spread": rnd(spread),
        "priceChange24h": rnd(num(m.get("oneDayPriceChange"))),
        "volume24h": rnd(num(m.get("volume24hr")) or num(m.get("volume24hrClob")) or 0.0, 2),
        "volumeUnit": "USD",
        "totalVolume": rnd(num(m.get("volumeNum")) or num(m.get("volume")) or 0.0, 2),
        "liquidity": rnd(num(m.get("liquidityNum")) or num(m.get("liquidity")), 2),
        "closeTime": iso(m.get("endDate")),
        "category": labels[0] if labels else clean(m.get("category")),
        "url": url,
    }


# ---------------------------------------------------------------- Kalshi

def fetch_kalshi():
    series_map = None
    markets, cursor, pages, requests = [], None, 0, 0
    last_req = 0.0
    complete = False
    for _ in range(KALSHI_MAX_PAGES):
        q = {"limit": "1000", "status": "open", "mve_filter": "exclude"}
        if cursor:
            q["cursor"] = cursor
        wait = KALSHI_SPACING_S - (time.time() - last_req)
        if wait > 0:
            time.sleep(wait)
        data = get_json(KALSHI_API + "/markets?" + urllib.parse.urlencode(q))
        last_req = time.time()
        requests += 1
        page = data.get("markets") if isinstance(data, dict) else None
        if not isinstance(page, list):
            raise RuntimeError("Unexpected Kalshi response shape")
        pages += 1
        markets.extend(page)
        if series_map is None:  # one /series lookup after the first page (best effort)
            try:
                time.sleep(KALSHI_SPACING_S)
                s = get_json(KALSHI_API + "/series")
                last_req = time.time()
                requests += 1
                series_map = {str(x["ticker"]): x for x in (s.get("series") or []) if isinstance(x, dict) and x.get("ticker")}
            except Exception as err:
                log("  Kalshi /series lookup failed (continuing without categories): {}".format(err))
                series_map = {}
        cursor = data.get("cursor")
        if not cursor or not page:
            complete = True
            break
    event_counts = {}
    for m in markets:
        if m and m.get("event_ticker"):
            event_counts[m["event_ticker"]] = event_counts.get(m["event_ticker"], 0) + 1
    rows = []
    for m in markets:
        if not m or not m.get("ticker"):
            continue
        if str(m["ticker"]).startswith("KXMVE"):
            continue
        if m.get("status") not in ("active", "open"):
            continue
        rows.append(norm_kalshi(m, series_map or {}, event_counts))
    return rows, {"pages": pages, "requests": requests, "marketsSeen": len(markets),
                  "markets": len(rows), "complete": complete}


def norm_kalshi(m, series_map, event_counts):
    bid, ask = num(m.get("yes_bid_dollars")), num(m.get("yes_ask_dollars"))
    last, prev = num(m.get("last_price_dollars")), num(m.get("previous_price_dollars"))
    has_bid = bid is not None and bid > 0
    has_ask = ask is not None and 0 < ask <= 1
    if has_bid and has_ask and ask >= bid and ask - bid <= 0.1 + 1e-9:
        prob = (bid + ask) / 2
    elif last is not None and last > 0:
        prob = last
    elif has_bid and has_ask and ask >= bid:
        prob = (bid + ask) / 2
    else:
        prob = None
    # previous_price 0 means "no trade ~24h ago" (new market), not a real 0 price, so no 24h change then.
    change = None
    if last is not None and prev is not None and prev > 0 and last > 0:
        change = last - prev
    series = str(m.get("event_ticker") or m["ticker"]).split("-")[0]
    sinfo = series_map.get(series) or {}
    title = clean(m.get("title")) or clean(sinfo.get("title")) or m["ticker"]
    outcome = clean(m.get("yes_sub_title"))
    siblings = event_counts.get(m.get("event_ticker"), 1)
    question = title
    if outcome and siblings > 1 and outcome.lower() not in question.lower():
        question = question + " - " + outcome
    return {
        "venue": "kalshi",
        "venueName": "Kalshi",
        "marketId": str(m["ticker"]),
        "question": question,
        "outcomeLabel": outcome,
        "probabilityOf": "Yes",
        "probability": rnd(prob),
        "yesBid": rnd(bid),
        "yesAsk": rnd(ask),
        "spread": rnd(ask - bid) if bid is not None and ask is not None and ask >= bid else None,
        "priceChange24h": rnd(change),
        "volume24h": rnd(num(m.get("volume_24h_fp")) if m.get("volume_24h_fp") is not None else (num(m.get("volume_24h")) or 0.0), 2),
        "volumeUnit": "contracts",
        "totalVolume": rnd(num(m.get("volume_fp")) if m.get("volume_fp") is not None else (num(m.get("volume")) or 0.0), 2),
        "liquidity": rnd(num(m.get("open_interest_fp")) if m.get("open_interest_fp") is not None else num(m.get("open_interest")), 2),
        "closeTime": iso(m.get("close_time")),
        "category": clean(sinfo.get("category")),
        "url": "https://kalshi.com/markets/" + series.lower(),
    }


# ---------------------------------------------------------------- selection

def select(rows_by_venue):
    """Top 50 = per venue: 15 highest 24h volume + 10 biggest |24h move| (with a volume floor),
    topped up with the next highest-volume markets, alternating venues."""
    chosen, seen = [], set()

    def add(r, why):
        key = (r["venue"], r["marketId"])
        if key in seen:
            for c in chosen:
                if (c["venue"], c["marketId"]) == key and why not in c["selectedFor"]:
                    c["selectedFor"].append(why)
            return
        seen.add(key)
        c = dict(r)
        c["selectedFor"] = [why]
        chosen.append(c)

    vol_sorted, mov_sorted = {}, {}
    for venue, rows in rows_by_venue.items():
        vol_sorted[venue] = sorted(rows, key=lambda r: r["volume24h"] or 0, reverse=True)
        floor = MOVER_MIN_VOLUME.get(venue, 0)
        mov_sorted[venue] = sorted(
            [r for r in rows if r["priceChange24h"] is not None and (r["volume24h"] or 0) >= floor
             and r["probability"] is not None and 0.02 <= r["probability"] <= 0.98],
            key=lambda r: abs(r["priceChange24h"]), reverse=True)
    for venue in rows_by_venue:
        for r in vol_sorted[venue][:PER_VENUE_VOLUME]:
            add(r, "topVolume")
    for venue in rows_by_venue:
        for r in mov_sorted[venue][:PER_VENUE_MOVERS]:
            add(r, "bigMove24h")
    idx = {v: 0 for v in rows_by_venue}
    venues = list(rows_by_venue)
    while len(chosen) < TOP_N and any(idx[v] < len(vol_sorted[v]) for v in venues):
        for v in venues:
            while idx[v] < len(vol_sorted[v]):
                r = vol_sorted[v][idx[v]]
                idx[v] += 1
                before = len(chosen)
                add(r, "topVolume")
                if len(chosen) > before:
                    break
            if len(chosen) >= TOP_N:
                break
    chosen = chosen[:TOP_N]
    chosen.sort(key=lambda r: (0 if "topVolume" in r["selectedFor"] else 1))
    for i, r in enumerate(chosen, 1):
        r["rank"] = i
        r["selectedFor"] = "+".join(r["selectedFor"])
    return chosen


def write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, path)


def main():
    t0 = time.time()
    os.makedirs(DOCS, exist_ok=True)
    stats, rows_by_venue, errors = {}, {}, {}

    log("Polymarket: fetching top events by 24h volume...")
    try:
        rows, st = fetch_polymarket()
        rows_by_venue["polymarket"], stats["polymarket"] = rows, st
        log("  Polymarket: {} open markets from {} events ({} pages)".format(st["markets"], st["events"], st["pages"]))
    except Exception as err:
        errors["polymarket"] = str(err)
        log("  Polymarket failed: {}".format(err))

    log("Kalshi: scanning open non-MVE markets sequentially...")
    try:
        rows, st = fetch_kalshi()
        rows_by_venue["kalshi"], stats["kalshi"] = rows, st
        log("  Kalshi: {} open markets ({} seen, {} pages, complete={})".format(st["markets"], st["marketsSeen"], st["pages"], st["complete"]))
    except Exception as err:
        errors["kalshi"] = str(err)
        log("  Kalshi failed: {}".format(err))

    if not rows_by_venue:
        log("Both venues failed; leaving existing docs/ data untouched.")
        return 1

    chosen = select(rows_by_venue)
    counts = {v: sum(1 for r in chosen if r["venue"] == v) for v in ("polymarket", "kalshi")}
    updated = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "updatedAt": updated,
        "title": "Polymarket vs Kalshi: Top Markets, 24h Movers and Spreads",
        "count": len(chosen),
        "countsByVenue": counts,
        "scanned": {v: stats[v]["markets"] for v in stats},
        "sources": {
            "polymarket": "Polymarket public Gamma API (gamma-api.polymarket.com)",
            "kalshi": "Kalshi public market data API (api.elections.kalshi.com/trade-api/v2)",
        },
        "notes": {
            "volume": "Polymarket volume is in USD; Kalshi volume is in contracts. Rankings are computed within each venue.",
            "probability": "Price of the first listed outcome (probabilityOf), 0-1.",
            "priceChange24h": "Change in that price over ~24h, in probability points (0-1).",
            "liquidity": "Polymarket: liquidity in USD. Kalshi: open interest in contracts.",
            "selection": "Per venue: 15 highest 24h-volume markets + 10 biggest absolute 24h movers (volume floor applied), topped up by volume to 50.",
        },
        "errors": errors or None,
        "disclaimer": "Informational only. Not financial, investment or trading advice. Not affiliated with Polymarket or Kalshi.",
        "builtBy": "Cobaltfern Tools (built with AI assistance)",
        "actor": "https://apify.com/cobaltfern/prediction-markets-feed",
        "markets": chosen,
    }
    write_atomic(os.path.join(DOCS, "data.json"), json.dumps(payload, indent=1, ensure_ascii=False) + "\n")

    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in chosen:
        w.writerow(r)
    write_atomic(os.path.join(DOCS, "data.csv"), buf.getvalue())
    write_atomic(os.path.join(DOCS, "meta.json"), json.dumps({"updatedAt": updated, "count": len(chosen), "countsByVenue": counts}, indent=1) + "\n")

    log("Wrote {} rows (Polymarket {}, Kalshi {}) in {:.1f}s{}".format(
        len(chosen), counts["polymarket"], counts["kalshi"], time.time() - t0,
        "  [partial: {}]".format(", ".join(errors)) if errors else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
