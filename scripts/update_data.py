#!/usr/bin/env python3
"""Build the live Polymarket + Kalshi tracker data for GitHub Pages.

Writes docs/data.json, docs/data.csv, docs/spreads.csv, docs/meta.json and docs/history.json (docs/index.html is static and reads data.json).

Also matches overlapping Polymarket <-> Kalshi markets (crossVenuePairs): gross/net spread after estimated taker fees,
liquidity metrics, a resolution-match heuristic flag, and snapshot persistence (consecutiveSnapshots).
Both YES+NO orderings of every pair are stored (polyYes_kalshiNo and kalshiYes_polyNo) with their combined cost,
gross and estimated net spread, and every market and pair carries a stable deterministic id.

v1.3: per-venue pull timestamps (venueFetchedAt), venueStatus, a matchConfidence label on every pair,
and atomic failure handling: if either venue fails (exception or 0 markets returned) the script exits
non-zero BEFORE writing anything, so the previous docs/ snapshot stays exactly as it was.

v1.4: resolved / closed / settled markets (closed or resolved flag, price at 0.00 / 1.00, or past end
date) are excluded from the Top volume and 24h movers selection; an inclusive-vs-strict threshold
guard (e.g. "at least 40" vs "Above 40") downgrades the resolution flag to similar_check_rules and
caps matchConfidence at medium; every pair carries thinBook / lowLiquidityFlag.

Data sources (public, logged-out, no API key):
  * Polymarket Gamma API: /events/keyset, active events, highest 24h volume first.
  * Kalshi public trade API: /markets?limit=1000&status=open&mve_filter=exclude, sequential pages with
    200 ms spacing (the same pattern as cobaltfern/prediction-markets-feed 0.1.6), plus one /series lookup.

Python 3.8+ standard library only. Built by Cobaltfern Tools.
"""
import csv
import math
import re
import gzip
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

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

SPREADS_CSV_FIELDS = [
    "snapshot_utc", "id", "pairId", "matchScore", "polymarketId", "polymarketQuestion", "kalshiTicker", "kalshiQuestion",
    "polymarketYesBid", "polymarketYesAsk", "kalshiYesBid", "kalshiYesAsk",
    "A_buyPolyYesAsk", "A_buyKalshiNoAsk", "A_sumCost", "A_grossSpreadCents", "A_estimatedFeesCents", "A_netSpreadCents",
    "B_buyKalshiYesAsk", "B_buyPolyNoAsk", "B_sumCost", "B_grossSpreadCents", "B_estimatedFeesCents", "B_netSpreadCents",
    "cheaperOrdering", "bestDirection", "bestGrossSpreadCents", "bestEstimatedFeesCents", "bestNetSpreadCents",
    "polymarketFeeRate", "kalshiFeeRate", "resolutionMatch", "resolutionDateDiffHours", "consecutiveSnapshots", "persistence",
    "polymarketUrl", "kalshiUrl", "executable",
    "matchConfidence", "polymarketFetchedAtUtc", "kalshiFetchedAtUtc",
    "thinBook", "lowLiquidityFlag", "thresholdMismatch", "thresholdNote",
]

SETTLED_LOW = 0.005            # v1.4: probability <= 0.005 counts as priced at 0.00
SETTLED_HIGH = 0.995           # v1.4: probability >= 0.995 counts as priced at 1.00
THIN_EXTREME_SPREAD_CENTS = 5.0 # v1.4: |best gross spread| >= 5c (or no computable spread) = extreme
THIN_POLY_LIQUIDITY_USD = 1000.0
THIN_KALSHI_TOP_OF_BOOK_USD = 25.0
THIN_KALSHI_OPEN_INTEREST = 100.0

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
        "_eventTitle": clean(e.get("title")),
        "_group": clean(m.get("groupItemTitle")),
        "_question": clean(m.get("question")),
        "_outcomes": outcomes,
        "_rules": clean(m.get("description")) or clean(e.get("description")),
        "_feesEnabled": m.get("feesEnabled"),
        "_feeSchedule": m.get("feeSchedule") if isinstance(m.get("feeSchedule"), dict) else None,
        "_closed": m.get("closed") is True,
        "_resolved": (m.get("resolved") is True or m.get("automaticallyResolved") is True
                      or str(m.get("umaResolutionStatus") or "").lower() in ("resolved", "settled")),
        "_acceptingOrders": m.get("acceptingOrders"),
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
        "_title": title,
        "_siblings": siblings,
        "_rules": clean(" ".join(x for x in [m.get("rules_primary"), m.get("rules_secondary")] if isinstance(x, str) and x)),
        "_expectedExpiration": iso(m.get("expected_expiration_time")),
        "_occurrence": iso(m.get("occurrence_datetime")),
        "_closed": str(m.get("status") or "").lower() in ("closed", "settled", "determined", "finalized"),
        "_resolved": bool(m.get("result")),
        "_yesBidSize": num(m.get("yes_bid_size_fp")),
        "_yesAskSize": num(m.get("yes_ask_size_fp")),
    }


# ---------------------------------------------------------------- selection

def settled_reason(r, now):
    """v1.4: why a market counts as resolved / closed / settled, or None if it is still live."""
    if r.get("_closed"):
        return "closed"
    if r.get("_resolved"):
        return "resolved"
    pr = r.get("probability")
    if pr is not None and (pr <= SETTLED_LOW or pr >= SETTLED_HIGH):
        return "priced_0_or_1"
    ct = parse_ts(r.get("closeTime"))
    if ct is not None and now is not None and ct <= now:
        return "past_end_date"
    if r["venue"] == "polymarket" and r.get("_acceptingOrders") is False:
        return "not_accepting_orders"
    return None


def select(rows_by_venue, now=None):
    """Top 50 = per venue: 15 highest 24h volume + 10 biggest |24h move| (with a volume floor),
    topped up with the next highest-volume markets, alternating venues.
    v1.4: resolved / closed / settled markets are left out so settlement moves don't dominate."""
    chosen, seen = [], set()
    excluded = {}
    filtered = {}
    for venue, rows in rows_by_venue.items():
        keep = []
        for r in rows:
            why = settled_reason(r, now)
            if why:
                excluded[why] = excluded.get(why, 0) + 1
            else:
                keep.append(r)
        filtered[venue] = keep
    rows_by_venue = filtered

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
    return chosen, excluded


