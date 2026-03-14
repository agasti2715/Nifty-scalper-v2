# ═══════════════════════════════════════════════════════════════
#  core/algo_engine.py  –  Master orchestrator v2
# ═══════════════════════════════════════════════════════════════
"""
Event flow (runs at ~20 Hz via 50ms poll):

  WebSocket tick
      ├─► TickStore.push(quote)
      ├─► PositionManager.on_quote()   → exit decisions → FastExecutor.exit()
      └─► MicrostructureEngine.evaluate()
              │  signal found?
              ├─► PatternLearner.is_approved()?
              │       YES → FastExecutor.enter() → PositionManager.open()
              └─► NO → skip

  On trade close:
      PatternLearner.record_trade(won=True/False)

  Every 5 min:
      Refresh option chain → subscribe new strikes

  At EOD / kill-switch:
      Square off all → print session report → PatternLearner.print_report()
"""

import os
import csv
import time
import logging
import datetime
import threading
from collections import defaultdict

from core.auth               import get_fyers_client
from core.tick_store         import TickStore
from core.data_feed          import DataFeed
from core.option_chain       import OptionChainManager, OptionContract
from core.models             import Quote, Direction, ExitReason, Position
from strategy.microstructure_engine import MicrostructureEngine
from execution.position_manager     import PositionManager
from execution.fast_executor        import FastExecutor
from learning.pattern_learner       import PatternLearner
from config.settings import (
    TICK_POLL_SECS, CHAIN_REFRESH_SECS,
    EOD_SQUAREOFF_TIME, TRADE_END,
    LOG_DIR, LOG_LEVEL, TRADE_LOG_CSV,
    ACCESS_TOKEN_FILE, PAPER_TRADE,
)

log = logging.getLogger(__name__)


# ── Logging setup ─────────────────────────────────────────────

def setup_logging():
    os.makedirs(LOG_DIR, exist_ok=True)
    fmt = "%(asctime)s.%(msecs)03d [%(levelname)-5s] %(name)s – %(message)s"
    logging.basicConfig(
        level    = getattr(logging, LOG_LEVEL, logging.INFO),
        format   = fmt,
        datefmt  = "%H:%M:%S",
        handlers = [
            logging.StreamHandler(),
            logging.FileHandler(f"{LOG_DIR}/algo.log"),
        ],
    )


# ── Trade CSV logger ─────────────────────────────────────────

class TradeLogger:
    _HDR = [
        "date","trade_id","symbol","direction","entry_price",
        "exit_price","qty","pnl_inr","exit_reason","duration_sec",
        "pattern_key","attempts"
    ]

    def __init__(self):
        os.makedirs(os.path.dirname(TRADE_LOG_CSV), exist_ok=True)
        if not os.path.exists(TRADE_LOG_CSV):
            with open(TRADE_LOG_CSV, "w", newline="") as f:
                csv.DictWriter(f, self._HDR).writeheader()

    def log(self, pos: Position, exit_price: float,
            reason: ExitReason, attempts: int = 1):
        row = {
            "date":        datetime.date.today().isoformat(),
            "trade_id":    pos.trade_id,
            "symbol":      pos.symbol,
            "direction":   pos.direction.value,
            "entry_price": pos.entry_price,
            "exit_price":  exit_price,
            "qty":         pos.qty,
            "pnl_inr":     round(pos.pnl, 2),
            "exit_reason": reason.value,
            "duration_sec":round(time.time() - pos.entry_time, 1),
            "pattern_key": pos.pattern_key,
            "attempts":    attempts,
        }
        with open(TRADE_LOG_CSV, "a", newline="") as f:
            csv.DictWriter(f, self._HDR).writerow(row)


# ── Algo Engine ──────────────────────────────────────────────

