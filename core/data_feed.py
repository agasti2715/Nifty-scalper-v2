# ═══════════════════════════════════════════════════════════════
#  core/data_feed.py  –  Fyers WebSocket → Quote objects
# ═══════════════════════════════════════════════════════════════
"""
Parses every Fyers WebSocket message into a Quote object and:
  1. Pushes it to the TickStore (microstructure memory)
  2. Fires registered callbacks (position monitor, signal engine)

The feed runs in a daemon thread.
Reconnects automatically on drop.
"""

import time
import threading
import logging
from typing import Callable

from fyers_apiv3.FyersWebsocket import data_ws

from core.models import Quote
from core.tick_store import TickStore
from config.settings import (
    FYERS_APP_ID, WS_RECONNECT_DELAY := 3,
)

log = logging.getLogger(__name__)


class DataFeed:

    def __init__(self, access_token: str, tick_store: TickStore):
        self._token      = access_token
        self._store      = tick_store
        self._lock       = threading.Lock()
        self._subscribed: set[str] = set()
        self._callbacks:  list[Callable[[Quote], None]] = []
        self._ws         = None
        self._running    = False

    # ── Public ───────────────────────────────────────────────

    def start(self):
        self._running = True
        threading.Thread(target=self._connect_loop, daemon=True,
                         name="DataFeed-WS").start()
        log.info("DataFeed started.")

    def stop(self):
        self._running = False
        if self._ws:
            try: self._ws.close()
            except Exception: pass

    def subscribe(self, symbols: list[str]):
        new = [s for s in symbols if s not in self._subscribed]
        if not new:
            return
        with self._lock:
            self._subscribed.update(new)
        if self._ws:
            try:
                for batch in self._batched(list(self._subscribed), 50):
                    self._ws.subscribe(symbols=batch, data_type="SymbolUpdate")
            except Exception as e:
                log.warning(f"Subscribe error: {e}")
        log.info(f"Subscribed +{len(new)} symbols (total={len(self._subscribed)})")

    def unsubscribe(self, symbols: list[str]):
        with self._lock:
            for s in symbols:
                self._subscribed.discard(s)

    def on_quote(self, fn: Callable[[Quote], None]):
        """Register a callback invoked on every parsed quote."""
        self._callbacks.append(fn)

    # ── WS internals ────────────────────────────────────────

    def _connect_loop(self):
        while self._running:
            try:
                self._ws = data_ws.FyersDataSocket(
                    access_token  = f"{FYERS_APP_ID}:{self._token}",
                    log_path      = "logs/ws.log",
                    litemode      = False,
                    write_to_file = False,
                    reconnect     = True,
                    on_connect    = self._on_connect,
                    on_close      = self._on_close,
                    on_error      = self._on_error,
                    on_message    = self._on_message,
                )
                self._ws.connect()
            except Exception as e:
                log.error(f"WS exception: {e}")
            if self._running:
                time.sleep(3)   # reconnect delay

    def _on_connect(self):
        log.info("WebSocket connected ✓")
        if self._subscribed:
            for batch in self._batched(list(self._subscribed), 50):
                self._ws.subscribe(symbols=batch, data_type="SymbolUpdate")

    def _on_close(self, code, reason):
        log.warning(f"WS closed {code}: {reason}")

    def _on_error(self, err):
        log.error(f"WS error: {err}")

    def _on_message(self, msg: dict):
        q = self._parse(msg)
        if q is None:
            return
        # 1. Store tick
        self._store.push(q)
        # 2. Fire callbacks (signal engine, position monitor)
        for cb in self._callbacks:
            try:    cb(q)
            except Exception as e:
                log.debug(f"Callback error: {e}")

    # ── Parser ───────────────────────────────────────────────

    @staticmethod
    def _parse(msg: dict) -> Quote | None:
        """
        Fyers SymbolUpdate fields:
          symbol / s, ltp / lp, bid, ask,
          bid_size (bsz / bidSz), ask_size (asz / askSz),
          vol, oi, tt (timestamp)
        Field names vary slightly by SDK version – try both.
        """
        try:
            sym = msg.get("symbol") or msg.get("s", "")
            if not sym:
                return None

            ltp  = float(msg.get("ltp",  msg.get("lp",  0)) or 0)
            bid  = float(msg.get("bid",  0) or 0)
            ask  = float(msg.get("ask",  0) or 0)
            bsz  = int(msg.get("bid_size", msg.get("bsz",  msg.get("bidSz", 0))) or 0)
            asz  = int(msg.get("ask_size", msg.get("asz",  msg.get("askSz", 0))) or 0)
            vol  = int(msg.get("vol",  0) or 0)
            oi   = int(msg.get("oi",   0) or 0)
            ts   = float(msg.get("tt", time.time()) or time.time())

            if ltp <= 0 or bid <= 0 or ask <= 0:
                return None

            return Quote(
                symbol   = sym,
                ltp      = ltp,
                bid      = bid,
                ask      = ask,
                bid_size = bsz,
                ask_size = asz,
                volume   = vol,
                oi       = oi,
                timestamp= ts,
            )
        except Exception:
            return None

    @staticmethod
    def _batched(lst, n):
        for i in range(0, len(lst), n):
            yield lst[i:i + n]
