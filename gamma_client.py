"""
Gamma API client — fetches active Polymarket markets and filters for
sports / esports categories using tags, slugs, and question heuristics.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

import requests

from config import (
    GAMMA_ENDPOINT,
    MAX_HOURS_TO_END,
    MAX_RETRIES,
    MIN_VOLUME,
    RETRY_BASE_DELAY,
    SPORTS_SLUG_PATTERNS,
    SPORTS_TAGS,
)
from logger import log


# ── Helpers ────────────────────────────────────────────────────────────────────

def _parse_bool(value) -> bool:
    """Parse a boolean that may come as bool, str, int, or None."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in ("true", "1", "yes")
    return bool(value)


# ── Retry wrapper ─────────────────────────────────────────────────────────────

def _request_with_retry(url: str, params: dict | None = None) -> dict | list | None:
    """GET with exponential back-off.  Returns parsed JSON or None."""
    for attempt in range(MAX_RETRIES):
        try:
            resp = requests.get(url, params=params, timeout=15)
            resp.raise_for_status()
            return resp.json()
        except requests.exceptions.RequestException as exc:
            delay = RETRY_BASE_DELAY * (2 ** attempt)
            log.warning(
                "Gamma request failed (attempt %d/%d): %s — retrying in %.1fs",
                attempt + 1, MAX_RETRIES, exc, delay,
            )
            time.sleep(delay)
    log.error("Gamma request exhausted retries for %s", url)
    return None


# ── Market classification ────────────────────────────────────────────────────

def _is_sports_or_esports(market: dict) -> bool:
    """Return True if a market belongs to a sports or esports category."""
    question = (market.get("question") or "").lower()
    slug = (market.get("slug") or "").lower()

    # ── Exclusion filter: reject known false positives ────────────────────
    # These contain sport league names (MLB, NCAA, etc.) but are NOT sports markets
    false_positive_patterns = [
        "app store", "free app", "top app", "#1 app", "#2 app", "#3 app",
        "download", "app ranking", "apple app", "google play",
        "trending", "most downloaded", "app chart",
        "stock price", "market cap", "share price", "ipo",
        "box office", "movie", "film", "tv show", "streaming",
        "emmy", "grammy", "oscar", "academy award",
        "tweet", "follower", "subscriber", "youtube",
    ]
    combined = question + " " + slug
    if any(fp in combined for fp in false_positive_patterns):
        return False

    # 1. Check tags (list of strings or comma-separated)
    tags_raw = market.get("tags") or []
    if isinstance(tags_raw, str):
        tags_raw = [t.strip() for t in tags_raw.split(",")]
    tags_lower = {t.lower().strip() for t in tags_raw}
    if tags_lower & SPORTS_TAGS:
        return True

    # 2. Check category field (some Gamma responses include it)
    category = (market.get("category") or "").lower()
    if category in SPORTS_TAGS:
        return True

    # 3. Check slug substrings
    for pattern in SPORTS_SLUG_PATTERNS:
        if pattern in slug:
            return True

    # 4. Check the question text for common sport keywords
    sport_keywords = [
        "win the", "defeat", "beat", "championship", "playoff", "finals",
        "mvp", "score", "match", "tournament", "league", "cup",
        "grand prix", "grand slam", "world series", "super bowl",
    ]
    # Only match if combined with a known sport/team-related word
    sport_entities = [
        "nba", "nfl", "mlb", "nhl", "mls", "epl", "ufc", "mma",
        "tennis", "cricket", "golf", "f1", "boxing", "csgo", "dota",
        "valorant", "overwatch", "league of legends", "premier league",
        "champions league", "world cup", "la liga", "serie a",
        "bundesliga", "ligue 1", "wimbledon",
    ]
    has_keyword = any(kw in question for kw in sport_keywords)
    has_entity = any(ent in question for ent in sport_entities)
    if has_keyword and has_entity:
        return True

    return False


