#!/usr/bin/env python3
"""
Polymarket Sports / Esports 97-cent Bot
========================================
Continuously scans active sports & esports prediction markets on Polymarket.
When an outcome's best bid >= $0.97, places a GTC limit buy one tick above
the current best bid to sit at top of book.

Usage:
    python bot.py

Environment variables — see config.py for the full list.
"""

from __future__ import annotations

import signal
import sys
import time
from datetime import datetime, timezone

from config import (
    DRY_RUN,
    MAX_BID_PRICE,
    MAX_HOURS_TO_END,
    MIN_BID_PRICE,
    MIN_VOLUME,
    ORDER_SIZE,
    POLL_INTERVAL_SECONDS,
    TICK_SIZE,
)
from gamma_client import fetch_sports_esports_markets
from logger import log
from order_manager import OrderManager
from orderbook import fetch_best_bid
from positions import PositionTracker


# ── Graceful shutdown ─────────────────────────────────────────────────────────

_shutdown_requested = False


def _signal_handler(sig, frame):
    global _shutdown_requested
    log.info("Shutdown signal received (%s) — finishing current loop …", sig)
    _shutdown_requested = True


signal.signal(signal.SIGINT, _signal_handler)
signal.signal(signal.SIGTERM, _signal_handler)


# ── Summary table ─────────────────────────────────────────────────────────────

def _print_scan_summary(rows: list[dict]) -> None:
    """Print a formatted table of the current scan results."""
    if not rows:
        return

    # Dynamic column widths based on actual data
    mkt_w = min(max(len(r["market"]) for r in rows), 60)
    out_w = max(max(len(r["outcome"]) for r in rows), 7)  # min 7 for "Outcome"

    header = (
        f"  {'Market':<{mkt_w}s} | {'Outcome':<{out_w}s} | "
        f"{'Best Bid':>8s} | {'Our Bid':>7s} | Status"
    )
    sep = "  " + "-" * (len(header) - 2)
    log.info(sep)
    log.info(header)
    log.info(sep)
    for r in rows:
        log.info(
            "  %-*s | %-*s | %8.2f | %7.2f | %s",
            mkt_w, r["market"][:mkt_w],
            out_w, r["outcome"][:out_w],
            r["best_bid"],
            r["our_bid"],
            r["status"],
        )
    log.info(sep)


# ── Main loop ─────────────────────────────────────────────────────────────────

