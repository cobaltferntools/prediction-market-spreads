# Polymarket vs Kalshi Tracker: Top Markets, 24h Movers & Spreads

A free, live tracker of the highest-volume and biggest 24-hour-moving open markets on **Polymarket** and **Kalshi**, with implied probability, best bid/ask, bid/ask spread and 24h volume.

**Live page:** https://cobaltferntools.github.io/prediction-market-spreads/

**Raw data (refreshed every 6 hours):**
- JSON: https://cobaltferntools.github.io/prediction-market-spreads/data.json
- CSV: https://cobaltferntools.github.io/prediction-market-spreads/data.csv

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

## Data sources

Only public, logged-out endpoints are used. No API keys, no accounts.

| Venue | Endpoint | Notes |
|---|---|---|
| Polymarket | \`https://gamma-api.polymarket.com/events/keyset\` | Active events, ordered by 24h volume (top 1,200 events) |
| Kalshi | \`https://api.elections.kalshi.com/trade-api/v2/markets?limit=1000&status=open&mve_filter=exclude\` | Full open non-combo catalogue, sequential pages spaced 200 ms apart, plus one \`/series\` lookup for categories |

Volume units differ: Polymarket volume is in USD, Kalshi volume is in contracts, so volume rankings are computed within each venue.

## Files

\`\`\`
scripts/update_data.py          Python 3.8+ standard library only; writes docs/data.json, docs/data.csv, docs/meta.json, docs/history.json
docs/index.html                 Static single-page tracker (vanilla HTML/CSS/JS) that reads docs/data.json
docs/data.json, docs/data.csv   Latest snapshot (includes crossVenuePairs)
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