class AlgoEngine:

    def __init__(self):
        setup_logging()
        log.info("═" * 65)
        log.info("  Nifty 50 Microstructure Scalping Algo  v2.0")
        log.info(f"  Mode: {'📄 PAPER TRADE' if PAPER_TRADE else '🔴 LIVE TRADING'}")
        log.info("═" * 65)

        self.fyers      = get_fyers_client()
        with open(ACCESS_TOKEN_FILE) as f:
            token = f.read().strip()

        self.store      = TickStore()
        self.feed       = DataFeed(token, self.store)
        self.chain_mgr  = OptionChainManager(self.fyers)
        self.ms_engine  = MicrostructureEngine()
        self.pos_mgr    = PositionManager()
        self.executor   = FastExecutor(self.fyers)
        self.learner    = PatternLearner()
        self.trade_log  = TradeLogger()

        self._contracts: list[OptionContract] = []
        self._contract_set: set[str] = set()
        self._last_chain_refresh = 0.0
        self._running = False
        self._signal_cooldown: dict[str, float] = {}  # symbol → last signal ts
        self._COOLDOWN_SEC = 30   # don't re-enter same symbol within 30s

        # Wire callbacks
        self.feed.on_quote(self._on_quote)

    # ── Main loop ─────────────────────────────────────────────

    def run(self):
        log.info("Starting data feed…")
        self.feed.start()
        time.sleep(2)
        self._running = True

        # Initial chain load
        self._refresh_chain()

        log.info("✅  Algo engine running. Ctrl+C to stop.\n")
        last_status = 0.0

        try:
            while self._running:
                now  = time.time()
                nowt = datetime.datetime.now().time()

                # Kill switch
                if self.pos_mgr.is_killed:
                    log.critical("Kill switch active – squaring off & stopping.")
                    self._square_off_all(ExitReason.EOD_SQOFF)
                    break

                # EOD
                eod = datetime.time(*map(int, EOD_SQUAREOFF_TIME.split(":")))
                if nowt >= eod:
                    log.info("EOD reached – squaring off all positions.")
                    self._square_off_all(ExitReason.EOD_SQOFF)
                    break

                # Chain refresh
                if now - self._last_chain_refresh > CHAIN_REFRESH_SECS:
                    self._refresh_chain()
                    self._last_chain_refresh = now

                # Status print every 30s
                if now - last_status > 30:
                    self._print_status()
                    last_status = now

                time.sleep(TICK_POLL_SECS)

        except KeyboardInterrupt:
            log.info("Keyboard interrupt.")
        finally:
            self._shutdown()

    # ── Quote callback (runs in WS thread) ───────────────────

    def _on_quote(self, quote: Quote):
        """
        Hot path – called on every WebSocket message.
        Keep this fast: no I/O, no heavy computation.
        """
        sym = quote.symbol

        # 1. Check exits for existing positions (highest priority)
        exits = self.pos_mgr.on_quote(sym, quote.ltp)
        for ed in exits:
            self._handle_exit(ed.position, quote, ed.reason)

        # 2. Try entry signal (only if not already in this symbol)
        if not self._in_trading_window():
            return
        if self.pos_mgr.already_open(sym):
            return
        if sym not in self._contract_set:
            return
        if time.time() - self._signal_cooldown.get(sym, 0) < self._COOLDOWN_SEC:
            return

        allowed, _ = self.pos_mgr.can_open()
        if not allowed:
            return

        signal = self.ms_engine.evaluate(sym, self.store, quote)
        if signal is None:
            return

        # 3. Pattern learner gate
        signal.confidence = self.learner.get_confidence(signal.pattern_key)
        if not self.learner.is_approved(signal.pattern_key):
            log.debug(
                f"[SKIP] {sym} | pattern blocked | "
                f"conf={signal.confidence:.2f} | {signal.pattern_key}"
            )
            return

        log.info(
            f"[SIGNAL] {sym} | {signal.direction.value} | "
            f"score={signal.score} | conf={signal.confidence:.2f} | "
            f"{' + '.join(signal.reasons)}"
        )

        # 4. Execute entry
        self._signal_cooldown[sym] = time.time()
        result = self.executor.enter(
            symbol    = sym,
            direction = signal.direction,
            ask       = quote.ask,
            bid       = quote.bid,
        )

        if result.success:
            self.pos_mgr.open_position(
                symbol      = sym,
                direction   = signal.direction,
                fill_price  = result.fill_price,
                pattern_key = signal.pattern_key,
            )
        else:
            log.warning(f"Entry failed: {result.message}")

    # ── Exit handler ─────────────────────────────────────────

    def _handle_exit(self, pos: Position, quote: Quote, reason: ExitReason):
        result = self.executor.exit_position(
            symbol    = pos.symbol,
            direction = pos.direction,
            qty       = pos.qty,
            ltp       = quote.ltp,
            reason    = reason,
        )
        fill = result.fill_price if result.success else quote.ltp
        self.pos_mgr.close_position(pos.trade_id, fill, reason)
        self.trade_log.log(pos, fill, reason, result.attempts)

        # Feed pattern learner
        won = reason == ExitReason.TARGET or (
            reason == ExitReason.TRAILING_SL and pos.pnl > 0
        )
        if pos.pattern_key:
            self.learner.record_trade(pos.pattern_key, won=won)

    # ── Chain refresh ────────────────────────────────────────

    def _refresh_chain(self):
        try:
            spot      = self.chain_mgr.fetch_spot()
            contracts = self.chain_mgr.fetch_option_chain(spot)
            symbols   = [c.symbol for c in contracts]
            self._contracts   = contracts
            self._contract_set = set(symbols)
            self.feed.subscribe(symbols)
            log.info(
                f"Chain refreshed | spot=₹{spot:.0f} | "
                f"{len(contracts)} liquid contracts"
            )
        except Exception as e:
            log.error(f"Chain refresh failed: {e}")

    # ── EOD / force square-off ────────────────────────────────

    def _square_off_all(self, reason: ExitReason):
        open_pos = self.pos_mgr.get_all_open()
        log.info(f"Squaring off {len(open_pos)} positions → {reason.value}")
        for pos in open_pos:
            ltp = (self.store.latest(pos.symbol) or type("x", (), {"ltp": pos.entry_price})()).ltp
            result = self.executor.exit_position(
                pos.symbol, pos.direction, pos.qty, ltp, reason
            )
            fill = result.fill_price if result.success else ltp
            self.pos_mgr.close_position(pos.trade_id, fill, reason)
            self.trade_log.log(pos, fill, reason)
            if pos.pattern_key:
                self.learner.record_trade(pos.pattern_key, won=pos.pnl > 0)

    # ── Helpers ──────────────────────────────────────────────

    def _in_trading_window(self) -> bool:
        now = datetime.datetime.now().time()
        return (
            datetime.time(9, 20) <= now
            <= datetime.time(*map(int, TRADE_END.split(":")))
        )

    def _print_status(self):
        s = self.pos_mgr.summary()
        log.info(
            f"📊  Open={s['open']} | "
            f"Today={s['total_today']} trades | "
            f"Realised=₹{s['daily_pnl']:+.2f} | "
            f"Unrealised=₹{s['unrealised']:+.2f}"
        )

    def _shutdown(self):
        log.info("Shutting down…")
        self._square_off_all(ExitReason.EOD_SQOFF)
        self.feed.stop()
        self.executor.cancel_all()

        s = self.pos_mgr.summary()
        log.info("─" * 65)
        log.info(f"Session complete | Trades={s['total_today']} | P&L=₹{s['daily_pnl']:+.2f}")
        self.learner.print_report()
        log.info("═" * 65)