# ---------------------------------------------------------------- cross-venue matching

MATCH_MIN_JACCARD = 0.80      # IDF-weighted token Jaccard required to call two markets the same question
MATCH_MIN_SHARED = 2         # at least this many shared content tokens
MAX_PAIRS = 150              # pairs written to data.json (sorted by estimated net spread, then gross)
HISTORY_KEEP = 28            # 28 snapshots = 7 days at a 6-hour cadence
SAME_RUN_HOURS = 3.0         # a re-run within 3h replaces the latest snapshot instead of adding one
KALSHI_TAKER_RATE = 0.07     # Kalshi standard taker fee: 0.07 x C x P x (1-P) (kalshi.com/fee-schedule)

STOP = set("will the be a an of to in on at by for is are and or who what which with from as it its this that "
           "than there any does do did has have if then market resolves yes no winner win wins won next".split())
MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
RULE_STOP = STOP | set("resolve resolved resolution outcome outcomes source sources otherwise case event listed official".split())


UP_WORDS = {"above", "over", "higher", "greater", "more", "least", "exceed", "exceeds", "minimum"}
DOWN_WORDS = {"below", "under", "less", "lower", "fewer", "maximum"}
DIR_TOKENS = {"dir:up", "dir:down"}
FILLER = {"announce", "announces", "announced", "become", "becomes", "named", "name", "gets", "get"}


def tokens(s, stop=STOP):
    s = (s or "").lower().replace("\u2019", "'")
    s = s.replace("\u2191", " dir:up ").replace("\u2193", " dir:down ")
    s = re.sub(r"\bor above\b|\bor higher\b|\bor more\b|(?<=\d)\s*\+", " dir:up ", s)
    s = re.sub(r"\bor below\b|\bor lower\b|\bor less\b", " dir:down ", s)
    s = s.replace("<", " dir:down ").replace(">", " dir:up ")
    s = re.sub(r"(\d),(\d)", r"\1\2", s)
    s = re.sub(r"[^a-z0-9.:%]+", " ", s)
    out = []
    for t in s.split():
        t = t.strip(".").strip(":")
        if not t or t in stop:
            continue
        if t in UP_WORDS:
            t = "dir:up"
        elif t in DOWN_WORDS:
            t = "dir:down"
        elif len(t) >= 3 and t[:3] in MONTHS and t.isalpha():
            t = t[:3]
        out.append(t)
    return out


def parse_ts(s):
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def is_num_token(t):
    return any(ch.isdigit() for ch in t)


def poly_is_yes(r):
    outs = r.get("_outcomes") or []
    return len(outs) == 2 and outs[0].strip().lower() == "yes" and outs[1].strip().lower() == "no"


def poly_match_text(r, event_sizes):
    g = r.get("_group")
    ev = r.get("_eventTitle") or ""
    if g:
        return (ev + " " + g).strip()
    if event_sizes.get(ev, 1) <= 1:
        return r.get("_question") or ev
    return r.get("_question") or ev


def kalshi_match_text(r):
    t = r.get("_title") or r["question"]
    sub = r.get("outcomeLabel")
    if sub and (r.get("_siblings") or 1) > 1 and sub.lower() not in t.lower():
        return t + " " + sub
    return t


def build_pairs(rows_by_venue):
    """Match overlapping Polymarket <-> Kalshi binary (Yes/No) markets by IDF-weighted token similarity.
    Returns (pairs, stats)."""
    poly_rows = [r for r in rows_by_venue.get("polymarket", []) if poly_is_yes(r)]
    kal_rows = [r for r in rows_by_venue.get("kalshi", []) if not str(r["marketId"]).startswith("KXMVE")]
    ev_sizes = {}
    for r in rows_by_venue.get("polymarket", []):
        ev = r.get("_eventTitle") or ""
        ev_sizes[ev] = ev_sizes.get(ev, 0) + 1
    P = []
    for r in poly_rows:
        tk = set(tokens(poly_match_text(r, ev_sizes)))
        if len(tk) >= 2:
            P.append((r, tk))
    K = []
    for r in kal_rows:
        tk = set(tokens(kalshi_match_text(r)))
        if len(tk) >= 2:
            K.append((r, tk))
    df = {}
    for _, tk in P + K:
        for t in tk:
            df[t] = df.get(t, 0) + 1
    n_docs = len(P) + len(K)

    def idf(t):
        return math.log((n_docs + 1) / (df.get(t, 0) + 1)) + 1

    inv = {}
    for i, (_, tk) in enumerate(K):
        for t in tk:
            inv.setdefault(t, []).append(i)

    cands = []
    rejected_raw = []
    for pi, (pr, ptk) in enumerate(P):
        pool = set()
        for t in sorted(ptk, key=lambda t: df.get(t, 0))[:4]:
            lst = inv.get(t, [])
            if len(lst) < 4000:
                pool.update(lst)
        pnums = {t for t in ptk if is_num_token(t)}
        pdir = ptk & DIR_TOKENS
        wp = sum(idf(t) for t in ptk)
        for ki in pool:
            kr, ktk = K[ki]
            inter = ptk & ktk
            if len(inter) < MATCH_MIN_SHARED:
                continue
            wi = sum(idf(t) for t in inter)
            wk = sum(idf(t) for t in ktk)
            jac = wi / (wp + wk - wi)
            if jac < MATCH_MIN_JACCARD:
                if jac >= 0.55:
                    rejected_raw.append((jac, pi, ki, "below_threshold", "IDF Jaccard {:.2f} < {:.2f}".format(jac, MATCH_MIN_JACCARD)))
                continue
            knums = {t for t in ktk if is_num_token(t)}
            # Numeric tokens (years, strikes, thresholds, deadline dates) must be identical.
            if pnums != knums:
                rejected_raw.append((jac, pi, ki, "different_numbers", "Poly {} vs Kalshi {}".format(sorted(pnums) or ["none"], sorted(knums) or ["none"])))
                continue
            # Direction (above/below, up/down) must agree, otherwise opposite brackets get paired.
            kdir = ktk & DIR_TOKENS
            if pdir != kdir:
                rejected_raw.append((jac, pi, ki, "direction_mismatch", "Poly {} vs Kalshi {}".format(sorted(pdir) or ["none"], sorted(kdir) or ["none"])))
                continue
            # Every unmatched token on either side must be a known filler word; an extra place,
            # qualifier or date word (e.g. a regional sub-market) means a different question.
            non_filler = sorted(t for t in (ptk ^ ktk) if t not in FILLER)
            if non_filler:
                rejected_raw.append((jac, pi, ki, "unmatched_non_filler", "Extra tokens: " + ", ".join(non_filler[:5])))
                continue
            cands.append((jac, pi, ki))
    cands.sort(key=lambda c: -c[0])
    used_p, used_k, pairs, accepted_keys = set(), set(), [], set()
    for jac, pi, ki in cands:
        if pi in used_p or ki in used_k:
            continue
        used_p.add(pi)
        used_k.add(ki)
        accepted_keys.add((P[pi][0]["marketId"], K[ki][0]["marketId"]))
        pairs.append(make_pair(P[pi][0], K[ki][0], jac, P[pi][1], K[ki][1]))

    # Build a diverse sample of up to 25 near-miss rejected candidates for audit transparency (v2.0).
    rejected_raw.sort(key=lambda r: -r[0])
    rej_seen = set()
    by_reason = {}
    for jac, pi, ki, reason, detail in rejected_raw:
        pr, kr = P[pi][0], K[ki][0]
        rk = (pr["marketId"], kr["marketId"])
        if rk in accepted_keys or rk in rej_seen:
            continue
        rej_seen.add(rk)
        item = {
            "polymarketId": pr["marketId"],
            "polymarketTitle": pr["question"],
            "polymarketUrl": pr.get("url"),
            "kalshiTicker": kr["marketId"],
            "kalshiTitle": kr["question"],
            "kalshiUrl": kr.get("url"),
            "similarity": rnd(jac, 3),
            "rejectReason": reason,
            "detail": detail,
        }
        by_reason.setdefault(reason, []).append(item)

    rejected_sample = []
    reason_order = ["different_numbers", "direction_mismatch", "unmatched_non_filler", "below_threshold"]
    # Round-robin up to 7 per reason first for balanced auditability, then fill to 25 by similarity.
    used_rej = set()
    for reason in reason_order:
        for item in by_reason.get(reason, [])[:7]:
            k = (item["polymarketId"], item["kalshiTicker"])
            if k not in used_rej and len(rejected_sample) < 25:
                used_rej.add(k)
                rejected_sample.append(item)
    if len(rejected_sample) < 25:
        leftovers = []
        for lst in by_reason.values():
            for item in lst:
                k = (item["polymarketId"], item["kalshiTicker"])
                if k not in used_rej:
                    leftovers.append(item)
        leftovers.sort(key=lambda x: -(x["similarity"] or 0))
        for item in leftovers:
            if len(rejected_sample) >= 25:
                break
            rejected_sample.append(item)
    rejected_sample.sort(key=lambda x: -(x["similarity"] or 0))
    return pairs, {
        "polymarketYesNoMarkets": len(P),
        "kalshiMarkets": len(K),
        "matchedPairs": len(pairs),
        "rejectedCandidatesTotal": len(rej_seen),
        "rejectedSampleCount": len(rejected_sample),
    }, rejected_sample


