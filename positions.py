"""
Position tracker — fetches the wallet's current open positions from
Polymarket's Data API (https://data-api.polymarket.com/positions).

IMPORTANT: This endpoint requires the PROXY WALLET address (Gnosis Safe),
NOT the EOA/MetaMask address.  The proxy wallet can be found in your
Polymarket profile URL or under Settings → Wallet.
Set it via: POLYMARKET_PROXY_WALLET=0x... in your .env file.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

import requests

from config import (
    MAX_RETRIES,
    PROXY_WALLET,
    RETRY_BASE_DELAY,
)
from logger import log


# ── Data API base URL ─────────────────────────────────────────────────────────
DATA_API_URL = "https://data-api.polymarket.com"


# ── Data structures ───────────────────────────────────────────────────────────

@dataclass
class Position:
    """A single position on an outcome token."""
    token_id: str           # the CTF asset ID (large integer string)
    size: float             # number of shares held
    avg_price: float        # average entry price per share
    cur_price: float        # current market price
    initial_value: float    # cost basis (size × avg_price at entry)
    current_value: float    # current value (size × cur_price)
    cash_pnl: float         # unrealised P&L in USD
    percent_pnl: float      # unrealised P&L as percentage
    realized_pnl: float     # realised P&L from partial closes
    title: str              # market question / title
    outcome: str            # outcome label (Yes / No / team name)
    condition_id: str       # parent market condition ID
    slug: str               # market slug
    end_date: str           # market end date


# ── REST helper ───────────────────────────────────────────────────────────────

def _get_with_retry(url: str, params: dict | None = None) -> list | dict | None:
    """GET with exponential back-off."""
    for attempt in range(MAX_RETRIES):
        try:
            resp = requests.get(url, params=params, timeout=15)
            resp.raise_for_status()
            return resp.json()
        except requests.exceptions.RequestException as exc:
            delay = RETRY_BASE_DELAY * (2 ** attempt)
            log.warning(
                "Data API request failed (attempt %d/%d): %s — retrying in %.1fs",
                attempt + 1, MAX_RETRIES, exc, delay,
            )
            time.sleep(delay)
    log.error("Data API request exhausted retries for %s", url)
    return None


# ── Public API ────────────────────────────────────────────────────────────────

class PositionTracker:
    """
    Fetches and caches the wallet's current Polymarket positions.

    Uses the public (no auth) Data API:
        GET https://data-api.polymarket.com/positions?user={proxy_wallet}

    The proxy wallet address is set via POLYMARKET_PROXY_WALLET env var.
    This is NOT the EOA — it's the Gnosis Safe proxy that Polymarket
    creates for each user.
    """

    def __init__(self) -> None:
        self._positions: dict[str, Position] = {}   # token_id → Position
        self._wallet: str = ""
        self._last_fetch_time: Optional[str] = None

    def init(self) -> None:
        """Validate proxy wallet address.  Call once at startup."""
        wallet = (PROXY_WALLET or "").strip()

        if not wallet:
            log.warning(
                "POLYMARKET_PROXY_WALLET is not set — position tracking disabled. "
                "Set it to your Polymarket proxy wallet address (find it in your "
                "Polymarket profile URL or Settings → Wallet)."
            )
            return

        if not wallet.startswith("0x") or len(wallet) != 42:
            log.warning(
                "POLYMARKET_PROXY_WALLET looks invalid (expected 0x + 40 hex chars, "
                "got '%s') — position tracking may fail", wallet[:10]
            )

        self._wallet = wallet
        log.info("Position tracker initialised for proxy wallet %s", self._wallet)

    # ── Fetch ─────────────────────────────────────────────────────────────

    def fetch_positions(self) -> dict[str, Position]:
        """
        Fetch all open positions from the Data API and update internal cache.
        Returns the full position dict (token_id → Position).
        """
        if not self._wallet:
            self._positions = {}
            return self._positions

        all_items: list[dict] = []
        offset = 0
        limit = 500  # Data API max

        while True:
            data = _get_with_retry(
                f"{DATA_API_URL}/positions",
                params={
                    "user": self._wallet,
                    "sizeThreshold": 0.5,   # include all positions (default=1 hides small ones)
                    "limit": limit,
                    "offset": offset,
                    "sortBy": "TOKENS",
                    "sortDirection": "DESC",
                },
            )

            if data is None:
                log.warning("Position fetch failed — keeping %d cached positions",
                            len(self._positions))
                return self._positions

            if not isinstance(data, list):
                log.warning("Unexpected positions response type: %s", type(data))
                break

            all_items.extend(data)

            if len(data) < limit:
                break  # last page
            offset += limit

            if offset > 10000:
                log.warning("Position pagination limit reached (10000)")
                break

        # Parse into Position objects
        self._positions = self._parse_positions(all_items)
        self._last_fetch_time = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
        log.info("Fetched %d open positions from Data API", len(self._positions))
        return self._positions

    # ── Queries ───────────────────────────────────────────────────────────

    def has_position(self, token_id: str) -> bool:
        """True if we already hold shares on this token."""
        pos = self._positions.get(token_id)
        return pos is not None and pos.size > 0

    def get_position(self, token_id: str) -> Optional[Position]:
        """Return the Position for a token, or None."""
        return self._positions.get(token_id)

    def get_all_positions(self) -> list[Position]:
        """Return all positions with size > 0."""
        return [p for p in self._positions.values() if p.size > 0]

    @property
    def total_position_value(self) -> float:
        """Sum of current value across all positions."""
        return sum(p.current_value for p in self._positions.values() if p.size > 0)

    @property
    def total_cost(self) -> float:
        """Sum of initial value (cost basis) across all positions."""
        return sum(p.initial_value for p in self._positions.values() if p.size > 0)

    @property
    def total_unrealised_pnl(self) -> float:
        """Sum of unrealised P&L across all positions."""
        return sum(p.cash_pnl for p in self._positions.values() if p.size > 0)

    @property
    def last_fetch_time(self) -> Optional[str]:
        return self._last_fetch_time

    @property
    def wallet_configured(self) -> bool:
        return bool(self._wallet)

    # ── Response parsing ──────────────────────────────────────────────────

    @staticmethod
    def _parse_positions(items: list[dict]) -> dict[str, Position]:
        """Parse Data API response items into Position dataclasses."""
        positions: dict[str, Position] = {}

        for item in items:
            try:
                # 'asset' is the CTF token ID (large integer as string)
                token_id = str(item.get("asset") or "")
                if not token_id:
                    continue

                size = float(item.get("size") or 0)
                if size <= 0:
                    continue

                positions[token_id] = Position(
                    token_id=token_id,
                    size=size,
                    avg_price=float(item.get("avgPrice") or 0),
                    cur_price=float(item.get("curPrice") or 0),
                    initial_value=float(item.get("initialValue") or 0),
                    current_value=float(item.get("currentValue") or 0),
                    cash_pnl=float(item.get("cashPnl") or 0),
                    percent_pnl=float(item.get("percentPnl") or 0),
                    realized_pnl=float(item.get("realizedPnl") or 0),
                    title=str(item.get("title") or ""),
                    outcome=str(item.get("outcome") or ""),
                    condition_id=str(item.get("conditionId") or ""),
                    slug=str(item.get("slug") or ""),
                    end_date=str(item.get("endDate") or ""),
                )
            except (ValueError, TypeError) as exc:
                log.debug("Skipping unparseable position entry: %s", exc)
                continue

        return positions

    # ── Dashboard rendering ───────────────────────────────────────────────

    def print_dashboard(self) -> None:
        """Print a formatted position dashboard to the log."""
        positions = self.get_all_positions()

        log.info("╔══════════════════════════════════════════════════════════════════════════════╗")
        log.info("║                            POSITION DASHBOARD                               ║")
        log.info("╠══════════════════════════════════════════════════════════════════════════════╣")

        if not self._wallet:
            log.info("║  Position tracking disabled — set POLYMARKET_PROXY_WALLET in .env            ║")
            log.info("╚══════════════════════════════════════════════════════════════════════════════╝")
            return

        if not positions:
            log.info("║  No open positions found for wallet %s  ║", self._wallet[:20])
            log.info("╚══════════════════════════════════════════════════════════════════════════════╝")
            return

        # Dynamic column widths
        mkt_w = min(max((len(p.title) for p in positions), default=30), 38)
        out_w = max((len(p.outcome) for p in positions), default=7)
        out_w = max(out_w, 7)

        header = (
            f"  {'Market':<{mkt_w}s} | {'Outcome':<{out_w}s} | "
            f"{'Shares':>8s} | {'Entry':>7s} | {'Current':>7s} | "
            f"{'Cost':>8s} | {'Value':>8s} | {'P&L':>9s}"
        )
        sep = "  " + "-" * (len(header) - 2)

        log.info(sep)
        log.info(header)
        log.info(sep)

        for p in positions:
            pnl_str = f"{'+'if p.cash_pnl >= 0 else ''}{p.cash_pnl:.2f}"

            log.info(
                "  %-*s | %-*s | %8.1f | %7.4f | %7.4f | %8.2f | %8.2f | %9s",
                mkt_w, p.title[:mkt_w],
                out_w, p.outcome[:out_w],
                p.size,
                p.avg_price,
                p.cur_price,
                p.initial_value,
                p.current_value,
                pnl_str,
            )

        log.info(sep)

        total_cost = self.total_cost
        total_value = self.total_position_value
        total_pnl = self.total_unrealised_pnl
        pnl_sign = "+" if total_pnl >= 0 else ""

        log.info(
            "  TOTALS: %d positions | Cost: $%.2f | Value: $%.2f | P&L: %s$%.2f",
            len(positions), total_cost, total_value, pnl_sign, abs(total_pnl),
        )
        log.info("  Wallet: %s | Last fetched: %s",
                 self._wallet, self._last_fetch_time or "never")
        log.info("╚══════════════════════════════════════════════════════════════════════════════╝")
