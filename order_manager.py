"""
Order manager — handles order placement, open-order tracking,
duplicate prevention, and safety limits (max orders / max exposure).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

from py_clob_client.client import ClobClient
from py_clob_client.clob_types import OrderArgs, OrderType

from config import (
    API_KEY,
    API_PASSPHRASE,
    API_SECRET,
    CHAIN_ID,
    CLOB_ENDPOINT,
    DRY_RUN,
    MAX_BID_PRICE,
    MAX_OPEN_ORDERS,
    MAX_EXPOSURE,
    ORDER_SIZE,
    PRIVATE_KEY,
    PROXY_WALLET,
    SIGNATURE_TYPE,
    TICK_SIZE,
)
from logger import log

if TYPE_CHECKING:
    from positions import PositionTracker


# ── Helpers ───────────────────────────────────────────────────────────────────

def _extract_error_reason(exc: Exception) -> str:
    """Pull a short, human-readable reason from a CLOB API exception."""
    msg = str(exc)

    # Try to extract the inner error message from PolyApiException
    # Format: PolyApiException[status_code=400, error_message={'error': 'actual message here'}]
    import re
    inner = re.search(r"'error':\s*'([^']+)'", msg)
    if inner:
        msg = inner.group(1)

    # Also try: error_message attribute on the exception object
    if not inner and hasattr(exc, "error_message"):
        err = getattr(exc, "error_message", None)
        if isinstance(err, dict):
            msg = err.get("error", str(err))
        elif err:
            msg = str(err)

    # Known error patterns → clean short messages
    msg_lower = msg.lower()
    if "not enough balance" in msg_lower or "balance is not enough" in msg_lower:
        return "Insufficient USDC balance"
    if "allowance" in msg_lower and "not enough" in msg_lower:
        return "Insufficient allowance"
    if "too many requests" in msg_lower or "429" in str(exc):
        return "Rate limited"
    if "minimum order" in msg_lower or "min order" in msg_lower:
        return "Below minimum order size"
    if "price" in msg_lower and "invalid" in msg_lower:
        return "Invalid price"
    if "token" in msg_lower and "not found" in msg_lower:
        return "Token not found"
    if "market" in msg_lower and ("closed" in msg_lower or "inactive" in msg_lower):
        return "Market closed/inactive"

    # Truncate if still long
    if len(msg) > 50:
        return msg[:47] + "..."
    return msg


# ── Data structures ───────────────────────────────────────────────────────────

@dataclass
class TrackedOrder:
    """Represents an order we placed and are tracking."""
    order_id: str
    token_id: str
    market_question: str
    outcome: str
    price: float
    size: float
    placed_at: str  # ISO-8601


@dataclass
class OrderPlacementResult:
    """Outcome of an order placement attempt."""
    success: bool
    order_id: Optional[str] = None
    reason: Optional[str] = None


class OrderManager:
    """
    Manages the lifecycle of limit buy orders on Polymarket's CLOB.

    Responsibilities:
    - Authenticate with the CLOB via py-clob-client
    - Place GTC limit buy orders
    - Track active orders in memory (token_id → TrackedOrder)
    - Sync with CLOB to prune filled / cancelled orders
    - Enforce MAX_OPEN_ORDERS and MAX_EXPOSURE safety limits
    """

    def __init__(self, position_tracker: Optional[PositionTracker] = None) -> None:
        self._active_orders: dict[str, TrackedOrder] = {}  # token_id → TrackedOrder
        self._client: Optional[ClobClient] = None
        self._position_tracker: Optional[PositionTracker] = position_tracker
        self._usdc_balance: float = -1.0  # -1 = unknown
        self._balance_known: bool = False

    # ── Initialisation ────────────────────────────────────────────────────

    def init_client(self) -> None:
        """Build and authenticate the ClobClient.  Call once at startup."""
        if DRY_RUN:
            log.info("DRY RUN mode — CLOB client initialisation skipped entirely")
            log.info("Orderbook reads will use direct REST calls (no auth needed)")
            return

        if not PRIVATE_KEY:
            raise RuntimeError("POLYMARKET_PRIVATE_KEY is not set")

        # Validate key format
        key = PRIVATE_KEY.strip()
        if not key.startswith("0x"):
            raise RuntimeError(
                "POLYMARKET_PRIVATE_KEY must start with '0x' — "
                "got '%s…'" % key[:6]
            )
        try:
            bytes.fromhex(key[2:])
        except ValueError:
            raise RuntimeError(
                "POLYMARKET_PRIVATE_KEY contains non-hex characters — "
                "check for typos, extra quotes, or spaces in your .env"
            )

        # For signature_type=2 (POLY_PROXY):
        #   key    = EOA private key (the signer)
        #   funder = PROXY WALLET address (the order maker / funds source)
        # The EOA signs on behalf of the proxy wallet.
        if SIGNATURE_TYPE == 2:
            if not PROXY_WALLET:
                raise RuntimeError(
                    "Signature type 2 requires POLYMARKET_PROXY_WALLET to be set. "
                    "This is your Polymarket proxy wallet (Gnosis Safe), "
                    "found in your Polymarket profile URL or Settings → Wallet."
                )

            try:
                from eth_account import Account
                eoa_address = Account.from_key(key).address
                log.info("EOA (signer) address: %s", eoa_address)
            except Exception:
                pass

            log.info("Proxy wallet (funder/maker): %s", PROXY_WALLET)

        # Build client with signature type
        log.info(
            "Initialising CLOB client on chain %d (signature_type=%d) …",
            CHAIN_ID, SIGNATURE_TYPE,
        )

        client_kwargs = {
            "host": CLOB_ENDPOINT,
            "key": key,
            "chain_id": CHAIN_ID,
            "signature_type": SIGNATURE_TYPE,
        }
        if SIGNATURE_TYPE == 2:
            client_kwargs["funder"] = PROXY_WALLET

        self._client = ClobClient(**client_kwargs)

        # Set API credentials — always derive from server first (most reliable),
        # fall back to explicit creds if derivation fails.
        creds = None

        # Attempt 1: create_or_derive from server (this worked in previous runs)
        log.info("Creating/deriving API creds on CLOB server …")
        try:
            creds = self._client.create_or_derive_api_creds()
            self._client.set_api_creds(creds)
            log.info("API creds derived successfully from server")
        except Exception as exc:
            log.warning("Server cred derivation failed: %s", exc)

        # Attempt 2: explicit creds from .env as fallback
        if creds is None and API_KEY and API_SECRET and API_PASSPHRASE:
            log.info("Falling back to explicit API credentials from .env …")
            try:
                from py_clob_client.clob_types import ApiCreds
                creds = ApiCreds(
                    api_key=API_KEY,
                    api_secret=API_SECRET,
                    api_passphrase=API_PASSPHRASE,
                )
            except ImportError:
                creds = type("ApiCreds", (), {
                    "api_key": API_KEY,
                    "api_secret": API_SECRET,
                    "api_passphrase": API_PASSPHRASE,
                })()
            self._client.set_api_creds(creds)

        # Attempt 3: derive_api_key as last resort
        if creds is None:
            log.info("Trying derive_api_key as last resort …")
            try:
                creds = self._client.derive_api_key()
                self._client.set_api_creds(creds)
            except Exception as exc:
                raise RuntimeError(
                    f"Could not establish API credentials by any method: {exc}. "
                    f"Check your POLYMARKET_PRIVATE_KEY is correct."
                )

        log.info("CLOB client authenticated successfully (sig_type=%d)", SIGNATURE_TYPE)

    # ── Balance ─────────────────────────────────────────────────────────

    @property
    def usdc_balance(self) -> float:
        return self._usdc_balance

    @property
    def balance_known(self) -> bool:
        """True if we've successfully fetched the balance at least once."""
        return self._balance_known

    def fetch_balance(self) -> float:
        """
        Fetch current USDC balance.  Tries multiple approaches:
        1. py-clob-client with proper BalanceAllowanceParams
        2. Direct REST call to CLOB /balance endpoint
        3. Data API portfolio value as last resort
        """
        if DRY_RUN:
            self._usdc_balance = float("inf")
            self._balance_known = True
            return self._usdc_balance

        # Attempt 1: py-clob-client with proper typed params
        if self._client is not None:
            try:
                from py_clob_client.clob_types import BalanceAllowanceParams, AssetType
                params = BalanceAllowanceParams(
                    asset_type=AssetType.COLLATERAL,
                )
                bal_resp = self._client.get_balance_allowance(params)
                if isinstance(bal_resp, dict):
                    raw = float(bal_resp.get("balance") or 0)
                else:
                    raw = float(bal_resp)
                # CLOB returns balance in micro-USDC (6 decimals)
                self._usdc_balance = raw / 1_000_000 if raw > 1_000_000 else raw
                self._balance_known = True
                log.debug("Balance via CLOB client: $%.2f", self._usdc_balance)
                return self._usdc_balance
            except ImportError:
                log.debug("BalanceAllowanceParams not available in this py-clob-client version")
            except Exception as exc:
                log.debug("CLOB client balance failed: %s", exc)

        # Attempt 2: Direct REST to CLOB balance endpoint
        if self._client is not None and PROXY_WALLET:
            try:
                import requests as _req
                headers = {}
                if hasattr(self._client, "creds") and self._client.creds:
                    headers = self._client.create_l2_headers()
                resp = _req.get(
                    f"{CLOB_ENDPOINT}/balance",
                    params={"address": PROXY_WALLET, "asset_type": "COLLATERAL"},
                    headers=headers,
                    timeout=10,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    raw = float(data) if not isinstance(data, dict) else float(data.get("balance") or 0)
                    self._usdc_balance = raw / 1_000_000 if raw > 1_000_000 else raw
                    self._balance_known = True
                    log.debug("Balance via CLOB REST: $%.2f", self._usdc_balance)
                    return self._usdc_balance
            except Exception as exc:
                log.debug("CLOB REST balance failed: %s", exc)

        # Attempt 3: Data API /value endpoint (public, no auth)
        if PROXY_WALLET:
            try:
                import requests as _req
                resp = _req.get(
                    "https://data-api.polymarket.com/value",
                    params={"user": PROXY_WALLET},
                    timeout=10,
                )
                resp.raise_for_status()
                data = resp.json()
                if isinstance(data, dict):
                    cash = float(data.get("cashBalance") or data.get("cash") or 0)
                    if cash > 0:
                        self._usdc_balance = cash
                        self._balance_known = True
                        log.debug("Balance via Data API: $%.2f", self._usdc_balance)
                        return self._usdc_balance
            except Exception as exc:
                log.debug("Data API balance failed: %s", exc)

        if not self._balance_known:
            log.warning("Could not determine USDC balance — orders will be attempted anyway")
            self._usdc_balance = -1.0  # unknown

        return self._usdc_balance

    # ── Neg-risk lookup ───────────────────────────────────────────────────

    _neg_risk_cache: dict = {}

    def _fetch_neg_risk(self, token_id: str) -> bool | None:
        """
        Query the CLOB API to determine if a token is neg_risk.
        Caches results to avoid repeated calls.  Returns None on failure.
        """
        if token_id in OrderManager._neg_risk_cache:
            return OrderManager._neg_risk_cache[token_id]

        try:
            import requests as _req
            resp = _req.get(
                f"{CLOB_ENDPOINT}/neg-risk",
                params={"token_id": token_id},
                timeout=5,
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, bool):
                    val = data
                elif isinstance(data, dict):
                    val = bool(data.get("neg_risk") or data.get("negRisk") or False)
                else:
                    val = bool(data)
                OrderManager._neg_risk_cache[token_id] = val
                log.debug("CLOB neg_risk for %s: %s", token_id[:12], val)
                return val
        except Exception:
            pass

        return None

    # ── Safety checks ─────────────────────────────────────────────────────

    @property
    def open_order_count(self) -> int:
        return len(self._active_orders)

    @property
    def total_exposure(self) -> float:
        """Total USDC locked in active orders (price × size)."""
        return sum(o.price * o.size for o in self._active_orders.values())

    def can_place_order(self, size: float, price: float) -> tuple[bool, str]:
        """Check whether a new order would violate safety limits."""
        # Only block if we CONFIRMED balance is zero (not if fetch failed)
        if self._balance_known and self._usdc_balance == 0 and not DRY_RUN:
            return False, "Zero USDC balance"
        order_cost = price * size
        if self._balance_known and self._usdc_balance > 0 and not DRY_RUN:
            if order_cost > self._usdc_balance:
                return False, f"Insufficient balance (need ${order_cost:.2f}, have ${self._usdc_balance:.2f})"
        if self.open_order_count >= MAX_OPEN_ORDERS:
            return False, f"MAX_OPEN_ORDERS reached ({MAX_OPEN_ORDERS})"
        if self.total_exposure + order_cost > MAX_EXPOSURE:
            return False, (
                f"MAX_EXPOSURE exceeded "
                f"(${self.total_exposure:.2f} + ${order_cost:.2f} > ${MAX_EXPOSURE})"
            )
        return True, ""

    def has_order_for_token(self, token_id: str) -> bool:
        """True if we already have an active order on this token."""
        return token_id in self._active_orders

    def has_position_for_token(self, token_id: str) -> bool:
        """True if we already hold shares on this token."""
        if self._position_tracker is None:
            return False
        return self._position_tracker.has_position(token_id)

    def is_duplicate(self, token_id: str) -> tuple[bool, str]:
        """
        Check both open orders AND existing positions for duplicates.
        Returns (is_dup, reason).
        """
        if token_id in self._active_orders:
            return True, "Active order already exists"
        if self.has_position_for_token(token_id):
            pos = self._position_tracker.get_position(token_id)
            size_str = f"{pos.size:.1f}" if pos else "?"
            return True, f"Already holding {size_str} shares"
        return False, ""

    # ── Order placement ───────────────────────────────────────────────────

    def place_limit_buy(
        self,
        token_id: str,
        best_bid: float,
        market_question: str,
        outcome: str,
        size: float | None = None,
        neg_risk: bool = False,
        tick_size: str = "0.01",
    ) -> OrderPlacementResult:
        """
        Place a GTC limit buy one tick above *best_bid*.

        Returns an OrderPlacementResult indicating success or failure reason.
        """
        if self._client is None and not DRY_RUN:
            return OrderPlacementResult(False, reason="Client not initialised")

        size = size or ORDER_SIZE
        our_price = round(best_bid + TICK_SIZE, 2)

        # Cap at MAX_BID_PRICE
        if our_price > MAX_BID_PRICE:
            our_price = MAX_BID_PRICE

        # Duplicate check — orders AND positions
        is_dup, dup_reason = self.is_duplicate(token_id)
        if is_dup:
            return OrderPlacementResult(
                False, reason=f"Duplicate — {dup_reason}"
            )

        # Safety limits
        allowed, reason = self.can_place_order(size, our_price)
        if not allowed:
            return OrderPlacementResult(False, reason=reason)

        # Build and submit order
        if DRY_RUN:
            order_id = f"DRY-{token_id[:8]}-{int(time.time())}"
            log.info(
                "DRY RUN | %s | %s | best_bid=%.2f | our_bid=%.2f | size=%.2f | (no order sent)",
                market_question[:60],
                outcome,
                best_bid,
                our_price,
                size,
            )
        else:
            from py_clob_client.clob_types import CreateOrderOptions

            order_args = OrderArgs(
                price=our_price,
                size=size,
                side="BUY",
                token_id=token_id,
            )

            # Try both neg_risk values — the CLOB signature hash includes neg_risk,
            # and neither Gamma nor CLOB reliably tells us the correct value.
            # Strategy: try the Gamma value first, then flip it on "invalid signature".
            attempts = [neg_risk, not neg_risk]
            last_error = None

            for attempt_idx, try_neg_risk in enumerate(attempts):
                try:
                    options = CreateOrderOptions(
                        tick_size=tick_size,
                        neg_risk=try_neg_risk,
                    )
                    log.info(
                        "Signing order (attempt %d): token=%s | price=%.2f | neg_risk=%s | tick=%s",
                        attempt_idx + 1, token_id[:12], our_price, try_neg_risk, tick_size,
                    )

                    signed_order = self._client.create_order(order_args, options)
                    resp = self._client.post_order(signed_order, OrderType.GTC)

                    order_id = (
                        resp.get("orderID")
                        or resp.get("order_id")
                        or resp.get("id")
                        or "unknown"
                    )

                    if not resp or resp.get("success") is False:
                        error_msg = resp.get("errorMsg") or resp.get("error") or str(resp)
                        return OrderPlacementResult(False, reason=f"CLOB rejected: {error_msg}")

                    # Success! Cache the working neg_risk for this token
                    if try_neg_risk != neg_risk:
                        log.info("neg_risk=%s worked (Gamma said %s) — cached", try_neg_risk, neg_risk)
                    OrderManager._neg_risk_cache[token_id] = try_neg_risk
                    break  # order placed successfully

                except Exception as exc:
                    last_error = exc
                    reason = _extract_error_reason(exc)

                    if "invalid signature" in reason.lower() and attempt_idx == 0:
                        log.info(
                            "Invalid signature with neg_risk=%s — retrying with %s",
                            try_neg_risk, not try_neg_risk,
                        )
                        continue  # try flipped value
                    else:
                        log.warning("Order failed for %s: %s", token_id[:12], reason)
                        return OrderPlacementResult(False, reason=reason)
            else:
                # Both attempts failed
                reason = _extract_error_reason(last_error) if last_error else "Unknown"
                log.warning("Order failed for %s after both neg_risk attempts: %s", token_id[:12], reason)
                return OrderPlacementResult(False, reason=reason)

        # Track the order
        now = datetime.now(timezone.utc).isoformat()
        tracked = TrackedOrder(
            order_id=order_id,
            token_id=token_id,
            market_question=market_question,
            outcome=outcome,
            price=our_price,
            size=size,
            placed_at=now,
        )
        self._active_orders[token_id] = tracked

        log.info(
            "%s | %s | %s | best_bid=%.2f | our_bid=%.2f | size=%.2f | id=%s",
            "DRY RUN ORDER" if DRY_RUN else "ORDER PLACED",
            market_question[:60],
            outcome,
            best_bid,
            our_price,
            size,
            order_id,
        )

        return OrderPlacementResult(True, order_id=order_id)

    # ── Sync / prune filled / cancelled orders ────────────────────────────

    def sync_open_orders(self) -> None:
        """
        Query the CLOB for our current open orders and remove any that
        have been filled, cancelled, or are no longer active.
        In DRY_RUN mode, simply clears all tracked orders each loop
        so the bot can re-discover markets fresh.
        """
        if not self._active_orders:
            return

        if DRY_RUN:
            log.debug("DRY RUN — clearing %d simulated orders", len(self._active_orders))
            self._active_orders.clear()
            return

        if self._client is None:
            return

        try:
            open_orders_resp = self._client.get_orders()
        except Exception as exc:
            log.warning("Failed to sync open orders: %s", exc)
            return

        # Build a set of order IDs that the CLOB still considers open
        if isinstance(open_orders_resp, list):
            clob_open_ids = set()
            for o in open_orders_resp:
                oid = o.get("id") or o.get("orderID") or o.get("order_id")
                if oid:
                    clob_open_ids.add(oid)
        elif isinstance(open_orders_resp, dict):
            orders_list = open_orders_resp.get("orders") or open_orders_resp.get("data") or []
            clob_open_ids = set()
            for o in orders_list:
                oid = o.get("id") or o.get("orderID") or o.get("order_id")
                if oid:
                    clob_open_ids.add(oid)
        else:
            log.warning("Unexpected open orders response type: %s", type(open_orders_resp))
            return

        # Prune any tracked order whose ID is no longer open
        to_remove = []
        for token_id, tracked in self._active_orders.items():
            if tracked.order_id not in clob_open_ids:
                log.info(
                    "ORDER FILLED/CANCELLED | %s | %s | price=%.2f | id=%s",
                    tracked.market_question[:60],
                    tracked.outcome,
                    tracked.price,
                    tracked.order_id,
                )
                to_remove.append(token_id)

        for tid in to_remove:
            del self._active_orders[tid]

        if to_remove:
            log.info("Pruned %d filled/cancelled orders — %d still active",
                     len(to_remove), len(self._active_orders))

    # ── Introspection ─────────────────────────────────────────────────────

    def get_active_orders(self) -> list[TrackedOrder]:
        return list(self._active_orders.values())

    def summary_lines(self) -> list[str]:
        """Return formatted summary lines for the status table."""
        orders = list(self._active_orders.values())
        if not orders:
            return []

        mkt_w = min(max(len(o.market_question) for o in orders), 50)
        out_w = max(max(len(o.outcome) for o in orders), 7)

        lines = []
        for o in orders:
            lines.append(
                f"  {o.market_question[:mkt_w]:<{mkt_w}s} | {o.outcome:<{out_w}s} | "
                f"bid={o.price:.2f} | size={o.size:.1f} | id={o.order_id[:12]}"
            )
        return lines
