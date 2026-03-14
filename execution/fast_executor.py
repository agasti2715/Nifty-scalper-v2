# ═══════════════════════════════════════════════════════════════
#  execution/fast_executor.py  –  Aggressive limit + IOC fallback
# ═══════════════════════════════════════════════════════════════
"""
Execution flow for a BUY entry:
  1. Place LIMIT order at current ASK  (aggressive – expect immediate fill)
  2. Wait FILL_TIMEOUT_MS milliseconds
  3. If unfilled → modify price to ASK + 1 tick, retry (MAX_ENTRY_RETRIES)
  4. If still unfilled → cancel & place IOC MARKET order

For SELL entry: mirror at BID side.

For exits: always MARKET (fastest possible close to protect P&L).

Paper-trade mode simulates fills at current quote mid/ask/bid.
"""

import time
import logging
import threading
from dataclasses import dataclass
from typing import Optional

from core.models import Direction, ExitReason
from config.settings import (
    FILL_TIMEOUT_MS, MAX_ENTRY_RETRIES,
    IOC_FALLBACK, ORDER_PRODUCT_TYPE,
    LOTS_PER_TRADE, LOT_SIZE, PAPER_TRADE,
)

log = logging.getLogger(__name__)
TICK_SIZE = 0.05    # Nifty option minimum tick = ₹0.05


@dataclass
class FillResult:
    success:    bool
    order_id:   str
    fill_price: float
    attempts:   int = 1
    message:    str = ""