def fee_per_contract(rate, price, exponent=1):
    if rate is None or price is None or not (0 < price < 1):
        return 0.0 if rate == 0 else None
    return rate * ((price * (1 - price)) ** (exponent or 1))


def poly_fee_rate(r):
    if r.get("_feesEnabled") is False:
        return 0.0, 1
    fs = r.get("_feeSchedule")
    if r.get("_feesEnabled") and fs and num(fs.get("rate")) is not None:
        return num(fs.get("rate")), int(num(fs.get("exponent")) or 1)
    return None, 1


def compute_ordering(yes_ask, no_side_yes_bid, yes_venue, prate, pexp):
    """One YES+NO ordering: buy YES at yes_ask on one venue + buy NO on the other venue.
    NO is bought against the other venue's YES bid, so the NO ask = 1 - that YES bid.
    yes_venue = which venue the YES leg is bought on ("polymarket" or "kalshi")."""
    out = {"sumCost": None, "grossSpreadCents": None, "estimatedFeesCents": None, "netSpreadCents": None,
           "polymarketFeeCents": None, "kalshiFeeCents": None}
    if yes_ask is None or no_side_yes_bid is None or not (0 < yes_ask < 1) or not (0 < no_side_yes_bid < 1):
        return out
    no_ask = 1 - no_side_yes_bid
    cost = yes_ask + no_ask
    gross = 1 - cost
    if yes_venue == "polymarket":
        p_leg, k_leg = yes_ask, no_ask
    else:
        p_leg, k_leg = no_ask, yes_ask
    pfee = fee_per_contract(prate, p_leg, pexp)
    kfee = fee_per_contract(KALSHI_TAKER_RATE, k_leg, 1)
    out["sumCost"] = rnd(cost, 4)
    out["grossSpreadCents"] = rnd(gross * 100, 2)
    out["polymarketFeeCents"] = rnd(pfee * 100, 3) if pfee is not None else None
    out["kalshiFeeCents"] = rnd(kfee * 100, 3) if kfee is not None else None
    if pfee is not None and kfee is not None:
        out["estimatedFeesCents"] = rnd((pfee + kfee) * 100, 3)
        out["netSpreadCents"] = rnd((gross - pfee - kfee) * 100, 2)
    return out


# v1.4 inclusive vs strict threshold wording
_UP_INCL = re.compile(r"\bat least\b|\bor more\b|\bor above\b|\bor higher\b|\bat or above\b|>=|\u2265|(?<=\d)\s*\+", re.I)
_UP_STRICT = re.compile(r"\babove\b|\bmore than\b|\bover\b|\bgreater than\b|\bhigher than\b|(?<![<>])>(?!=)", re.I)
_DOWN_INCL = re.compile(r"\bat most\b|\bor less\b|\bor fewer\b|\bor below\b|\bor lower\b|\bat or below\b|<=|\u2264", re.I)
_DOWN_STRICT = re.compile(r"\bbelow\b|\bunder\b|\bless than\b|\bfewer than\b|\blower than\b|(?<![<>])<(?!=)", re.I)