def run_bot() -> None:
    """Entry point — initialise client then run the polling loop."""
    mode = "DRY RUN" if DRY_RUN else "LIVE"
    log.info("=" * 72)
    log.info("  Polymarket Sports/Esports 97-cent Bot starting [%s]", mode)
    log.info("  Poll interval: %ds | Order size: %.1f USDC | Threshold: %.2f",
             POLL_INTERVAL_SECONDS, ORDER_SIZE, MIN_BID_PRICE)
    log.info("  Time window: only events ending within %.0fh", MAX_HOURS_TO_END)
    log.info("  Min volume: $%.0f | Bid range: %.0fc–%.0fc", MIN_VOLUME, MIN_BID_PRICE * 100, MAX_BID_PRICE * 100)
    if DRY_RUN:
        log.info("  ⚠  DRY RUN — no real orders will be placed")
    log.info("=" * 72)

    # ── Initialise position tracker ───────────────────────────────────────
    pos_tracker = PositionTracker()
    try:
        pos_tracker.init()
    except Exception as exc:
        log.warning("Position tracker init failed: %s — continuing without it", exc)

    # ── Initialise order manager (with position tracker) ──────────────────
    mgr = OrderManager(position_tracker=pos_tracker)

    try:
        mgr.init_client()
    except Exception as exc:
        log.critical("Failed to initialise CLOB client: %s", exc)
        sys.exit(1)

    iteration = 0

    while not _shutdown_requested:
        iteration += 1
        loop_start = time.monotonic()
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        log.info("─── Iteration %d @ %s ───", iteration, now_str)

        # ── Step 1: Fetch current positions & show dashboard ──────────────
        try:
            pos_tracker.fetch_positions()
        except Exception as exc:
            log.warning("Position fetch failed: %s", exc)

        pos_tracker.print_dashboard()

        # ── Step 2: Fetch USDC balance ────────────────────────────────────
        balance = mgr.fetch_balance()
        if not DRY_RUN:
            if mgr.balance_known:
                log.info("USDC balance: $%.2f", balance)
            else:
                log.info("USDC balance: unknown (fetch failed — orders will be attempted)")

        # ── Step 3: Sync open orders (prune filled / cancelled) ───────────
        try:
            mgr.sync_open_orders()
        except Exception as exc:
            log.warning("Order sync failed: %s", exc)

        log.info(
            "Open orders: %d | Order exposure: $%.2f",
            mgr.open_order_count,
            mgr.total_exposure,
        )

        # ── Guard: only skip if we CONFIRMED balance is zero ──────────────
        if not DRY_RUN and mgr.balance_known and balance == 0:
            log.warning("Confirmed zero USDC balance — skipping market scan this iteration")
            _interruptible_sleep(POLL_INTERVAL_SECONDS)
            continue

        # ── Step 4: Fetch qualifying markets ──────────────────────────────
        try:
            markets = fetch_sports_esports_markets()
        except Exception as exc:
            log.error("Market fetch failed: %s — sleeping and retrying", exc)
            _interruptible_sleep(POLL_INTERVAL_SECONDS)
            continue

        if not markets:
            log.info("No qualifying sports/esports markets found this iteration")
            _interruptible_sleep(POLL_INTERVAL_SECONDS)
            continue

        # ── Step 5: Scan orderbooks and place orders ──────────────────────
        scan_rows: list[dict] = []

        for market in markets:
            if _shutdown_requested:
                break

            question = market["question"]

            for token in market["tokens"]:
                if _shutdown_requested:
                    break

                token_id = token["token_id"]
                outcome = token["outcome"]

                # Check for duplicates (open orders + existing positions)
                is_dup, dup_reason = mgr.is_duplicate(token_id)
                if is_dup:
                    scan_rows.append({
                        "market": question,
                        "outcome": outcome,
                        "best_bid": 0.0,
                        "our_bid": 0.0,
                        "status": f"SKIP: {dup_reason}",
                    })
                    continue

                # Fetch orderbook
                bid_info = fetch_best_bid(token_id)
                if bid_info is None:
                    continue  # insufficient depth or API failure

                best = bid_info.best_bid_price

                # Check threshold
                if best < MIN_BID_PRICE:
                    continue  # below 97c — not interesting
                if best > MAX_BID_PRICE:
                    continue  # above 99c — no room to bid

                our_price = min(round(best + TICK_SIZE, 2), MAX_BID_PRICE)

                # Attempt placement
                result = mgr.place_limit_buy(
                    token_id=token_id,
                    best_bid=best,
                    market_question=question,
                    outcome=outcome,
                    neg_risk=market.get("neg_risk", False),
                    tick_size=market.get("tick_size", "0.01"),
                )

                if result.success:
                    status = "DRY_RUN" if DRY_RUN else "PLACED"
                else:
                    status = f"SKIP: {result.reason}"

                scan_rows.append({
                    "market": question,
                    "outcome": outcome,
                    "best_bid": best,
                    "our_bid": our_price,
                    "status": status,
                })

        # ── Step 6: Print scan summary ────────────────────────────────────
        if scan_rows:
            _print_scan_summary(scan_rows)
        else:
            log.info("No orderbooks met the 97-cent threshold this iteration")

        # ── Step 7: Show tracked-order summary ────────────────────────────
        active = mgr.get_active_orders()
        if active:
            log.info("── Tracked open orders (%d) ──", len(active))
            for line in mgr.summary_lines():
                log.info(line)

        elapsed = time.monotonic() - loop_start
        log.info("Loop completed in %.1fs — sleeping %ds", elapsed, POLL_INTERVAL_SECONDS)
        _interruptible_sleep(POLL_INTERVAL_SECONDS)

    log.info("Bot shut down gracefully after %d iterations", iteration)


def _interruptible_sleep(seconds: float) -> None:
    """Sleep that respects the shutdown flag, checking every 0.5s."""
    end = time.monotonic() + seconds
    while time.monotonic() < end and not _shutdown_requested:
        time.sleep(min(0.5, end - time.monotonic()))


# ── Entrypoint ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    run_bot()
