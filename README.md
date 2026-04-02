<p align="center">
  <h1 align="center">PolySports</h1>
  <p align="center">
    Automated 97-cent sniper bot for sports & esports prediction markets on Polymarket
  </p>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.10+-blue.svg" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/chain-Polygon_(137)-purple.svg" alt="Polygon">
  <img src="https://img.shields.io/badge/license-MIT-green.svg" alt="License">
</p>

---

## What it does

PolySports continuously scans Polymarket's sports and esports prediction markets for near-certain outcomes. When an outcome's best bid reaches **97¢–99¢**, the bot places a GTC limit buy one tick above the current best bid to sit at top of book — capturing the final 1–3¢ of upside as the event approaches resolution.

```
┌─────────────────────────────────────────────────────────────────────┐
│  Scan 600+ sports/esports markets on Polymarket                     │
│  ↓                                                                  │
│  Filter: active, ending <24h, volume >$5k, sports/esports only     │
│  ↓                                                                  │
│  Check orderbook: best bid between 97¢ and 99¢?                    │
│  ↓                                                                  │
│  Place GTC limit buy at (best_bid + 1¢), capped at 99¢             │
│  ↓                                                                  │
│  Track positions, sync fills, repeat every 60s                      │
└─────────────────────────────────────────────────────────────────────┘
```

## Features

- **Smart market discovery** — Three-layer sports/esports classifier (Gamma tags, slug patterns, question heuristics) with false-positive exclusion for app store rankings, stock prices, etc.
- **Position dashboard** — Real-time portfolio view with entry price, current price, P&L per position, and totals. Fetched from Polymarket's public Data API.
- **Duplicate prevention** — Checks both open orders AND existing positions before placing. Never doubles up on a market you already hold.
- **Signature type 2 support** — Full Poly Proxy wallet signing with auto-derived API credentials from the CLOB server.
- **neg_risk auto-detection** — Automatically retries with flipped `neg_risk` flag on signature failure, handles both binary and multi-outcome markets.
- **Safety guardrails** — Max bid cap (99¢), max open orders, max total exposure, USDC balance check, minimum volume filter, and orderbook depth gate.
- **Dry run mode** — Full pipeline execution without placing real orders. Enabled by default.
- **Graceful shutdown** — Ctrl-C finishes the current loop cleanly.
- **Structured logging** — Dual output to console + rotating log file with formatted scan tables and position dashboards.

## Quick Start

### 1. Clone

```bash
git clone https://github.com/yourname/polysports.git
cd polysports
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure

```bash
cp .env.example .env
```

Edit `.env` with your credentials:

```env
POLYMARKET_PRIVATE_KEY=0xYOUR_EOA_PRIVATE_KEY
POLYMARKET_PROXY_WALLET=0xYOUR_PROXY_WALLET_ADDRESS
```

> **Finding your proxy wallet:** Go to [polymarket.com](https://polymarket.com), click your profile icon → the address in the URL bar is your proxy wallet. Or check Settings → Wallet.

### 4. Test in dry run (default)

```bash
python bot.py
```

The bot will scan markets, fetch orderbooks, and log what it *would* do — without placing any orders.

### 5. Go live

```env
DRY_RUN=false
```

```bash
python bot.py
```

## Configuration

All settings are controlled via environment variables in `.env`:

### Required

| Variable | Description |
|---|---|
| `POLYMARKET_PRIVATE_KEY` | Your EOA private key (0x-prefixed). Signs orders on behalf of the proxy wallet. |
| `POLYMARKET_PROXY_WALLET` | Your Polymarket proxy wallet address (Gnosis Safe). Used as the order maker and for position tracking. |

### Authentication

| Variable | Default | Description |
|---|---|---|
| `POLYMARKET_SIGNATURE_TYPE` | `2` | Signing mode. `0`=EOA, `1`=Gnosis Safe, `2`=Poly Proxy (most users). |
| `POLYMARKET_API_KEY` | *(auto-derived)* | Explicit CLOB API key. Leave blank to auto-derive from private key. |
| `POLYMARKET_API_SECRET` | *(auto-derived)* | Explicit CLOB API secret. |
| `POLYMARKET_API_PASSPHRASE` | *(auto-derived)* | Explicit CLOB API passphrase. |

### Trading Parameters

| Variable | Default | Description |
|---|---|---|
| `DRY_RUN` | `true` | `true` = log only, no orders. `false` = live trading. |
| `ORDER_SIZE` | `10` | USDC per order. |
| `POLL_INTERVAL` | `60` | Seconds between scan loops. |

### Filters

| Variable | Default | Description |
|---|---|---|
| `MAX_HOURS_TO_END` | `24` | Only bet on markets ending within this window (hours). |
| `MIN_VOLUME` | `5000` | Minimum market volume in USD. Filters out illiquid markets. |

### Safety Limits

| Variable | Default | Description |
|---|---|---|
| `MAX_OPEN_ORDERS` | `20` | Hard cap on concurrent open orders. |
| `MAX_EXPOSURE` | `200` | Maximum total USDC deployed across all orders. |

## Architecture

```
bot.py                 Main polling loop, signal handling, summary output
├── config.py          All environment variables, constants, tag/slug lists
├── logger.py          Dual console + rotating file logger
├── gamma_client.py    Gamma API → fetch, classify & filter sports/esports markets
├── orderbook.py       CLOB API → fetch best bid, verify depth
├── order_manager.py   Order signing, placement, tracking, balance, safety limits
└── positions.py       Data API → fetch positions, render dashboard
```

### Data flow per iteration

```
1. Fetch positions      →  Data API /positions?user={proxy_wallet}
2. Render dashboard     →  Console + log file
3. Fetch USDC balance   →  CLOB client → REST fallback → Data API fallback
4. Sync open orders     →  CLOB client /orders
5. Fetch markets        →  Gamma API /markets (paginated, all active)
6. Filter markets       →  Sports/esports tag + slug + heuristic classifier
                           Active + ending <24h + volume >$5k