def threshold_styles(text):
    """Return {(direction, style)} for threshold wording in a market title.
    Inclusive phrases ("or above", "at least", "40+") are removed before looking for strict words."""
    t = " ".join(str(text or "").lower().replace("\u2019", "'").split())
    out = set()
    if _UP_INCL.search(t):
        out.add(("up", "inclusive"))
    if _DOWN_INCL.search(t):
        out.add(("down", "inclusive"))
    t2 = _UP_INCL.sub(" ", t)
    t2 = _DOWN_INCL.sub(" ", t2)
    if _UP_STRICT.search(t2):
        out.add(("up", "strict"))
    if _DOWN_STRICT.search(t2):
        out.add(("down", "strict"))
    return out


def _phrase(text, direction, style):
    t = " ".join(str(text or "").split())
    pats = {("up", "inclusive"): _UP_INCL, ("up", "strict"): _UP_STRICT,
            ("down", "inclusive"): _DOWN_INCL, ("down", "strict"): _DOWN_STRICT}
    m = pats[(direction, style)].search(t)
    if not m:
        return None
    tail = t[m.end():m.end() + 12]
    num = re.match(r"\s*\$?\d[\d,]*(?:\.\d+)?\s*(?:%|\u00b0[CF]?|\u00a2)?", tail)
    head = t[:m.start()]
    pre = re.search(r"(?<![\d.])\d[\d,]*(?:\.\d+)?\s*$", head)
    frag = (pre.group(0) if pre else "") + m.group(0) + (num.group(0) if num and m.group(0).strip() != "+" else "")
    return " ".join(frag.split())


def threshold_mismatch(ptext, ktext):
    """If one venue words a threshold inclusively and the other strictly (same direction),
    return a short note; otherwise None."""
    ps, ks = threshold_styles(ptext), threshold_styles(ktext)
    for d in ("up", "down"):
        for a, b in (("inclusive", "strict"), ("strict", "inclusive")):
            if (d, a) in ps and (d, b) in ks and (d, b) not in ps and (d, a) not in ks:
                pa, kb = _phrase(ptext, d, a), _phrase(ktext, d, b)
                return 'Inclusive vs strict threshold: Polymarket "{}" ({}) vs Kalshi "{}" ({}). A value exactly at the threshold can resolve differently.'.format(
                    pa or a, a, kb or b, b)
    return None


