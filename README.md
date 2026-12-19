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

## Data sources

Only public, logged-out endpoints are used. No API keys, no accounts.

| Venue | Endpoint | Notes |
|---|---|---|
| Polymarket | \`https://gamma-api.polymarket.com/events/keyset\` | Active events, ordered by 24h volume (top 1,200 events) |
| Kalshi | \`https://api.elections.kalshi.com/trade-api/v2/markets?limit=1000&status=open&mve_filter=exclude\` | Full open non-combo catalogue, sequential pages spaced 200 ms apart, plus one \`/series\` lookup for categories |

Volume units differ: Polymarket volume is in USD, Kalshi volume is in contracts, so volume rankings are computed within each venue.

## Files

\`\`\`
scripts/update_data.py          Python 3.8+ standard library only; writes docs/data.json, docs/data.csv, docs/meta.json
docs/index.html                 Static single-page tracker (vanilla HTML/CSS/JS) that reads docs/data.json
docs/data.json, docs/data.csv   Latest snapshot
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