7. Scan orderbooks      →  CLOB /book per qualifying token
8. Place orders         →  Best bid 97¢–99¢ → limit buy at (bid + 1¢)
                           CreateOrderOptions(tick_size, neg_risk) with auto-retry
9. Print summary table  →  Market | Outcome | Best Bid | Our Bid | Status
```

### API Endpoints Used

| API | Base URL | Auth | Purpose |
|-----|----------|------|---------|
| **Gamma** | `gamma-api.polymarket.com` | None | Market discovery, metadata, tags |
| **CLOB** | `clob.polymarket.com` | L2 keys (auto-derived) | Orderbooks, order placement, balance |
| **Data** | `data-api.polymarket.com` | None | Positions, portfolio value |

## Market Detection

Markets are classified as sports/esports through three layers:

1. **Tags** — Matches against 60+ tags from the Gamma API (`sports`, `nba`, `ufc`, `csgo`, `dota`, etc.)
2. **Slug patterns** — Substring matching on market slugs (`premier-league`, `march-madness`, `valorant`, etc.)
3. **Question heuristics** — Keyword + entity co-occurrence in the question text ("win the" + "NBA", "defeat" + "UFC", etc.)

**False positive exclusion** — Markets containing "app store", "free app", "stock price", "box office", etc. are rejected before classification, preventing matches like "Will MLB be #1 Free App in the App Store" from slipping through.

## Safety Guardrails

| Guard | Behavior |
|---|---|
| **Dry run** | Enabled by default. Full pipeline runs, nothing submitted. |
| **Max bid price** | Never bids above 99¢. |
| **Bid range filter** | Only engages when best bid is between 97¢ and 99¢. |
| **Duplicate prevention** | Checks open orders AND existing positions per token. |
| **Open order cap** | Stops placing at `MAX_OPEN_ORDERS` (default 20). |
| **Exposure cap** | Stops placing when total (price × size) exceeds `MAX_EXPOSURE` (default $200). |
| **Balance check** | Fetches USDC balance with triple fallback. Won't place if confirmed zero. |
| **Volume filter** | Skips markets below `MIN_VOLUME` (default $5,000). |
| **Liquidity gate** | Requires ≥ 3 bid levels in the orderbook. |
| **Time window** | Only markets ending within `MAX_HOURS_TO_END` (default 24h). |
| **Order sync** | Prunes filled/cancelled orders each loop via CLOB API. |
| **Graceful shutdown** | Ctrl-C / SIGTERM finishes current loop before exiting. |
| **neg_risk retry** | Auto-retries with flipped `neg_risk` on invalid signature. |
| **404 skip** | Invalid CLOB tokens return immediately instead of retrying. |

## Sample Output

```
========================================================================
  Polymarket Sports/Esports 97-cent Bot starting [LIVE]
  Poll interval: 60s | Order size: 10.0 USDC | Threshold: 0.97
  Time window: only events ending within 24h
  Min volume: $5000 | Bid range: 97c–99c
========================================================================
─── Iteration 1 @ 2026-04-02 10:18:36 UTC ───

╔══════════════════════════════════════════════════════════════════════════════╗
║                            POSITION DASHBOARD                               ║
╠══════════════════════════════════════════════════════════════════════════════╣
  Market                                 | Outcome | Shares |  Entry | Current | Cost   | Value  | P&L
  Will Tô Lâm be the next President...  | Yes     |   13.9 | 0.9500 |  0.9450 | $13.19 | $13.12 | -$0.07
  Will Anže Logar be the next PM...      | No      |    5.1 | 0.9770 |  0.9580 |  $5.00 |  $4.90 | -$0.10
  TOTALS: 2 positions | Cost: $18.19 | Value: $18.02 | P&L: -$0.17
╚══════════════════════════════════════════════════════════════════════════════╝

USDC balance: $76.38
Filtered to 45 sports/esports markets (skipped 576 below $5000 volume)

  Market                                                | Outcome       | Best Bid | Our Bid | Status
  Dota 2: Team Nemesis vs PlayTime - Game 1 Winner      | Team Nemesis  |     0.98 |    0.99 | PLACED
  Game 1: Any Player Ultra Kill?                        | No            |     0.97 |    0.98 | PLACED
  Valorant: Dplus vs ONSIDE (BO3) - VCL Korea           | ONSIDE GAMING |     0.98 |    0.99 | PLACED

Loop completed in 45.2s — sleeping 60s
```

## Logging

All actions are logged to both `stdout` (INFO) and a rotating `bot.log` file (DEBUG, 5 MB × 3 backups):

```
2026-04-02 15:54:09 | INFO | ORDER PLACED | Dota 2: Team Nemesis vs PlayTime | Team Nemesis | best_bid=0.98 | our_bid=0.99 | size=10.00 | id=0x735c5d...
2026-04-02 15:54:10 | INFO | DRY RUN ORDER | Game 1: Ultra Kill? | No | best_bid=0.97 | our_bid=0.98 | size=10.00 | id=DRY-95255431...
```

## Requirements

- Python 3.10+
- [py-clob-client](https://github.com/Polymarket/py-clob-client) ≥ 0.14.0
- Polygon wallet with USDC balance
- Polymarket account with proxy wallet

## Disclaimer

This software is provided for educational and research purposes only. Trading on prediction markets carries financial risk. The authors are not responsible for any losses incurred through the use of this bot. Always test thoroughly in dry run mode before deploying with real funds. Do your own research and trade responsibly.

## License

MIT