def make_pair(p, k, jac, ptk, ktk):
    pair = {
        "pairId": "P{}-K{}".format(p["marketId"], k["marketId"]),
        "matchScore": rnd(jac, 3),
        "polymarket": {
            "marketId": p["marketId"], "question": p["question"], "outcomeLabel": p.get("outcomeLabel"),
            "yesBid": p["yesBid"], "yesAsk": p["yesAsk"], "probability": p["probability"],
            "liquidityUsd": p["liquidity"], "volume24hUsd": p["volume24h"], "endDate": p["closeTime"], "url": p["url"],
        },
        "kalshi": {
            "marketId": k["marketId"], "question": k["question"],
            "yesBid": k["yesBid"], "yesAsk": k["yesAsk"], "probability": k["probability"],
            "openInterestContracts": k["liquidity"], "volume24hContracts": k["volume24h"],
            "yesBidSizeContracts": rnd(k.get("_yesBidSize"), 2), "yesAskSizeContracts": rnd(k.get("_yesAskSize"), 2),
            "closeTime": k["closeTime"], "expectedExpirationTime": k.get("_expectedExpiration"), "url": k["url"],
        },
    }
    pb, pa, kb, ka = p["yesBid"], p["yesAsk"], k["yesBid"], k["yesAsk"]
    prate, pexp = poly_fee_rate(p)
    pair["polymarket"]["takerFeeRate"] = prate
    pair["kalshi"]["takerFeeRate"] = KALSHI_TAKER_RATE
    legs = []
    # Direction A: buy YES on Polymarket (pay pa) + buy NO on Kalshi (pay 1 - kb)
    if pa is not None and kb is not None and 0 < pa < 1 and 0 < kb < 1:
        legs.append(("buy_yes_polymarket__buy_no_kalshi", 1 - (pa + (1 - kb)), pa, 1 - kb))
    # Direction B: buy YES on Kalshi (pay ka) + buy NO on Polymarket (pay 1 - pb)
    if ka is not None and pb is not None and 0 < ka < 1 and 0 < pb < 1:
        legs.append(("buy_yes_kalshi__buy_no_polymarket", 1 - (ka + (1 - pb)), 1 - pb, ka))
    pair.update({"direction": None, "grossSpreadCents": None, "grossSpreadPct": None, "estimatedFeesCents": None,
                 "netSpreadCents": None, "polymarketFeeCents": None, "kalshiFeeCents": None})
    if legs:
        d, gross, p_leg, k_leg = max(legs, key=lambda x: x[1])
        cost = 1 - gross
        pfee = fee_per_contract(prate, p_leg, pexp)
        kfee = fee_per_contract(KALSHI_TAKER_RATE, k_leg, 1)
        pair["direction"] = d
        pair["grossSpreadCents"] = rnd(gross * 100, 2)
        pair["grossSpreadPct"] = rnd(gross / cost * 100, 2) if cost > 0 else None
        pair["polymarketFeeCents"] = rnd(pfee * 100, 3) if pfee is not None else None
        pair["kalshiFeeCents"] = rnd(kfee * 100, 3) if kfee is not None else None
        if pfee is not None and kfee is not None:
            pair["estimatedFeesCents"] = rnd((pfee + kfee) * 100, 3)
            pair["netSpreadCents"] = rnd((gross - pfee - kfee) * 100, 2)
    # Both YES+NO orderings, always reported side by side (v1.2).
    #   polyYes_kalshiNo: buy YES on Polymarket (Polymarket YES ask) + buy NO on Kalshi (1 - Kalshi YES bid)
    #   kalshiYes_polyNo: buy YES on Kalshi (Kalshi YES ask) + buy NO on Polymarket (1 - Polymarket YES bid)
    ord_a = compute_ordering(pa, kb, "polymarket", prate, pexp)
    ord_a = dict({"legs": "Buy YES Polymarket + buy NO Kalshi", "buyPolyYesAsk": rnd(pa), "buyKalshiNoAsk": rnd(1 - kb) if kb is not None else None}, **ord_a)
    ord_b = compute_ordering(ka, pb, "kalshi", prate, pexp)
    ord_b = dict({"legs": "Buy YES Kalshi + buy NO Polymarket", "buyKalshiYesAsk": rnd(ka), "buyPolyNoAsk": rnd(1 - pb) if pb is not None else None}, **ord_b)
    pair["orderings"] = {"polyYes_kalshiNo": ord_a, "kalshiYes_polyNo": ord_b}
    cheaper = None
    if ord_a["sumCost"] is not None and ord_b["sumCost"] is not None:
        cheaper = "polyYes_kalshiNo" if ord_a["sumCost"] <= ord_b["sumCost"] else "kalshiYes_polyNo"
    elif ord_a["sumCost"] is not None:
        cheaper = "polyYes_kalshiNo"
    elif ord_b["sumCost"] is not None:
        cheaper = "kalshiYes_polyNo"
    pair["cheaperOrdering"] = cheaper
    pair["id"] = "pair:{}:{}".format(p["marketId"], k["marketId"])
    if p["probability"] is not None and k["probability"] is not None:
        pair["midPriceGapCents"] = rnd(abs(p["probability"] - k["probability"]) * 100, 2)
    else:
        pair["midPriceGapCents"] = None

    # Liquidity / depth: only what the public list endpoints return (no order-book depth invented).
    tob = None
    if pair["direction"] == "buy_yes_polymarket__buy_no_kalshi":
        # NO on Kalshi is bought against the YES bid, so the YES bid size is the relevant top-of-book size.
        sz = k.get("_yesBidSize")
        tob = sz * kb if sz is not None and kb is not None else None
    elif pair["direction"] == "buy_yes_kalshi__buy_no_polymarket":
        sz = k.get("_yesAskSize")
        tob = sz * ka if sz is not None and ka is not None else None
    pair["kalshiTopOfBookUsd"] = rnd(tob, 2)
    pair["polymarketLiquidityUsd"] = p["liquidity"]
    pair["executableDepthUsd"] = None  # full order-book depth is not returned by the public list endpoints used here

    # Resolution-match heuristic
    pd = parse_ts(p["closeTime"])
    kds = [parse_ts(x) for x in (k["closeTime"], k.get("_expectedExpiration"), k.get("_occurrence"))]
    diffs = [abs((pd - x).total_seconds()) / 3600 for x in kds if pd and x]
    dh = min(diffs) if diffs else None
    pr = set(tokens(p.get("_rules"), RULE_STOP))
    kr = set(tokens(k.get("_rules"), RULE_STOP))
    roverlap = (len(pr & kr) / len(pr | kr)) if pr and kr else None
    if dh is None:
        flag = "similar_check_rules"
    elif dh > 24:
        flag = "different_dates"
    elif jac >= 0.9 and (roverlap is None or roverlap >= 0.10):
        flag = "same_criteria_likely"
    else:
        flag = "similar_check_rules"
    # v1.4: inclusive ("at least 40", "40+", ">= 40") vs strict ("Above 40", "> 40") wording
    ptext = " ".join(x for x in [p.get("_question") or p["question"], p.get("_group")] if x)
    ktext = " ".join(x for x in [k.get("_title") or k["question"], k.get("outcomeLabel")] if x)
    tnote = threshold_mismatch(ptext, ktext)
    pair["thresholdMismatch"] = bool(tnote)
    pair["thresholdNote"] = tnote
    if tnote and flag == "same_criteria_likely":
        flag = "similar_check_rules"
    pair["resolutionMatch"] = flag
    pair["resolutionDateDiffHours"] = rnd(dh, 1)
    pair["rulesKeywordOverlap"] = rnd(roverlap, 3)

    # v1.4 thin-book / low-liquidity flag
    g = pair.get("grossSpreadCents")
    extreme = g is None or abs(g) >= THIN_EXTREME_SPREAD_CENTS
    reasons = []
    pl = p["liquidity"]
    if pl is None or pl < THIN_POLY_LIQUIDITY_USD:
        reasons.append("Polymarket liquidity {} < ${:,.0f}".format("unknown" if pl is None else "${:,.0f}".format(pl), THIN_POLY_LIQUIDITY_USD))
    tobv = pair["kalshiTopOfBookUsd"]
    if tobv is None or tobv < THIN_KALSHI_TOP_OF_BOOK_USD:
        reasons.append("Kalshi top of book {} < ${:,.0f}".format("unknown" if tobv is None else "${:,.2f}".format(tobv), THIN_KALSHI_TOP_OF_BOOK_USD))
    oi = k["liquidity"]
    if oi is None or oi < THIN_KALSHI_OPEN_INTEREST:
        reasons.append("Kalshi open interest {} < {:,.0f} contracts".format("unknown" if oi is None else "{:,.0f}".format(oi), THIN_KALSHI_OPEN_INTEREST))
    thin = bool(extreme and reasons)
    pair["thinBook"] = thin
    pair["lowLiquidityFlag"] = thin
    pair["thinBookReason"] = ("Extreme or unavailable spread with low liquidity: " + "; ".join(reasons)) if thin else None
    return pair


# ---------------------------------------------------------------- snapshot history

def load_history(path):
    try:
        with open(path, encoding="utf-8") as fh:
            h = json.load(fh)
        if isinstance(h, dict) and isinstance(h.get("snapshots"), list):
            return h
    except Exception:
        pass
    return {"snapshots": []}


def persistence_label(n):
    if n <= 1:
        return "1 run (new)"
    return "{} runs ({}h)".format(n, int(round((n - 1) * 6)))