class FastExecutor:

    def __init__(self, fyers_client):
        self.fyers       = fyers_client
        self._id_counter = 0
        self._lock       = threading.Lock()
        self._order_log: list[dict] = []

    # ── Public API ────────────────────────────────────────────

    def enter(
        self,
        symbol:     str,
        direction:  Direction,
        ask:        float,
        bid:        float,
        lots:       int = LOTS_PER_TRADE,
    ) -> FillResult:
        """
        Aggressive limit entry.
        BUY  → limit at ask  (takes the offer immediately)
        SELL → limit at bid  (hits the bid immediately)
        """
        qty         = lots * LOT_SIZE
        limit_price = ask if direction == Direction.BUY else bid
        side        = 1   if direction == Direction.BUY else -1

        log.info(
            f"[ENTRY] {'BUY' if side==1 else 'SELL'} {qty}×{symbol} "
            f"| Lmt={limit_price:.2f} | ask={ask:.2f} bid={bid:.2f}"
        )

        if PAPER_TRADE:
            return self._paper_fill(symbol, direction, limit_price, qty, "ENTRY")

        return self._aggressive_limit(
            symbol, side, qty, limit_price, ask, bid, tag="ENTRY"
        )

    def exit_position(
        self,
        symbol:    str,
        direction: Direction,   # original entry direction
        qty:       int,
        ltp:       float,
        reason:    ExitReason,
    ) -> FillResult:
        """
        Exits are always MARKET for speed (protecting P&L > price).
        """
        side       = -1 if direction == Direction.BUY else 1
        side_label = "SELL" if direction == Direction.BUY else "BUY(cover)"

        log.info(
            f"[EXIT]  {side_label} {qty}×{symbol} @ mkt≈{ltp:.2f} | {reason.value}"
        )

        if PAPER_TRADE:
            slip = -0.10 if direction == Direction.BUY else 0.10
            return self._paper_fill(
                symbol, direction, ltp + slip, qty,
                f"EXIT-{reason.value}"
            )

        return self._market_order(symbol, side, qty, ltp, tag=f"EXIT-{reason.value}")

    # ── Core execution logic ──────────────────────────────────

    def _aggressive_limit(
        self,
        symbol:      str,
        side:        int,
        qty:         int,
        limit_price: float,
        ask:         float,
        bid:         float,
        tag:         str,
    ) -> FillResult:
        """
        Try limit at ask/bid.  Retry with +1 tick slip.  IOC fallback.
        """
        price    = limit_price
        attempts = 0

        for attempt in range(MAX_ENTRY_RETRIES + 1):
            attempts += 1
            oid = self._place_limit(symbol, side, qty, price)
            if not oid:
                continue

            fill = self._wait_for_fill(oid, timeout_ms=FILL_TIMEOUT_MS)
            if fill and fill > 0:
                self._log_order(symbol, side, qty, fill, oid, tag)
                return FillResult(
                    success=True, order_id=oid,
                    fill_price=fill, attempts=attempts
                )

            # Not filled → cancel and retry with slip
            self._cancel_order(oid)
            slip  = TICK_SIZE if side == 1 else -TICK_SIZE
            price = round(price + slip, 2)
            log.debug(
                f"[RETRY] attempt={attempt+1} "
                f"new_price={price:.2f} {symbol}"
            )
            time.sleep(0.05)

        # IOC fallback
        if IOC_FALLBACK:
            log.warning(f"[IOC FALLBACK] {symbol} after {attempts} limit attempts")
            return self._ioc_market(symbol, side, qty, limit_price, tag)

        return FillResult(
            success=False, order_id="", fill_price=0,
            attempts=attempts, message="All retries exhausted"
        )

    def _place_limit(self, symbol: str, side: int, qty: int, price: float) -> Optional[str]:
        payload = {
            "symbol":       symbol,
            "qty":          qty,
            "type":         1,              # 1 = LIMIT
            "side":         side,
            "productType":  ORDER_PRODUCT_TYPE,
            "limitPrice":   price,
            "stopPrice":    0,
            "validity":     "DAY",
            "disclosedQty": 0,
            "offlineOrder": False,
        }
        try:
            resp = self.fyers.place_order(payload)
            if resp.get("s") == "ok":
                return resp.get("id")
            log.error(f"Limit order rejected: {resp.get('message', resp)}")
        except Exception as e:
            log.error(f"place_limit exception: {e}")
        return None

    def _market_order(
        self, symbol: str, side: int, qty: int, ltp: float, tag: str
    ) -> FillResult:
        payload = {
            "symbol":       symbol,
            "qty":          qty,
            "type":         2,              # 2 = MARKET
            "side":         side,
            "productType":  ORDER_PRODUCT_TYPE,
            "limitPrice":   0,
            "stopPrice":    0,
            "validity":     "DAY",
            "disclosedQty": 0,
            "offlineOrder": False,
        }
        try:
            resp = self.fyers.place_order(payload)
            if resp.get("s") == "ok":
                oid  = resp.get("id", "")
                fill = self._wait_for_fill(oid, timeout_ms=500) or ltp
                self._log_order(symbol, side, qty, fill, oid, tag)
                return FillResult(success=True, order_id=oid, fill_price=fill)
            msg = resp.get("message", str(resp))
            log.error(f"Market order failed: {msg}")
            return FillResult(success=False, order_id="", fill_price=ltp, message=msg)
        except Exception as e:
            log.error(f"market_order exception: {e}")
            return FillResult(success=False, order_id="", fill_price=ltp, message=str(e))

    def _ioc_market(
        self, symbol: str, side: int, qty: int, ref_price: float, tag: str
    ) -> FillResult:
        """IOC = Immediate or Cancel at market. Used as last resort."""
        payload = {
            "symbol":       symbol,
            "qty":          qty,
            "type":         2,
            "side":         side,
            "productType":  ORDER_PRODUCT_TYPE,
            "limitPrice":   0,
            "stopPrice":    0,
            "validity":     "IOC",
            "disclosedQty": 0,
            "offlineOrder": False,
        }
        try:
            resp = self.fyers.place_order(payload)
            if resp.get("s") == "ok":
                oid  = resp.get("id", "")
                fill = self._wait_for_fill(oid, timeout_ms=500) or ref_price
                self._log_order(symbol, side, qty, fill, oid, f"IOC-{tag}")
                return FillResult(success=True, order_id=oid, fill_price=fill, attempts=99)
            msg = resp.get("message", str(resp))
            return FillResult(success=False, order_id="", fill_price=ref_price, message=msg)
        except Exception as e:
            return FillResult(success=False, order_id="", fill_price=ref_price, message=str(e))

    def _wait_for_fill(self, order_id: str, timeout_ms: int) -> Optional[float]:
        """Poll order status until filled or timeout."""
        deadline = time.time() + timeout_ms / 1000
        while time.time() < deadline:
            try:
                resp = self.fyers.order_status({"id": order_id})
                if resp.get("s") == "ok":
                    book = resp.get("orderBook", [])
                    if book:
                        o = book[0]
                        # status 2 = filled
                        if o.get("status") == 2 and o.get("tradedPrice", 0) > 0:
                            return float(o["tradedPrice"])
                        # status 5 = rejected
                        if o.get("status") == 5:
                            log.warning(f"Order {order_id} rejected: {o.get('message')}")
                            return None
            except Exception:
                pass
            time.sleep(0.02)   # poll every 20ms
        return None

    def _cancel_order(self, order_id: str):
        try:
            self.fyers.cancel_order({"id": order_id})
        except Exception as e:
            log.debug(f"cancel_order error: {e}")

    # ── Paper trade simulation ────────────────────────────────

    def _paper_fill(
        self,
        symbol:    str,
        direction: Direction,
        price:     float,
        qty:       int,
        tag:       str,
    ) -> FillResult:
        with self._lock:
            self._id_counter += 1
            oid = f"PAPER-{self._id_counter:06d}"
        # Simulate realistic slippage: +0.05 on buys, -0.05 on sells
        fill = price + (0.05 if direction == Direction.BUY else -0.05)
        fill = round(fill, 2)
        self._log_order(symbol, 1 if direction == Direction.BUY else -1,
                        qty, fill, oid, f"PAPER-{tag}")
        return FillResult(success=True, order_id=oid, fill_price=fill)

    # ── Order log ────────────────────────────────────────────

    def _log_order(self, symbol, side, qty, price, oid, tag):
        import datetime
        self._order_log.append({
            "ts":       datetime.datetime.now().isoformat(timespec="milliseconds"),
            "symbol":   symbol,
            "side":     "BUY" if side == 1 else "SELL",
            "qty":      qty,
            "price":    price,
            "order_id": oid,
            "tag":      tag,
        })

    def get_order_log(self) -> list[dict]:
        return list(self._order_log)

    def cancel_all(self):
        """Cancel all pending orders (call on shutdown)."""
        if PAPER_TRADE:
            return
        try:
            resp = self.fyers.orderbook()
            for o in resp.get("orderBook", []):
                if o.get("status") in (1, 6):  # pending / trigger pending
                    self._cancel_order(o["id"])
        except Exception as e:
            log.error(f"cancel_all error: {e}")
