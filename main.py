#!/usr/bin/env python3
# ═══════════════════════════════════════════════════════════════
#  main.py  –  Entry point  (run: python main.py)
# ═══════════════════════════════════════════════════════════════

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from config.settings import PAPER_TRADE
from core.algo_engine import AlgoEngine


BANNER = """
╔══════════════════════════════════════════════════════════════╗
║     NIFTY 50  MICROSTRUCTURE SCALPING ALGO  v2.0           ║
║                                                              ║
║  Signals: Spread Compression │ OFI │ Quote Dynamics │ Tick  ║
║  Target: +2 pts  │  SL: -1 pt  │  Trailing SL: 0.5 pts     ║
║  Execution: Aggressive Limit @ Ask/Bid  │  IOC Fallback     ║
║  Learning: Adaptive pattern weights (decay={decay})         ║
╚══════════════════════════════════════════════════════════════╝
"""

def main():
    from config.settings import LEARNING_DECAY
    print(BANNER.format(decay=LEARNING_DECAY))

    if PAPER_TRADE:
        print("⚠️   PAPER TRADE MODE  — no real orders.\n"
              "    Edit config/settings.py → PAPER_TRADE = False for live.\n")
    else:
        confirm = input(
            "🔴  LIVE TRADING ACTIVE — real money at risk.\n"
            "    Type  YES  to proceed: "
        ).strip()
        if confirm != "YES":
            print("Aborted."); return

    AlgoEngine().run()


if __name__ == "__main__":
    main()