def update_history(updated, pairs, chosen):
    path = os.path.join(DOCS, "history.json")
    hist = load_history(path)
    snaps = [s for s in hist["snapshots"] if isinstance(s, dict) and s.get("updatedAt")]
    now = parse_ts(updated)
    if snaps:
        last = parse_ts(snaps[-1]["updatedAt"])
        if last and now and abs((now - last).total_seconds()) / 3600 < SAME_RUN_HOURS:
            snaps = snaps[:-1]  # same 6h slot re-run: replace
    pair_ids = [p["pairId"] for p in pairs]
    pos_ids = [p["pairId"] for p in pairs if (p.get("netSpreadCents") or 0) > 0]
    mover_ids = ["{}:{}".format(r["venue"], r["marketId"]) for r in chosen]
    snaps.append({"updatedAt": updated, "pairs": pair_ids, "positiveNetPairs": pos_ids, "markets": mover_ids})
    snaps = snaps[-HISTORY_KEEP:]

    def consecutive(key, ident):
        n = 0
        for s in reversed(snaps):
            if ident in (s.get(key) or []):
                n += 1
            else:
                break
        return n

    def first_seen(key, ident):
        fs = None
        for s in reversed(snaps):
            if ident in (s.get(key) or []):
                fs = s["updatedAt"]
            else:
                break
        return fs

    for p in pairs:
        n = consecutive("pairs", p["pairId"])
        p["consecutiveSnapshots"] = n
        p["persistence"] = persistence_label(n)
        p["firstSeenAt"] = first_seen("pairs", p["pairId"])
        pn = consecutive("positiveNetPairs", p["pairId"]) if (p.get("netSpreadCents") or 0) > 0 else 0
        p["positiveNetConsecutiveSnapshots"] = pn
    for r in chosen:
        n = consecutive("markets", "{}:{}".format(r["venue"], r["marketId"]))
        r["consecutiveSnapshots"] = n
        r["persistence"] = persistence_label(n)
    out = {
        "description": "Rolling snapshot history (last {} runs, ~6h apart) used to compute consecutiveSnapshots. "
                       "pairs = matched Polymarket<->Kalshi pair IDs; positiveNetPairs = pairs whose estimated net spread was > 0; "
                       "markets = venue:marketId rows in the top-50 table.".format(HISTORY_KEEP),
        "snapshotCount": len(snaps),
        "snapshots": snaps,
    }
    write_atomic(path, json.dumps(out, separators=(",", ":"), ensure_ascii=False) + "\n")
    return len(snaps)


def match_confidence(score, flag):
    """Match-confidence label (v1.3):
    high   = matchScore >= 0.90 and resolutionMatch == same_criteria_likely
    medium = matchScore >= 0.80 or resolutionMatch == similar_check_rules
    check  = everything else (read both venues' rules before relying on the pair)."""
    sc = score if score is not None else 0.0
    if sc >= 0.90 and flag == "same_criteria_likely":
        return "high"
    if sc >= 0.80 or flag == "similar_check_rules":
        return "medium"
    return "check"


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def strip_private(r):
    return {k: v for k, v in r.items() if not k.startswith("_")}


def write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, path)


