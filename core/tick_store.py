# ═══════════════════════════════════════════════════════════════
#  core/tick_store.py  –  Lock-free rolling tick buffer
# ═══════════════════════════════════════════════════════════════
"""
High-performance in-memory store for recent quotes.

Design goals:
  • Sub-millisecond reads  (deque slicing, no copying)
  • Thread-safe writes     (per-symbol RLock)
  • Microstructure helpers baked in (spread series, OFI series, tick sides)

Each symbol gets its own deque[Quote] capped at MAX_TICKS.
The signal engine reads directly from these deques.
"""

import threading
from collections import deque, defaultdict
from typing import Optional

from core.models import Quote, TickSide

MAX_TICKS = 200   # rolling window per symbol


class TickStore:

    def __init__(self):
        self._data:  dict[str, deque] = defaultdict(lambda: deque(maxlen=MAX_TICKS))
        self._locks: dict[str, threading.RLock] = defaultdict(threading.RLock)

    # ── Write ─────────────────────────────────────────────────

    def push(self, quote: Quote):
        sym = quote.symbol
        with self._locks[sym]:
            self._data[sym].append(quote)

    # ── Read ─────────────────────────────────────────────────

    def latest(self, symbol: str) -> Optional[Quote]:
        """Most recent quote."""
        with self._locks[symbol]:
            buf = self._data.get(symbol)
            return buf[-1] if buf else None

    def last_n(self, symbol: str, n: int) -> list[Quote]:
        """Last N quotes, oldest-first."""
        with self._locks[symbol]:
            buf = self._data.get(symbol)
            if not buf:
                return []
            return list(buf)[-n:]

    def count(self, symbol: str) -> int:
        with self._locks[symbol]:
            return len(self._data.get(symbol, []))

    # ── Microstructure series ─────────────────────────────────

    def spread_series(self, symbol: str, n: int) -> list[float]:
        """Last N bid-ask spreads."""
        return [q.spread for q in self.last_n(symbol, n)]

    def ofi_series(self, symbol: str, n: int) -> list[float]:
        """Last N order-flow-imbalance ratios."""
        return [q.ofi for q in self.last_n(symbol, n)]

    def tick_side_series(self, symbol: str, n: int) -> list[TickSide]:
        """Last N tick-side classifications."""
        return [q.tick_side for q in self.last_n(symbol, n)]

    def bid_series(self, symbol: str, n: int) -> list[float]:
        return [q.bid for q in self.last_n(symbol, n)]

    def ask_series(self, symbol: str, n: int) -> list[float]:
        return [q.ask for q in self.last_n(symbol, n)]

    def ltp_series(self, symbol: str, n: int) -> list[float]:
        return [q.ltp for q in self.last_n(symbol, n)]

    # ── Aggregate helpers ────────────────────────────────────

    def rolling_ofi(self, symbol: str, window: int) -> Optional[float]:
        """
        Aggregated OFI over window ticks.
        Sum(bid_size - ask_size) / Sum(bid_size + ask_size)
        Returns -1 to +1:  +1 = pure bid pressure, -1 = pure ask pressure
        """
        ticks = self.last_n(symbol, window)
        if not ticks:
            return None
        total_bid = sum(q.bid_size for q in ticks)
        total_ask = sum(q.ask_size for q in ticks)
        denom = total_bid + total_ask
        if denom == 0:
            return 0.0
        return (total_bid - total_ask) / denom

    def spread_pct_change(self, symbol: str, window: int) -> Optional[float]:
        """
        (current_spread - mean_spread_over_window) / mean_spread_over_window
        Negative value = compression (bullish sign of imminent move).
        """
        spreads = self.spread_series(symbol, window)
        if len(spreads) < 2:
            return None
        mean_spread = sum(spreads[:-1]) / (len(spreads) - 1)
        if mean_spread == 0:
            return 0.0
        return (spreads[-1] - mean_spread) / mean_spread

    def ask_lift_rate(self, symbol: str, window: int) -> Optional[float]:
        """
        Fraction of ticks where ask moved UP.
        High value → market makers lifting asks → sellers retreating → bullish.
        """
        asks = self.ask_series(symbol, window)
        if len(asks) < 2:
            return None
        lifts = sum(1 for i in range(1, len(asks)) if asks[i] > asks[i-1])
        return lifts / (len(asks) - 1)

    def bid_drop_rate(self, symbol: str, window: int) -> Optional[float]:
        """
        Fraction of ticks where bid moved DOWN.
        High value → market makers pulling bids → bearish.
        """
        bids = self.bid_series(symbol, window)
        if len(bids) < 2:
            return None
        drops = sum(1 for i in range(1, len(bids)) if bids[i] < bids[i-1])
        return drops / (len(bids) - 1)

    def tick_buy_pressure(self, symbol: str, window: int) -> Optional[float]:
        """Fraction of last N ticks that printed on the ASK side."""
        sides = self.tick_side_series(symbol, window)
        if not sides:
            return None
        ask_ticks = sum(1 for s in sides if s == TickSide.ASK)
        return ask_ticks / len(sides)
