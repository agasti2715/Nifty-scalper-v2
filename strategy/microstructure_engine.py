# ═══════════════════════════════════════════════════════════════
#  strategy/microstructure_engine.py  –  Bid-ask signal logic
# ═══════════════════════════════════════════════════════════════
"""
4 independent microstructure sub-signals:

  1. SPREAD COMPRESSION
     When the bid-ask spread narrows sharply relative to its recent
     average, liquidity providers are tightening up because they expect
     an imminent directional move. The direction is given by which side
     is compressing (bid rising faster = bullish, ask falling faster = bullish).

  2. ORDER FLOW IMBALANCE (OFI)
     Aggregated (bid_size - ask_size) / (bid_size + ask_size) over
     last N ticks. Positive = buy pressure. Negative = sell pressure.
     This is the raw "who is aggressing" signal.

  3. QUOTE DYNAMICS (ask-lift / bid-drop)
     Market makers lift their asks when they expect a rally
     (they don't want to sell cheap). They drop bids when they expect a fall.
     Tracking how fast quotes move reveals MM conviction.

  4. TICK PRESSURE
     Fraction of ticks printing at or above the ask vs at or below the bid.
     Sustained ask-side prints = buyers running out of patience.

Each sub-signal votes BUY, SELL, or NEUTRAL.
Score = number of sub-signals agreeing.
Direction is taken only if score ≥ MIN_MICROSTRUCTURE_SCORE.
"""

import logging
import datetime
from typing import Optional

from core.tick_store import TickStore
from core.models import MicrostructureSignal, Direction, Quote
from config.settings import (
    SPREAD_COMPRESSION_THRESH, SPREAD_WIDE_FILTER,
    OFI_BUY_THRESH, OFI_SELL_THRESH, OFI_WINDOW,
    QUOTE_LIFT_WINDOW, QUOTE_LIFT_THRESH,
    TICK_PRESSURE_WINDOW, TICK_BUY_THRESH, TICK_SELL_THRESH,
    MIN_MICROSTRUCTURE_SCORE,
)

log = logging.getLogger(__name__)

# How many ticks needed before signals are meaningful
MIN_TICKS_REQUIRED = max(OFI_WINDOW, QUOTE_LIFT_WINDOW, TICK_PRESSURE_WINDOW) + 2


