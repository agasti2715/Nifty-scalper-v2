# ═══════════════════════════════════════════════════════════════
#  core/models.py  –  Shared data classes
# ═══════════════════════════════════════════════════════════════

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional
import time


class Direction(Enum):
    BUY  = "BUY"
    SELL = "SELL"
    NONE = "NONE"


class TickSide(Enum):
    """Which side of the book a trade printed on."""
    ASK  = "ASK"    # buyer aggressed  → bullish tick
    BID  = "BID"    # seller aggressed → bearish tick
    NONE = "NONE"   # mid / unknown


@dataclass
class Quote:
    """Single L1 quote snapshot from WebSocket."""
    symbol:    str
    ltp:       float
    bid:       float
    ask:       float
    bid_size:  int
    ask_size:  int
    volume:    int
    oi:        int
    timestamp: float = field(default_factory=time.time)

    @property
    def spread(self) -> float:
        return round(self.ask - self.bid, 2)

    @property
    def mid(self) -> float:
        return round((self.bid + self.ask) / 2, 2)

    @property
    def tick_side(self) -> TickSide:
        """Classify last trade: above mid = ask-side, below mid = bid-side."""
        if self.ltp >= self.ask:
            return TickSide.ASK
        if self.ltp <= self.bid:
            return TickSide.BID
        return TickSide.NONE

    @property
    def ofi(self) -> float:
        """
        Order Flow Imbalance ratio.
        > 1.0 → more bids (buy pressure)
        < 1.0 → more asks (sell pressure)
        """
        denom = self.ask_size if self.ask_size > 0 else 1
        return self.bid_size / denom


@dataclass
class MicrostructureSignal:
    """Output from the microstructure signal engine."""
    symbol:          str
    direction:       Direction
    score:           int               # 0-4 sub-signals confirmed
    confidence:      float             # 0.0-1.0 (from pattern learner)
    entry_price:     float             # aggressive limit price
    spread:          float
    ofi:             float
    reasons:         list[str] = field(default_factory=list)
    pattern_key:     str = ""          # fingerprint for learning
    timestamp:       float = field(default_factory=time.time)


@dataclass
class Position:
    trade_id:     str
    symbol:       str
    direction:    Direction
    entry_price:  float
    qty:          int
    entry_time:   float = field(default_factory=time.time)
    current_ltp:  float = 0.0
    high_water:   float = 0.0
    sl_price:     float = 0.0
    target_price: float = 0.0
    is_open:      bool  = True
    pnl:          float = 0.0
    pattern_key:  str   = ""


class ExitReason(Enum):
    TARGET       = "TARGET"
    STOPLOSS     = "STOPLOSS"
    TRAILING_SL  = "TRAILING_SL"
    MANUAL       = "MANUAL"
    EOD_SQOFF    = "EOD_SQUAREOFF"


@dataclass
class ExitDecision:
    position:   Position
    reason:     ExitReason
    exit_price: float
