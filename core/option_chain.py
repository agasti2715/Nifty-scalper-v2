# ═══════════════════════════════════════════════════════════════
#  core/option_chain.py  –  Fetch & filter Nifty option chain
# ═══════════════════════════════════════════════════════════════

import re
import datetime
from dataclasses import dataclass
from typing import Optional

from config.settings import (
    UNDERLYING_SYMBOL, INDEX_NAME, EXCHANGE,
    ATM_OFFSET_RANGE, STRIKE_SPACING,
    MIN_OI, MIN_VOLUME, MIN_PREMIUM, MAX_PREMIUM,
)


@dataclass
class OptionContract:
    symbol:      str
    strike:      float
    option_type: str
    expiry:      str
    ltp:         float = 0.0
    bid:         float = 0.0
    ask:         float = 0.0
    oi:          int   = 0
    volume:      int   = 0


def get_nearest_expiry_str() -> str:
    today  = datetime.date.today()
    now    = datetime.datetime.now().time()
    ahead  = (3 - today.weekday()) % 7
    if ahead == 0 and now > datetime.time(15, 30):
        ahead = 7
    expiry = today + datetime.timedelta(days=ahead)
    return expiry.strftime("%y%m%d")


def build_symbol(strike: float, otype: str, expiry: str) -> str:
    return f"{EXCHANGE}:{INDEX_NAME}{expiry}{int(strike)}{otype}"


def atm_strike(spot: float) -> float:
    return round(spot / STRIKE_SPACING) * STRIKE_SPACING


class OptionChainManager:

    def __init__(self, fyers_client):
        self.fyers   = fyers_client
        self._expiry = get_nearest_expiry_str()

    def fetch_spot(self) -> float:
        r = self.fyers.quotes({"symbols": UNDERLYING_SYMBOL})
        if r.get("s") != "ok":
            raise RuntimeError(f"Spot fetch failed: {r}")
        return float(r["d"][0]["v"]["lp"])

    def fetch_option_chain(self, spot: Optional[float] = None) -> list[OptionContract]:
        if spot is None:
            spot = self.fetch_spot()
        atm = atm_strike(spot)
        symbols = [
            build_symbol(atm + offset * STRIKE_SPACING, ot, self._expiry)
            for offset in range(-ATM_OFFSET_RANGE, ATM_OFFSET_RANGE + 1)
            for ot in ("CE", "PE")
        ]
        contracts = []
        for batch in [symbols[i:i+50] for i in range(0, len(symbols), 50)]:
            r = self.fyers.quotes({"symbols": ",".join(batch)})
            if r.get("s") != "ok":
                continue
            for item in r.get("d", []):
                c = self._parse(item)
                if c and self._liquid(c):
                    contracts.append(c)
        return contracts

    @staticmethod
    def _parse(item: dict) -> Optional[OptionContract]:
        try:
            sym = item["n"]
            v   = item["v"]
            m   = re.search(r"NIFTY(\d{6})(\d+)(CE|PE)$", sym)
            if not m: return None
            return OptionContract(
                symbol=sym, strike=float(m.group(2)),
                option_type=m.group(3), expiry=m.group(1),
                ltp=float(v.get("lp",0)), bid=float(v.get("bid",0)),
                ask=float(v.get("ask",0)), oi=int(v.get("oi",0)),
                volume=int(v.get("vol",0)),
            )
        except Exception:
            return None

    @staticmethod
    def _liquid(c: OptionContract) -> bool:
        return (c.oi >= MIN_OI and c.volume >= MIN_VOLUME
                and MIN_PREMIUM <= c.ltp <= MAX_PREMIUM)
