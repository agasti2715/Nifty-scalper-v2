# ═══════════════════════════════════════════════════════════════
#  config/settings.py  –  All tunable parameters
# ═══════════════════════════════════════════════════════════════

# ── Fyers credentials ────────────────────────────────────────
FYERS_APP_ID       = "YOUR_APP_ID"          # e.g. "XYZ123-100"
FYERS_SECRET_KEY   = "YOUR_SECRET_KEY"
FYERS_REDIRECT_URI = "https://127.0.0.1/"
ACCESS_TOKEN_FILE  = "config/access_token.txt"

# ── Underlying ───────────────────────────────────────────────
UNDERLYING_SYMBOL  = "NSE:NIFTY50-INDEX"
EXCHANGE           = "NSE"
INDEX_NAME         = "NIFTY"
LOT_SIZE           = 50
STRIKE_SPACING     = 50

# ── P&L targets (premium points) ────────────────────────────
PROFIT_TARGET_PTS  = 2.0
STOP_LOSS_PTS      = 1.0
TRAILING_SL        = True
TRAILING_SL_OFFSET = 0.50      # trail by 0.5 pts once profit ≥ 0.5 pts

# ── Position sizing ──────────────────────────────────────────
LOTS_PER_TRADE     = 1
MAX_OPEN_TRADES    = 20
MAX_DAILY_LOSS     = 5000      # ₹ kill switch
MAX_DAILY_TRADES   = 150

# ── Strike selection ─────────────────────────────────────────
ATM_OFFSET_RANGE   = 2         # ATM ± 2 strikes
MIN_OI             = 100_000
MIN_VOLUME         = 200
MIN_PREMIUM        = 5.0
MAX_PREMIUM        = 300.0

# ── Microstructure signal thresholds ─────────────────────────
# Spread signals
SPREAD_COMPRESSION_THRESH  = 0.30   # spread narrows by ≥30% → signal
SPREAD_WIDE_FILTER         = 3.0    # ignore if spread > ₹3 (illiquid)

# Order flow imbalance  (bid_size / ask_size ratio)
OFI_BUY_THRESH    = 1.40    # bid_sz ≥ 1.4× ask_sz  → buy pressure
OFI_SELL_THRESH   = 0.70    # bid_sz ≤ 0.7× ask_sz  → sell pressure
OFI_WINDOW        = 10      # rolling ticks to aggregate OFI

# Quote dynamics
QUOTE_LIFT_WINDOW  = 5       # ticks to measure ask-lift vs bid-lift speed
QUOTE_LIFT_THRESH  = 0.60    # ask moved up ≥60% of ticks → sellers retreating

# Tick pressure
TICK_PRESSURE_WINDOW = 20    # last N ticks
TICK_BUY_THRESH      = 0.62  # ≥62% of ticks at ask → buy pressure
TICK_SELL_THRESH     = 0.38  # ≤38% of ticks at ask → sell pressure

# Min sub-signals before entry (1-4)
MIN_MICROSTRUCTURE_SCORE = 2

# ── Adaptive learning ─────────────────────────────────────────
LEARNING_DECAY        = 0.92    # weight of older trades (per-trade decay)
LEARNING_MIN_SAMPLES  = 5       # need ≥5 historical trades before trusting score
LEARNING_THRESHOLD    = 0.55    # pattern win-rate must exceed 55% to trade
PATTERN_DB_FILE       = "data/pattern_weights.json"
PATTERN_CONTEXT_BINS  = {
    "time_of_day":  ["0915","1000","1100","1200","1300","1400","1500"],
    "spread_level": ["tight","normal","wide"],
    "oi_zone":      ["low","medium","high"],
}

# ── Execution ─────────────────────────────────────────────────
ORDER_TYPE             = "LIMIT"        # aggressive limit at ask/bid
LIMIT_SLIP_TICKS       = 1             # allow 1 tick of slip on limit
FILL_TIMEOUT_MS        = 200           # ms before retry
MAX_ENTRY_RETRIES      = 2             # retry with +1 tick if not filled
IOC_FALLBACK           = True          # use IOC market if retries exhausted
ORDER_PRODUCT_TYPE     = "INTRADAY"    # MIS

# ── Timing ───────────────────────────────────────────────────
TRADE_START           = "09:20"
TRADE_END             = "15:10"
EOD_SQUAREOFF_TIME    = "15:15"
CHAIN_REFRESH_SECS    = 300
TICK_POLL_SECS        = 0.05           # 50ms poll loop (20Hz)

# ── Logging ──────────────────────────────────────────────────
LOG_DIR               = "logs"
LOG_LEVEL             = "INFO"
TRADE_LOG_CSV         = "logs/trades.csv"
PAPER_TRADE           = True           # ← set False for live