def main():
    t0 = time.time()
    os.makedirs(DOCS, exist_ok=True)
    stats, rows_by_venue, errors = {}, {}, {}
    venue_fetched = {"polymarket": None, "kalshi": None}
    venue_status = {"polymarket": "error", "kalshi": "error"}

    log("Polymarket: fetching top events by 24h volume...")
    try:
        rows, st = fetch_polymarket()
        venue_fetched["polymarket"] = utc_now()
        if not rows:
            raise RuntimeError("0 markets returned")
        rows_by_venue["polymarket"], stats["polymarket"] = rows, st
        venue_status["polymarket"] = "ok"
        log("  Polymarket: {} open markets from {} events ({} pages)".format(st["markets"], st["events"], st["pages"]))
    except Exception as err:
        errors["polymarket"] = str(err)
        venue_fetched["polymarket"] = venue_fetched["polymarket"] or utc_now()
        log("  Polymarket failed: {}".format(err))

    log("Kalshi: scanning open non-MVE markets sequentially...")
    try:
        rows, st = fetch_kalshi()
        venue_fetched["kalshi"] = utc_now()
        if not rows:
            raise RuntimeError("0 markets returned")
        rows_by_venue["kalshi"], stats["kalshi"] = rows, st
        venue_status["kalshi"] = "ok"
        log("  Kalshi: {} open markets ({} seen, {} pages, complete={})".format(st["markets"], st["marketsSeen"], st["pages"], st["complete"]))
    except Exception as err:
        errors["kalshi"] = str(err)
        venue_fetched["kalshi"] = venue_fetched["kalshi"] or utc_now()
        log("  Kalshi failed: {}".format(err))

    # v1.3 atomic failure policy: if EITHER venue failed (exception or 0 markets), do not touch any
    # docs/ output (data.json, data.csv, spreads.csv, meta.json, history.json). The previous snapshot
    # stays published unchanged and simply ages; the page shows its stale-data banner once it is > 8h old.
    if venue_status["polymarket"] != "ok" or venue_status["kalshi"] != "ok":
        log("Venue failure (venueStatus={}); exit 1 without overwriting existing docs/ data.".format(venue_status))
        return 1

    now_dt = datetime.now(timezone.utc)
    chosen, settled_excluded = select(rows_by_venue, now_dt)
    counts = {v: sum(1 for r in chosen if r["venue"] == v) for v in ("polymarket", "kalshi")}
    updated = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    next_expected = (now_dt + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    p_ts = parse_ts(venue_fetched.get("polymarket"))
    k_ts = parse_ts(venue_fetched.get("kalshi"))
    venue_pull_gap_s = int(round(abs((k_ts - p_ts).total_seconds()))) if (p_ts and k_ts) else None

    pairs, match_stats, rejected_sample = [], {}, []
    if "polymarket" in rows_by_venue and "kalshi" in rows_by_venue:
        try:
            pairs, match_stats, rejected_sample = build_pairs(rows_by_venue)
        except Exception as err:
            errors["matching"] = str(err)
            log("  Cross-venue matching failed: {}".format(err))
    else:
        errors["matching"] = "skipped: one venue failed"
    if "matching" in errors:
        log("Cross-venue matching failed; exit 1 without overwriting existing docs/ data.")
        return 1
    history_len = update_history(updated, pairs, chosen)

    # v2.0: compute matchConfidence before sorting so high-confidence pairs ALWAYS rank above medium.
    CONF_RANK = {"high": 0, "medium": 1, "check": 2}
    for pr_ in pairs:
        pr_.setdefault("id", "pair:{}:{}".format(pr_["polymarket"]["marketId"], pr_["kalshi"]["marketId"]))
        pr_["matchConfidence"] = match_confidence(pr_.get("matchScore"), pr_.get("resolutionMatch"))
        pr_["polymarketFetchedAtUtc"] = venue_fetched["polymarket"]
        pr_["kalshiFetchedAtUtc"] = venue_fetched["kalshi"]

    pairs.sort(key=lambda p: (
        CONF_RANK.get(p.get("matchConfidence"), 2),
        -(p["netSpreadCents"] if p["netSpreadCents"] is not None else -999),
        -(p["grossSpreadCents"] if p["grossSpreadCents"] is not None else -999),
    ))
    flag_counts = {}
    for p in pairs:
        flag_counts[p["resolutionMatch"]] = flag_counts.get(p["resolutionMatch"], 0) + 1
    positive_net = sum(1 for p in pairs if (p.get("netSpreadCents") or 0) > 0)
    pairs_out = pairs[:MAX_PAIRS]
    chosen_out = [strip_private(r) for r in chosen]
    for r in chosen_out:
        r["id"] = "{}:{}".format(r["venue"], r["marketId"])
        r["fetchedAtUtc"] = venue_fetched.get(r["venue"])
    conf_counts = {}
    for pr_ in pairs_out:
        conf_counts[pr_["matchConfidence"]] = conf_counts.get(pr_["matchConfidence"], 0) + 1

    payload = {
        "updatedAt": updated,
        "snapshotUtc": updated,
        "lastSuccessUtc": updated,
        "nextExpectedRunUtc": next_expected,
        "refreshEveryHours": 6,
        "venuePullGapSeconds": venue_pull_gap_s,
        "schemaVersion": "2.0",
        "venueFetchedAt": venue_fetched,
        "venueStatus": venue_status,
        "executable": False,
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
"selection": "Per venue: 15 highest 24h-volume markets + 10 biggest absolute 24h movers (volume floor applied), topped up by volume to 50. v1.4: resolved / closed / settled markets are excluded from this selection (closed or resolved flag, not accepting orders, probability <= 0.005 or >= 0.995, or end/close time already passed).",
            "crossVenuePairs": "Polymarket Yes/No markets matched to Kalshi markets by IDF-weighted token similarity of normalized titles (Jaccard >= 0.80; years/strikes/dates must be identical; above/below direction must agree; any other unmatched word must be a filler word), one-to-one.",
            "grossSpreadCents": "Best of two directions: buy YES on one venue and NO on the other at the current best asks. gross = 100 - (YES ask on venue A + NO ask on venue B), in cents per $1 pair. Positive = a price gap before fees.",
            "netSpreadCents": "Estimated net spread = gross spread minus estimated taker fees on both legs. Kalshi fee estimate: 0.07 x P x (1-P) per contract (standard schedule, multiplier 1). Polymarket fee estimate: feeSchedule.rate x [P x (1-P)]^exponent from each market's public Gamma metadata (0 if feesEnabled is false). Estimates exclude rounding, rebates and slippage.",
            "liquidityMetrics": "polymarketLiquidityUsd = Polymarket market liquidity (USD). kalshiTopOfBookUsd = size at Kalshi's best price on the leg used x that price (USD). kalshi openInterestContracts = Kalshi open interest. Full order-book depth is not returned by these endpoints, so executableDepthUsd is null.",
            "resolutionMatch": "Heuristic only: same_criteria_likely = resolution dates within 24h, match score >= 0.90 and rules keyword overlap >= 0.10; different_dates = closest resolution/expiration dates more than 24h apart; similar_check_rules = everything else. Always verify each venue's rules before trading.",
            "consecutiveSnapshots": "Number of consecutive ~6h snapshots (including this one) in which the pair/market appeared, from docs/history.json.",
            "orderings": "orderings.polyYes_kalshiNo = buy YES on Polymarket (buyPolyYesAsk) + buy NO on Kalshi (buyKalshiNoAsk = 1 - Kalshi YES bid); orderings.kalshiYes_polyNo = buy YES on Kalshi (buyKalshiYesAsk) + buy NO on Polymarket (buyPolyNoAsk = 1 - Polymarket YES bid). sumCost is the combined cost of both legs in dollars per $1 payout; gross = 100 - sumCost x 100 cents; net = gross minus estimated taker fees on both legs. cheaperOrdering names the ordering with the lower sumCost. Top-level direction/grossSpreadCents/netSpreadCents describe the better ordering.",
            "id": "Stable deterministic row id: markets use <venue>:<marketId> (polymarket:<id> / kalshi:<ticker>); pairs use pair:<polymarketId>:<kalshiTicker>.",
            "venueFetchedAt": "venueFetchedAt.{polymarket,kalshi} = exact UTC time each venue's public API pull finished. Each market carries fetchedAtUtc (its venue's pull time); each pair carries polymarketFetchedAtUtc and kalshiFetchedAtUtc. The two venues are pulled one after the other, so their prices are not simultaneous.",
            "venueStatus": "venueStatus.{polymarket,kalshi} = ok | error. If either venue fails (exception or 0 markets returned) the run exits non-zero before writing, so the previous snapshot stays published unchanged.",
"matchConfidence": "high = matchScore >= 0.90 and resolutionMatch same_criteria_likely; medium = matchScore >= 0.80 or resolutionMatch similar_check_rules; check = everything else. Heuristic only.",
            "thresholdMismatch": "v1.4: true when one venue words the threshold inclusively (at least, or more, >=, or above, N+) and the other strictly (above, more than, over, >), or at most / <= / or below vs below / under / <. Such pairs are never same_criteria_likely (downgraded to similar_check_rules) and matchConfidence is capped at medium. thresholdNote explains the mismatch.",
            "thinBook": "v1.4: thinBook / lowLiquidityFlag = true when the pair has an extreme spread (|best gross spread| >= 5 cents, or no computable spread because a leg has no quote) AND at least one venue looks thin: Polymarket liquidity < $1,000, Kalshi top-of-book size on the leg used < $25, or Kalshi open interest < 100 contracts. thinBookReason lists the triggered conditions.",
            "executable": "false: 6-hour snapshot, non-executable reference data. Quotes and depth move between runs.",
        },
        "errors": errors or None,
        "disclaimer": "Informational only. Not financial, investment or trading advice. Not affiliated with Polymarket or Kalshi.",
        "builtBy": "Cobaltfern Tools (built with AI assistance)",
        "actor": "https://apify.com/cobaltfern/prediction-markets-feed",
        "markets": chosen_out,
        "crossVenue": {
            "matchedPairs": len(pairs),
            "pairsShown": len(pairs_out),
            "positiveNetSpreadPairs": positive_net,
            "resolutionMatchCounts": flag_counts,
            "matchingStats": match_stats,
            "historySnapshots": history_len,
            "matchConfidenceCounts": conf_counts,
        },
        "crossVenuePairs": pairs_out,
        "rejectedCandidatesSample": rejected_sample,
        "selectionExcluded": {"settledOrClosed": sum(settled_excluded.values()), "byReason": settled_excluded},
        "thinBookPairs": sum(1 for x in pairs_out if x.get("thinBook")),
        "thresholdMismatchPairs": sum(1 for x in pairs_out if x.get("thresholdMismatch")),
    }
    write_atomic(os.path.join(DOCS, "data.json"), json.dumps(payload, indent=1, ensure_ascii=False) + "\n")

    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=["snapshot_utc", "id"] + FIELDS + ["consecutiveSnapshots", "persistence", "fetchedAtUtc"], extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in chosen_out:
        w.writerow(dict(r, snapshot_utc=updated))
    write_atomic(os.path.join(DOCS, "data.csv"), buf.getvalue())

    # Flat, timestamped cross-venue spreads CSV (one row per matched pair, both orderings).
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=SPREADS_CSV_FIELDS, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for pr_ in pairs_out:
        oa = (pr_.get("orderings") or {}).get("polyYes_kalshiNo") or {}
        ob = (pr_.get("orderings") or {}).get("kalshiYes_polyNo") or {}
        w.writerow({
            "snapshot_utc": updated, "id": pr_["id"], "pairId": pr_["pairId"], "matchScore": pr_["matchScore"],
            "polymarketId": pr_["polymarket"]["marketId"], "polymarketQuestion": pr_["polymarket"]["question"],
            "kalshiTicker": pr_["kalshi"]["marketId"], "kalshiQuestion": pr_["kalshi"]["question"],
            "polymarketYesBid": pr_["polymarket"]["yesBid"], "polymarketYesAsk": pr_["polymarket"]["yesAsk"],
            "kalshiYesBid": pr_["kalshi"]["yesBid"], "kalshiYesAsk": pr_["kalshi"]["yesAsk"],
            "A_buyPolyYesAsk": oa.get("buyPolyYesAsk"), "A_buyKalshiNoAsk": oa.get("buyKalshiNoAsk"), "A_sumCost": oa.get("sumCost"),
            "A_grossSpreadCents": oa.get("grossSpreadCents"), "A_estimatedFeesCents": oa.get("estimatedFeesCents"), "A_netSpreadCents": oa.get("netSpreadCents"),
            "B_buyKalshiYesAsk": ob.get("buyKalshiYesAsk"), "B_buyPolyNoAsk": ob.get("buyPolyNoAsk"), "B_sumCost": ob.get("sumCost"),
            "B_grossSpreadCents": ob.get("grossSpreadCents"), "B_estimatedFeesCents": ob.get("estimatedFeesCents"), "B_netSpreadCents": ob.get("netSpreadCents"),
            "cheaperOrdering": pr_.get("cheaperOrdering"), "bestDirection": pr_["direction"],
            "bestGrossSpreadCents": pr_["grossSpreadCents"], "bestEstimatedFeesCents": pr_["estimatedFeesCents"], "bestNetSpreadCents": pr_["netSpreadCents"],
            "polymarketFeeRate": pr_["polymarket"].get("takerFeeRate"), "kalshiFeeRate": pr_["kalshi"].get("takerFeeRate"),
            "resolutionMatch": pr_["resolutionMatch"], "resolutionDateDiffHours": pr_["resolutionDateDiffHours"],
            "consecutiveSnapshots": pr_["consecutiveSnapshots"], "persistence": pr_["persistence"],
            "polymarketUrl": pr_["polymarket"]["url"], "kalshiUrl": pr_["kalshi"]["url"],
            "executable": "false",
            "matchConfidence": pr_.get("matchConfidence"),
            "polymarketFetchedAtUtc": pr_.get("polymarketFetchedAtUtc"), "kalshiFetchedAtUtc": pr_.get("kalshiFetchedAtUtc"),
            "thinBook": "true" if pr_.get("thinBook") else "false",
            "lowLiquidityFlag": "true" if pr_.get("lowLiquidityFlag") else "false",
            "thresholdMismatch": "true" if pr_.get("thresholdMismatch") else "false",
            "thresholdNote": pr_.get("thresholdNote"),
        })
    write_atomic(os.path.join(DOCS, "spreads.csv"), buf.getvalue())
    status_obj = {
        "schemaVersion": "2.0",
        "status": "ok",
        "lastSuccessUtc": updated,
        "nextExpectedRunUtc": next_expected,
        "refreshEveryHours": 6,
        "venuePullGapSeconds": venue_pull_gap_s,
        "venueFetchedAt": venue_fetched,
        "venueStatus": venue_status,
        "matchedPairs": len(pairs),
        "matchConfidenceCounts": conf_counts,
        "rejectedSampleCount": len(rejected_sample),
        "historySnapshots": history_len,
    }
    write_atomic(os.path.join(DOCS, "status.json"), json.dumps(status_obj, indent=1) + "\n")
    write_atomic(os.path.join(DOCS, "meta.json"), json.dumps({
        "schemaVersion": "2.0",
        "updatedAt": updated,
        "lastSuccessUtc": updated,
        "nextExpectedRunUtc": next_expected,
        "refreshEveryHours": 6,
        "venuePullGapSeconds": venue_pull_gap_s,
        "count": len(chosen),
        "countsByVenue": counts,
        "matchedPairs": len(pairs),
        "rejectedSampleCount": len(rejected_sample),
        "historySnapshots": history_len,
        "venueFetchedAt": venue_fetched,
        "venueStatus": venue_status,
        "matchConfidenceCounts": conf_counts,
    }, indent=1) + "\n")

    log("Wrote {} rows (Polymarket {}, Kalshi {}), {} cross-venue pairs ({} positive net), history {} snapshots, in {:.1f}s{}".format(
        len(chosen), counts["polymarket"], counts["kalshi"], len(pairs), positive_net, history_len, time.time() - t0,
        "  [partial: {}]".format(", ".join(errors)) if errors else ""))
    log("  venueFetchedAt {} venueStatus {} matchConfidence {}".format(venue_fetched, venue_status, conf_counts))
    log("  settled/closed excluded from top-50: {} | thinBook pairs {} | thresholdMismatch pairs {}".format(
        settled_excluded, sum(1 for x in pairs_out if x.get("thinBook")), sum(1 for x in pairs_out if x.get("thresholdMismatch"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