def _is_active_and_future(market: dict) -> bool:
    """Market must be active/open and end within the MAX_HOURS_TO_END window."""
    # Check active flag
    active = market.get("active")
    if active is False:
        return False

    closed = market.get("closed")
    if closed is True:
        return False

    resolved = market.get("resolved")
    if resolved is True:
        return False

    # Check end date: must be in the future AND within the time window
    end_date_str = market.get("endDate") or market.get("end_date_iso")
    if end_date_str:
        try:
            end_dt = datetime.fromisoformat(end_date_str.replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)

            # Must not have already ended
            if end_dt <= now:
                return False

            # Must end within MAX_HOURS_TO_END from now
            from datetime import timedelta
            hours_remaining = (end_dt - now).total_seconds() / 3600
            if hours_remaining > MAX_HOURS_TO_END:
                log.debug(
                    "Skipping market (ends in %.1fh, limit %.1fh): %s",
                    hours_remaining, MAX_HOURS_TO_END,
                    market.get("question", "")[:60],
                )
                return False
        except (ValueError, TypeError):
            # If end date is unparseable, skip the market (safer than including)
            return False
    else:
        # No end date at all — skip (can't verify it ends within window)
        return False

    return True


# ── Public API ────────────────────────────────────────────────────────────────

def fetch_sports_esports_markets() -> list[dict[str, Any]]:
    """
    Fetch all active sports/esports markets from the Gamma API.

    Returns a list of market dicts, each containing at minimum:
        - condition_id (str)
        - question (str)
        - tokens (list of {token_id, outcome})
        - slug (str)
    """
    all_markets: list[dict] = []
    offset = 0
    limit = 100  # Gamma's max page size

    while True:
        params = {
            "limit": limit,
            "offset": offset,
            "active": "true",
            "closed": "false",
        }
        data = _request_with_retry(f"{GAMMA_ENDPOINT}/markets", params=params)

        if not data or not isinstance(data, list):
            break

        all_markets.extend(data)

        if len(data) < limit:
            break  # last page
        offset += limit

    log.info("Fetched %d total active markets from Gamma", len(all_markets))

    # Filter for sports/esports and still-active
    qualifying = []
    skipped_volume = 0
    for mkt in all_markets:
        if not _is_active_and_future(mkt):
            continue
        if not _is_sports_or_esports(mkt):
            continue

        # Volume filter — skip low-volume markets
        volume = float(mkt.get("volume") or mkt.get("volume24hr") or mkt.get("volumeNum") or 0)
        if volume < MIN_VOLUME:
            skipped_volume += 1
            continue

        # Normalise tokens list
        tokens = _extract_tokens(mkt)
        if not tokens:
            continue

        qualifying.append({
            "condition_id": mkt.get("conditionId") or mkt.get("condition_id", ""),
            "question": mkt.get("question", ""),
            "slug": mkt.get("slug", ""),
            "tokens": tokens,
            "end_date": mkt.get("endDate") or mkt.get("end_date_iso", ""),
            "tags": mkt.get("tags", []),
            "neg_risk": _parse_bool(mkt.get("negRisk") or mkt.get("neg_risk")),
            "tick_size": str(
                mkt.get("minimumTickSize")
                or mkt.get("minimum_tick_size")
                or "0.01"
            ),
            "volume": volume,
        })

    log.info(
        "Filtered to %d sports/esports markets (skipped %d below $%.0f volume)",
        len(qualifying), skipped_volume, MIN_VOLUME,
    )
    return qualifying


def _extract_tokens(market: dict) -> list[dict]:
    """
    Pull token_id + outcome label from the market's CLOB token arrays.
    Gamma may expose these under 'clobTokenIds' or nested 'tokens'.
    """
    tokens = []

    # Gamma v2 format: clobTokenIds is a JSON-encoded list, outcomes is a list
    clob_ids_raw = market.get("clobTokenIds")
    outcomes_raw = market.get("outcomes")

    if clob_ids_raw and outcomes_raw:
        # Both may be JSON strings
        import json
        if isinstance(clob_ids_raw, str):
            try:
                clob_ids_raw = json.loads(clob_ids_raw)
            except json.JSONDecodeError:
                clob_ids_raw = []
        if isinstance(outcomes_raw, str):
            try:
                outcomes_raw = json.loads(outcomes_raw)
            except json.JSONDecodeError:
                outcomes_raw = []

        for tid, outcome in zip(clob_ids_raw, outcomes_raw):
            tokens.append({"token_id": str(tid), "outcome": str(outcome)})
        return tokens

    # Alternate nested format
    nested = market.get("tokens") or []
    for tok in nested:
        tid = tok.get("token_id") or tok.get("tokenId") or ""
        outcome = tok.get("outcome") or tok.get("name") or ""
        if tid:
            tokens.append({"token_id": str(tid), "outcome": str(outcome)})

    return tokens
