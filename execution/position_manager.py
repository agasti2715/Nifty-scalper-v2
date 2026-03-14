# ═══════════════════════════════════════════════════════════════
#  execution/position_manager.py  –  Real-time P&L & exit logic
# ═══════════════════════════════════════════════════════════════

import threading
import time
import logging
from typing import Optional

from core.models import (
    Position, ExitDecision, ExitReason, Direction
)
from config.settings import (
    PROFIT_TARGET_PTS, STOP_LOSS_PTS,
    TRAILING_SL, TRAILING_SL_OFFSET,
    LOTS_PER_TRADE, LOT_SIZE,
    MAX_OPEN_TRADES, MAX_DAILY_LOSS, MAX_DAILY_TRADES,
)

log = logging.getLogger(__name__)


class PositionManager:

    def __init__(self):
        self._lock           = threading.RLock()
        self._positions:     dict[str, Position] = {}
        self._daily_pnl:     float = 0.0
        self._daily_trades:  int   = 0
        self._trade_counter: int   = 0
        self._killed:        bool  = False

    # ── Queries ──────────────────────────────────────────────

    @property
    def open_count(self) -> int:
        with self._lock:
            return sum(1 for p in self._positions.values() if p.is_open)

    @property
    def daily_pnl(self) -> float:
        with self._lock:
            return self._daily_pnl

    @property
    def is_killed(self) -> bool:
        return self._killed

    def can_open(self) -> tuple[bool, str]:
        if self._killed:
            return False, "Kill switch active (daily loss limit)"
        with self._lock:
            if self.open_count >= MAX_OPEN_TRADES:
                return False, f"Max concurrent trades ({MAX_OPEN_TRADES})"
            if self._daily_trades >= MAX_DAILY_TRADES:
                return False, f"Max daily trades ({MAX_DAILY_TRADES})"
        return True, ""

    def already_open(self, symbol: str) -> bool:
        with self._lock:
            return any(
                p.symbol == symbol and p.is_open
                for p in self._positions.values()
            )

    def get_all_open(self) -> list[Position]:
        with self._lock:
            return [p for p in self._positions.values() if p.is_open]

    # ── Lifecycle ────────────────────────────────────────────

    def open_position(
        self,
        symbol:      str,
        direction:   Direction,
        fill_price:  float,
        pattern_key: str = "",
        lots:        int  = LOTS_PER_TRADE,
    ) -> Position:
        with self._lock:
            self._trade_counter += 1
            self._daily_trades  += 1
            tid = f"T{self._trade_counter:05d}"
            qty = lots * LOT_SIZE

            if direction == Direction.BUY:
                sl_price     = fill_price - STOP_LOSS_PTS
                target_price = fill_price + PROFIT_TARGET_PTS
            else:
                sl_price     = fill_price + STOP_LOSS_PTS
                target_price = fill_price - PROFIT_TARGET_PTS

            pos = Position(
                trade_id     = tid,
                symbol       = symbol,
                direction    = direction,
                entry_price  = fill_price,
                qty          = qty,
                current_ltp  = fill_price,
                high_water   = fill_price,
                sl_price     = sl_price,
                target_price = target_price,
                pattern_key  = pattern_key,
            )
            self._positions[tid] = pos

        log.info(
            f"[OPEN]  {tid} | {symbol} | {direction.value} | "
            f"Fill=₹{fill_price:.2f} | SL=₹{sl_price:.2f} | "
            f"Tgt=₹{target_price:.2f} | Qty={qty}"
        )
        return pos

    def close_position(
        self,
        trade_id:   str,
        exit_price: float,
        reason:     ExitReason,
    ) -> Optional[Position]:
        with self._lock:
            pos = self._positions.get(trade_id)
            if not pos or not pos.is_open:
                return None
            pos.is_open     = False
            pos.current_ltp = exit_price
            self._compute_pnl(pos, exit_price)
            self._daily_pnl += pos.pnl

            log.info(
                f"[CLOSE] {trade_id} | {pos.symbol} | {reason.value} | "
                f"Entry=₹{pos.entry_price:.2f} → Exit=₹{exit_price:.2f} | "
                f"P&L=₹{pos.pnl:+.2f} | Daily=₹{self._daily_pnl:+.2f}"
            )

            if self._daily_pnl <= -abs(MAX_DAILY_LOSS) and not self._killed:
                self._killed = True
                log.critical(
                    f"🔴 DAILY LOSS LIMIT ₹{MAX_DAILY_LOSS} HIT — "
                    "algo killed for today."
                )
        return pos

    # ── Tick-level exit monitor ───────────────────────────────

    def on_quote(self, symbol: str, ltp: float) -> list[ExitDecision]:
        """
        Called on every tick for a symbol.
        Returns list of ExitDecisions that need immediate execution.
        Processes all open positions for that symbol.
        """
        exits: list[ExitDecision] = []
        with self._lock:
            for pos in self._positions.values():
                if not pos.is_open or pos.symbol != symbol:
                    continue
                pos.current_ltp = ltp
                self._compute_pnl(pos, ltp)
                decision = self._check_exit(pos, ltp)
                if decision:
                    pos.is_open = False
                    exits.append(decision)

        # Book P&L outside the loop
        for ed in exits:
            with self._lock:
                self._daily_pnl += ed.position.pnl
                if self._daily_pnl <= -abs(MAX_DAILY_LOSS) and not self._killed:
                    self._killed = True
                    log.critical("🔴 DAILY LOSS LIMIT HIT — algo killed.")

        return exits

    def _check_exit(self, pos: Position, ltp: float) -> Optional[ExitDecision]:
        """Pure logic — called under lock."""
        if pos.direction == Direction.BUY:
            # Update trailing SL
            if TRAILING_SL and ltp > pos.high_water:
                pos.high_water = ltp
                profit = ltp - pos.entry_price
                if profit >= TRAILING_SL_OFFSET:
                    new_sl = round(ltp - TRAILING_SL_OFFSET, 2)
                    if new_sl > pos.sl_price:
                        log.debug(
                            f"Trail ↑ {pos.trade_id}: "
                            f"SL {pos.sl_price:.2f}→{new_sl:.2f}"
                        )
                        pos.sl_price = new_sl

            if ltp >= pos.target_price:
                return ExitDecision(pos, ExitReason.TARGET, ltp)
            if ltp <= pos.sl_price:
                reason = (
                    ExitReason.TRAILING_SL
                    if pos.sl_price > pos.entry_price - STOP_LOSS_PTS
                    else ExitReason.STOPLOSS
                )
                return ExitDecision(pos, reason, ltp)

        else:  # SELL
            if TRAILING_SL and ltp < pos.high_water:
                pos.high_water = ltp
                profit = pos.entry_price - ltp
                if profit >= TRAILING_SL_OFFSET:
                    new_sl = round(ltp + TRAILING_SL_OFFSET, 2)
                    if new_sl < pos.sl_price:
                        pos.sl_price = new_sl

            if ltp <= pos.target_price:
                return ExitDecision(pos, ExitReason.TARGET, ltp)
            if ltp >= pos.sl_price:
                reason = (
                    ExitReason.TRAILING_SL
                    if pos.sl_price < pos.entry_price + STOP_LOSS_PTS
                    else ExitReason.STOPLOSS
                )
                return ExitDecision(pos, reason, ltp)

        return None

    @staticmethod
    def _compute_pnl(pos: Position, ltp: float):
        if pos.direction == Direction.BUY:
            pos.pnl = (ltp - pos.entry_price) * pos.qty
        else:
            pos.pnl = (pos.entry_price - ltp) * pos.qty

    def summary(self) -> dict:
        with self._lock:
            open_pos = [p for p in self._positions.values() if p.is_open]
            return {
                "open":         len(open_pos),
                "total_today":  self._daily_trades,
                "daily_pnl":    round(self._daily_pnl, 2),
                "unrealised":   round(sum(p.pnl for p in open_pos), 2),
                "killed":       self._killed,
            }
