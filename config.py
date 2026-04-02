"""
Configuration module for Polymarket Sports/Esports Bot.
Loads all settings from environment variables with sensible defaults.
"""

import os
from dotenv import load_dotenv

load_dotenv()

# ── CLOB Authentication ──────────────────────────────────────────────────────
PRIVATE_KEY = os.environ.get("POLYMARKET_PRIVATE_KEY", "")
API_KEY = os.environ.get("POLYMARKET_API_KEY", "")
API_SECRET = os.environ.get("POLYMARKET_API_SECRET", "")
API_PASSPHRASE = os.environ.get("POLYMARKET_API_PASSPHRASE", "")
SIGNATURE_TYPE = int(os.environ.get("POLYMARKET_SIGNATURE_TYPE", "2"))  # 0=EOA, 1=poly_gnosis_safe, 2=poly_proxy

# ── Proxy Wallet (required for position tracking + signature type 2) ─────────
# This is your Polymarket proxy wallet (Gnosis Safe), NOT your MetaMask/EOA.
# Find it in your Polymarket profile URL or Settings → Wallet.
PROXY_WALLET = os.environ.get("POLYMARKET_PROXY_WALLET", "")

# ── Endpoints ─────────────────────────────────────────────────────────────────
CLOB_ENDPOINT = "https://clob.polymarket.com"
GAMMA_ENDPOINT = "https://gamma-api.polymarket.com"
CHAIN_ID = 137  # Polygon

# ── Polling ───────────────────────────────────────────────────────────────────
POLL_INTERVAL_SECONDS = int(os.environ.get("POLL_INTERVAL", "30"))

# ── Order Parameters ──────────────────────────────────────────────────────────
ORDER_SIZE = float(os.environ.get("ORDER_SIZE", "10"))        # USDC per order
MIN_BID_PRICE = 0.94                                           # 97-cent threshold
MAX_BID_PRICE = 0.99                                           # never bid above 99c
TICK_SIZE = 0.01                                                # one tick improvement

# ── Time Filter ───────────────────────────────────────────────────────────────
MAX_HOURS_TO_END = float(os.environ.get("MAX_HOURS_TO_END", "24"))  # only bet on events ending within this window

# ── Volume Filter ─────────────────────────────────────────────────────────────
MIN_VOLUME = float(os.environ.get("MIN_VOLUME", "5000"))  # minimum market volume in USD

# ── Safety Limits ─────────────────────────────────────────────────────────────
DRY_RUN = os.environ.get("DRY_RUN", "true").lower() in ("true", "1", "yes")
MAX_OPEN_ORDERS = int(os.environ.get("MAX_OPEN_ORDERS", "20"))
MAX_EXPOSURE = float(os.environ.get("MAX_EXPOSURE", "200"))    # total USDC deployed

# ── Orderbook Depth ───────────────────────────────────────────────────────────
MIN_BID_DEPTH = 3  # require at least 3 bid levels for liquidity check

# ── Retry / Back-off ─────────────────────────────────────────────────────────
MAX_RETRIES = 5
RETRY_BASE_DELAY = 1.0   # seconds — exponential: delay * 2^attempt

# ── Sports / Esports Tags & Slugs ────────────────────────────────────────────
SPORTS_TAGS = {
    # Traditional sports
    "sports", "nba", "nfl", "mlb", "nhl", "mls", "epl", "premier-league",
    "champions-league", "uefa", "fifa", "tennis", "mma", "ufc", "boxing",
    "f1", "formula-1", "formula-one", "cricket", "golf", "rugby",
    "baseball", "basketball", "football", "soccer", "hockey", "motorsport",
    "afl", "nrl", "la-liga", "serie-a", "bundesliga", "ligue-1",
    "world-cup", "olympics", "grand-slam", "atp", "wta",
    # Esports
    "esports", "e-sports", "csgo", "counter-strike", "cs2",
    "dota", "dota-2", "dota2",
    "league-of-legends", "lol",
    "valorant", "overwatch", "overwatch-2",
    "call-of-duty", "cod", "fortnite", "apex-legends",
    "starcraft", "rocket-league", "pubg",
}

# Slug substrings that identify sports/esports markets even without tags
SPORTS_SLUG_PATTERNS = [
    "nba", "nfl", "mlb", "nhl", "mls", "epl", "premier-league",
    "champions-league", "uefa", "fifa", "ufc", "mma", "boxing",
    "tennis", "f1", "formula", "cricket", "golf", "rugby",
    "esports", "csgo", "counter-strike", "dota", "league-of-legends",
    "valorant", "overwatch", "world-cup", "olympics",
    "super-bowl", "march-madness", "world-series", "stanley-cup",
    "grand-prix", "wimbledon", "us-open", "french-open",
    "australian-open", "masters", "pga",
]

# ── Logging ───────────────────────────────────────────────────────────────────
LOG_FILE = os.environ.get("LOG_FILE", "bot.log")
