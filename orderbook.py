"""
Orderbook utilities — fetch the CLOB order book for a given token,
extract the best bid, and verify depth.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

import requests

from config import (
    CLOB_ENDPOINT,
    MAX_RETRIES,
    MIN_BID_DEPTH,
    RETRY_BASE_DELAY,
)
from logger import log


@dataclass
class BidInfo:
    """Summary of the best bid side of an orderbook."""
    best_bid_price: float
    best_bid_size: float
    bid_levels: int          # total number of bid price levels
    total_bid_depth: float   # aggregate size across all bid levels


def _request_with_retry(url: str, params: dict | None = None) -> dict | None:
    """GET request to CLOB API with exponential back-off. Skips retry on 404."""
    for attempt in range(MAX_RETRIES):
        try:
            resp = requests.get(url, params=params, timeout=15)
            resp.raise_for_status()
            return resp.json()
        except requests.exceptions.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                log.debug("Token not found on CLOB (404) — skipping")
                return None
            delay = RETRY_BASE_DELAY * (2 ** attempt)
            log.warning(
                "CLOB orderbook request failed (attempt %d/%d): %s — retrying in %.1fs",
                attempt + 1, MAX_RETRIES, exc, delay,
            )
            time.sleep(delay)
        except requests.exceptions.RequestException as exc:
            delay = RETRY_BASE_DELAY * (2 ** attempt)
            log.warning(
                "CLOB orderbook request failed (attempt %d/%d): %s — retrying in %.1fs",
                attempt + 1, MAX_RETRIES, exc, delay,
            )
            time.sleep(delay)
    log.error("CLOB orderbook request exhausted retries for %s", url)
    return None


def fetch_best_bid(token_id: str) -> Optional[BidInfo]:
    """
    Fetch the orderbook for *token_id* and return a BidInfo if the book
    has sufficient depth.  Returns None on error or insufficient liquidity.
    """
    data = _request_with_retry(
        f"{CLOB_ENDPOINT}/book",
        params={"token_id": token_id},
    )

    if not data:
        return None

    bids: list[dict] = data.get("bids") or []

    if len(bids) < MIN_BID_DEPTH:
        log.debug(
            "Token %s has only %d bid levels (need %d) — skipping",
            token_id[:12], len(bids), MIN_BID_DEPTH,
        )
        return None

    # Bids are expected as [{"price": "0.97", "size": "150"}, ...]
    # Sort descending by price to find best bid
    try:
        parsed = [
            (float(b["price"]), float(b["size"]))
            for b in bids
            if "price" in b and "size" in b
        ]
    except (ValueError, KeyError) as exc:
        log.warning("Failed to parse bid levels for token %s: %s", token_id[:12], exc)
        return None

    if not parsed:
        return None

    parsed.sort(key=lambda x: x[0], reverse=True)

    best_price, best_size = parsed[0]
    total_depth = sum(s for _, s in parsed)

    return BidInfo(
        best_bid_price=best_price,
        best_bid_size=best_size,
        bid_levels=len(parsed),
        total_bid_depth=total_depth,
    )
