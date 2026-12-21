# Polymarket vs Kalshi Tracker: Top Markets, 24h Movers & Spreads

A free, live tracker of the highest-volume and biggest 24-hour-moving open markets on **Polymarket** and **Kalshi**, with implied probability, best bid/ask, bid/ask spread and 24h volume.

**Live page:** https://cobaltferntools.github.io/prediction-market-spreads/

**Raw data (refreshed every 6 hours):**
- JSON: https://cobaltferntools.github.io/prediction-market-spreads/data.json
- CSV (top-50 markets): https://cobaltferntools.github.io/prediction-market-spreads/data.csv
- CSV (cross-venue spreads, both orderings): https://cobaltferntools.github.io/prediction-market-spreads/spreads.csv

> Need hourly alerts, custom filters, or MCP access for your AI agent? Run [\`cobaltfern/prediction-markets-feed\`](https://apify.com/cobaltfern/prediction-markets-feed) on Apify (pay per market, no monthly subscription). MCP endpoint: https://mcp.apify.com/?actors=cobaltfern/prediction-markets-feed

## What the page does

- Shows the top 50 markets: for each venue, the 15 highest 24h-volume markets and the 10 biggest absolute 24h movers (a minimum 24h volume is required so thin markets do not dominate), topped up by volume.
- Filter by venue (Polymarket / Kalshi) or by list (top volume / 24h movers), search by keyword, and sort by 24h Move, Volume, Spread, Probability or close time.
- Download the current snapshot as CSV or JSON.

## Cross-venue spreads, resolution flags and persistence

- **Cross-venue matched pairs** (crossVenuePairs in data.json): Polymarket Yes/No markets are matched one-to-one to Kalshi markets by IDF-weighted token similarity of normalized titles (Jaccard >= 0.80). Years, strikes and deadline dates must be identical, above/below direction must agree, and any other unmatched word must be a filler word, which keeps regional sub-markets and opposite brackets from being paired.
- **Gross spread** (grossSpreadCents, grossSpreadPct): best of two directions, *buy YES on one venue + buy NO on the other* at the current best asks. Gross = 100 − (YES ask on venue A + NO ask on venue B), in cents per $1 pair.
- **Estimated net spread** (netSpreadCents): gross spread minus estimated taker fees on both legs. Kalshi estimate: 0.07 × P × (1 − P) per contract (standard fee schedule, multiplier 1). Polymarket estimate: feeSchedule.rate × [P × (1 − P)]^exponent from each market's public Gamma metadata (0 when feesEnabled is false). Estimates exclude rounding, rebates and slippage.
- **Liquidity** (polymarketLiquidityUsd, kalshiTopOfBookUsd, Kalshi openInterestContracts): only fields returned by the public list endpoints. kalshiTopOfBookUsd is the contract size at Kalshi's best price on the leg used × that price. Full order-book depth is not returned by these endpoints, so executableDepthUsd is null.
- **Resolution flag** (resolutionMatch, heuristic only): same_criteria_likely = closest resolution dates within 24h, match score >= 0.90 and rules keyword overlap >= 0.10; different_dates = closest resolution/expiration dates more than 24h apart; similar_check_rules = everything else. Always verify each venue's rules before trading.
- **Persistence** (consecutiveSnapshots, persistence): number of consecutive ~6h snapshots, including the current one, in which a matched pair (or a top-50 market) appeared, computed from docs/history.json (rolling last 28 snapshots ≈ 7 days). A re-run within 3 hours replaces the latest snapshot instead of adding one.

## v1.2 additions (2026-12-19)

- **Both orderings:** every item in `crossVenuePairs` has `orderings.polyYes_kalshiNo` (buy YES on Polymarket at `buyPolyYesAsk` + buy NO on Kalshi at `buyKalshiNoAsk` = 1 − Kalshi YES bid) and `orderings.kalshiYes_polyNo` (buy YES on Kalshi at `buyKalshiYesAsk` + buy NO on Polymarket at `buyPolyNoAsk` = 1 − Polymarket YES bid). Each ordering has `sumCost` (combined cost of both legs, dollars per $1 payout), `grossSpreadCents`, `estimatedFeesCents` and `netSpreadCents`. `cheaperOrdering` names the ordering with the lower `sumCost`. The existing top-level `direction`, `grossSpreadCents` and `netSpreadCents` still describe the better ordering. The page shows both orderings side by side and outlines the cheaper one.
- **Stable IDs:** every `markets` row has `id` = `polymarket:<id>` or `kalshi:<ticker>`; every `crossVenuePairs` row has `id` = `pair:<polymarketId>:<kalshiTicker>`.
- **Non-executable label:** the page labels the cross-venue table "6-hour snapshot · Non-executable reference data (quotes and depth move between runs)". `data.json` has `"executable": false`.
- **Freshness:** the header shows "Last successful refresh" with its age. An amber banner appears if `updatedAt` is more than 8 hours old or `errors` is non-empty.
- **Flat timestamped CSV:** `docs/data.csv` starts with `snapshot_utc` and `id`. `docs/spreads.csv` has one row per matched pair with `snapshot_utc`, `id`, both orderings' legs, sums, gross/net spreads and fees, the cheaper ordering, fee rates, resolution flag and persistence.
- **Methodology & Changelog:** the page has a visible Methodology & Changelog section (v1.0, v1.1, v1.2).

## v1.3 additions (2026-12-20)

- **Per-venue pull timestamps:** `venueFetchedAt` = `{"polymarket": "...Z", "kalshi": "...Z"}` in `data.json` and `meta.json` records the exact UTC time each venue's API pull finished. Every `markets` row has `fetchedAtUtc`; every `crossVenuePairs` row has `polymarketFetchedAtUtc` and `kalshiFetchedAtUtc`. `spreads.csv` adds `matchConfidence`, `polymarketFetchedAtUtc` and `kalshiFetchedAtUtc`; `data.csv` adds `fetchedAtUtc`. The page shows the pull times in the header and under the Polymarket / Kalshi prices.
- **Match confidence:** `matchConfidence` on every pair (and in `spreads.csv`): `high` = matchScore >= 0.90 and resolutionMatch `same_criteria_likely`; `medium` = matchScore >= 0.80 or resolutionMatch `similar_check_rules`; `check` = everything else. Shown as a pill next to the match score.
- **Failure policy (atomic):** `venueStatus` = `{"polymarket": "ok"|"error", "kalshi": "ok"|"error"}` in `data.json` and `meta.json`. If either venue fails mid-refresh (exception after retries, or 0 markets returned), or cross-venue matching fails, the script exits with code 1 **before writing anything**, so `docs/data.json`, `docs/data.csv`, `docs/spreads.csv`, `docs/meta.json` and `docs/history.json` keep the previous complete snapshot. The workflow then fails without committing, the previous snapshot stays live, and the page's stale-data banner appears once that snapshot is more than 8 hours old. Data is never replaced by empty or zeroed output.
- **Shareable filter URLs:** venue, list, search, sort and direction, pair resolution filter, "positive net spread only", pair search and pair sort are synced to the URL query string (`history.replaceState`) and restored on load, e.g. `?venue=kalshi&q=fed&res=same_criteria_likely&pos=1`. A **Copy filtered link** button copies the current URL.
- **Worked example:** the Methodology section shows the exact spread and fee math on a sample pair.

## v1.4 additions (2026-12-21)

- **Resolved / closed markets excluded:** the Top volume and 24h movers selection leaves out markets that are closed or resolved, no longer accepting orders, priced at 0.00 or 1.00 (probability <= 0.005 or >= 0.995), or whose end / close time has passed, so settlement moves don't dominate. `selectionExcluded` in `data.json` counts them by reason.
- **Inclusive vs strict threshold guard:** if one venue says "at least", "or more", ">=", "or above" or "N+" and the other says "above", "more than", "over" or ">" (or "at most" / "<=" / "or below" vs "below" / "under" / "<"), the pair is downgraded from `same_criteria_likely` to `similar_check_rules` and `matchConfidence` is capped at medium. `thresholdMismatch` and `thresholdNote` are in `data.json` and `spreads.csv`.
- **Thin book flag:** `thinBook` (same value as `lowLiquidityFlag`) is true when a pair has an extreme spread (absolute best gross spread >= 5 cents, or no computable spread) and at least one venue looks thin: Polymarket liquidity < $1,000, Kalshi top-of-book < $25, or Kalshi open interest < 100 contracts. Shown as a "Thin book" badge; also in `spreads.csv`.
- **Freshness:** the amber stale-data banner now appears when the data is more than 12 hours old (two missed 6-hour refreshes) instead of 8, and the expected next refresh time is shown beside "Last successful refresh".

## Data sources

Only public, logged-out endpoints are used. No API keys, no accounts.

| Venue | Endpoint | Notes |
|---|---|---|
| Polymarket | \`https://gamma-api.polymarket.com/events/keyset\` | Active events, ordered by 24h volume (top 1,200 events) |
| Kalshi | \`https://api.elections.kalshi.com/trade-api/v2/markets?limit=1000&status=open&mve_filter=exclude\` | Full open non-combo catalogue, sequential pages spaced 200 ms apart, plus one \`/series\` lookup for categories |

Volume units differ: Polymarket volume is in USD, Kalshi volume is in contracts, so volume rankings are computed within each venue.

## Files

\`\`\`
scripts/update_data.py          Python 3.8+ standard library only; writes docs/data.json, docs/data.csv, docs/spreads.csv, docs/meta.json, docs/history.json
docs/index.html                 Static single-page tracker (vanilla HTML/CSS/JS) that reads docs/data.json
docs/data.json, docs/data.csv   Latest snapshot (includes crossVenuePairs); data.csv has snapshot_utc and id columns
docs/spreads.csv                Flat timestamped cross-venue pairs CSV with both orderings
docs/history.json               Rolling snapshot history for persistence tracking
.github/workflows/update.yml    Refreshes the data every 6 hours (and on demand) and commits docs/
\`\`\`

## Run it yourself

\`\`\`bash
python3 scripts/update_data.py
python3 -m http.server -d docs 8000   # then open http://localhost:8000
\`\`\`

## Deploy on GitHub Pages

1. Push this repository to GitHub.
2. In **Settings → Pages**, set **Source** to *Deploy from a branch*, branch \`main\`, folder \`/docs\`.
3. In **Settings → Actions → General → Workflow permissions**, allow *Read and write permissions* so the scheduled workflow can commit updated data.
4. Optionally run the *Update live market data* workflow once from the **Actions** tab.

## Disclaimer

Informational only. Not financial, investment or trading advice. Not affiliated with or endorsed by Polymarket or Kalshi. Market data belongs to the respective venues.

Built by **Cobaltfern Tools** with AI assistance.

## License

[MIT](LICENSE) © 2026 Cobaltfern Tools. The MIT license covers the code in this repository, not the underlying market data.