class MicrostructureEngine:
    """
    Stateless evaluator.  Call evaluate(symbol, tick_store) on every
    tick or quote update for a symbol.
    Returns MicrostructureSignal or None.
    """

    def evaluate(
        self,
        symbol:     str,
        store:      TickStore,
        current_q:  Quote,
    ) -> Optional[MicrostructureSignal]:

        if store.count(symbol) < MIN_TICKS_REQUIRED:
            return None

        # Hard filter: don't trade wide-spread options (illiquid)
        if current_q.spread > SPREAD_WIDE_FILTER:
            return None

        score_buy  = 0
        score_sell = 0
        reasons_buy:  list[str] = []
        reasons_sell: list[str] = []

        # ── Signal 1: Spread Compression ─────────────────────
        spct = store.spread_pct_change(symbol, window=15)
        if spct is not None:
            if spct <= -SPREAD_COMPRESSION_THRESH:
                # Spread compressed → move imminent, use OFI to pick direction
                ofi_raw = store.rolling_ofi(symbol, OFI_WINDOW) or 0
                if ofi_raw > 0:
                    score_buy  += 1
                    reasons_buy.append(
                        f"SpreadCompress={spct*100:.1f}% + OFI bias=BUY"
                    )
                else:
                    score_sell += 1
                    reasons_sell.append(
                        f"SpreadCompress={spct*100:.1f}% + OFI bias=SELL"
                    )

        # ── Signal 2: Order Flow Imbalance ────────────────────
        ofi = store.rolling_ofi(symbol, OFI_WINDOW)
        if ofi is not None:
            if ofi >= (OFI_BUY_THRESH - 1):   # rolling_ofi is -1..+1, convert
                score_buy  += 1
                reasons_buy.append(f"OFI={ofi:+.3f} (buy pressure)")
            elif ofi <= -(1 - OFI_SELL_THRESH):
                score_sell += 1
                reasons_sell.append(f"OFI={ofi:+.3f} (sell pressure)")

        # ── Signal 3: Quote Dynamics ──────────────────────────
        ask_lift = store.ask_lift_rate(symbol, QUOTE_LIFT_WINDOW)
        bid_drop = store.bid_drop_rate(symbol, QUOTE_LIFT_WINDOW)

        if ask_lift is not None and ask_lift >= QUOTE_LIFT_THRESH:
            score_buy  += 1
            reasons_buy.append(
                f"AskLift={ask_lift*100:.0f}% (MMs lifting offers)"
            )

        if bid_drop is not None and bid_drop >= QUOTE_LIFT_THRESH:
            score_sell += 1
            reasons_sell.append(
                f"BidDrop={bid_drop*100:.0f}% (MMs pulling bids)"
            )

        # ── Signal 4: Tick Pressure ───────────────────────────
        buy_press = store.tick_buy_pressure(symbol, TICK_PRESSURE_WINDOW)
        if buy_press is not None:
            if buy_press >= TICK_BUY_THRESH:
                score_buy  += 1
                reasons_buy.append(
                    f"TickPressure={buy_press*100:.0f}% on ASK (aggressive buyers)"
                )
            elif buy_press <= TICK_SELL_THRESH:
                score_sell += 1
                reasons_sell.append(
                    f"TickPressure={buy_press*100:.0f}% on BID (aggressive sellers)"
                )

        # ── Determine direction ───────────────────────────────
        if score_buy >= MIN_MICROSTRUCTURE_SCORE and score_buy >= score_sell:
            return MicrostructureSignal(
                symbol      = symbol,
                direction   = Direction.BUY,
                score       = score_buy,
                confidence  = 0.0,          # filled by PatternLearner
                entry_price = current_q.ask,  # aggressive: buy at ask
                spread      = current_q.spread,
                ofi         = ofi or 0.0,
                reasons     = reasons_buy,
                pattern_key = self._make_pattern_key(
                    symbol, current_q, Direction.BUY
                ),
            )

        if score_sell >= MIN_MICROSTRUCTURE_SCORE:
            return MicrostructureSignal(
                symbol      = symbol,
                direction   = Direction.SELL,
                score       = score_sell,
                confidence  = 0.0,
                entry_price = current_q.bid,  # aggressive: sell at bid
                spread      = current_q.spread,
                ofi         = ofi or 0.0,
                reasons     = reasons_sell,
                pattern_key = self._make_pattern_key(
                    symbol, current_q, Direction.SELL
                ),
            )

        return None

    # ── Pattern fingerprint ──────────────────────────────────

    @staticmethod
    def _make_pattern_key(
        symbol: str, q: Quote, direction: Direction
    ) -> str:
        """
        Compact string fingerprint of the market context.
        Used as the key in the pattern weight table.

        Format: {option_type}|{time_bucket}|{spread_level}|{direction}

        option_type  → CE or PE (from symbol)
        time_bucket  → 0915, 1000, 1100 … hour buckets
        spread_level → tight (<0.5), normal (0.5-1.5), wide (>1.5)
        """
        otype = "CE" if symbol.endswith("CE") else "PE"

        now    = datetime.datetime.now()
        hour   = now.hour
        minute = now.minute
        if hour == 9:
            t_bucket = "0915"
        elif hour == 10:
            t_bucket = "1000"
        elif hour == 11:
            t_bucket = "1100"
        elif hour == 12:
            t_bucket = "1200"
        elif hour == 13:
            t_bucket = "1300"
        elif hour == 14:
            t_bucket = "1400"
        else:
            t_bucket = "1500"

        spread = q.spread
        if spread < 0.5:
            sl = "tight"
        elif spread < 1.5:
            sl = "normal"
        else:
            sl = "wide"

        return f"{otype}|{t_bucket}|{sl}|{direction.value}"
