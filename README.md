# Nifty 50 Microstructure Scalping Algo  v2.0

## What's new vs v1

| v1 (EMA/RSI) | v2 (Microstructure) |
|---|---|
| 60-second candles | Every tick (20Hz) |
| EMA crossover signal | Bid-ask spread dynamics |
| Volume spike filter | Order Flow Imbalance (OFI) |
| Static signal weights | Adaptive pattern learner |
| Market orders | Aggressive limit @ ask/bid |
| No learning | Win-rate weighted by time/spread/type |

---

## The 4 Microstructure Signals

### 1. Spread Compression
When the bid-ask spread **narrows sharply** (≥30% tighter than recent average), liquidity providers are converging — they expect an imminent directional move. Combined with OFI to pick direction.

```
spread_pct_change = (current_spread - mean_spread) / mean_spread
signal fires if: spread_pct_change ≤ -0.30
```

### 2. Order Flow Imbalance (OFI)
Aggregated measure of who is aggressing the book over last 10 ticks:
```
OFI = Σ(bid_size - ask_size) / Σ(bid_size + ask_size)
Range: -1 (pure sell) to +1 (pure buy)
BUY signal:  OFI ≥ +0.40
SELL signal: OFI ≤ -0.30
```

### 3. Quote Dynamics (Ask Lift / Bid Drop)
Market makers **lift their asks** when they expect a rally (don't want to sell cheap). They **pull their bids** when they expect a fall.
```
ask_lift_rate = fraction of last 5 ticks where ask moved UP
BUY signal: ask_lift_rate ≥ 60%

bid_drop_rate = fraction of last 5 ticks where bid moved DOWN
SELL signal: bid_drop_rate ≥ 60%
```

### 4. Tick Pressure
Sustained printing at the ask = buyers are impatient (bullish).
```
buy_pressure = ASK-side ticks / total ticks (last 20)
BUY signal:  buy_pressure ≥ 62%
SELL signal: buy_pressure ≤ 38%
```

---

## Adaptive Pattern Learner

Every trade close updates a **weighted win-rate table** keyed by:
```
{option_type} | {time_bucket} | {spread_level} | {direction}
e.g. "CE|1100|tight|BUY"
```

Exponential decay (factor=0.92) means **recent trades count more**.
After 5+ trades per pattern, the learner **blocks patterns below 55% win rate**.

Pattern table persists to `data/pattern_weights.json`.
Over days it learns:
- "CE BUY in tight spread at 11am" → great
- "PE SELL in wide spread at 14pm" → skip

---

## Execution Flow

```
Signal fires
    │
    ▼
Place LIMIT @ ask (BUY) or bid (SELL)
    │
    ├── Filled within 200ms? ──► DONE
    │
    ├── Not filled ──► bump price +1 tick, retry (×2)
    │
    └── Still not filled ──► IOC MARKET order (last resort)

Exit:
    MARKET order (always) — protecting P&L > price precision
```

---

## Project Structure

```
nifty_scalper_v2/
├── main.py
├── requirements.txt
├── config/settings.py          ← all parameters
├── core/
│   ├── models.py               ← Quote, Position, Signal data classes
│   ├── tick_store.py           ← rolling per-symbol tick buffer
│   ├── data_feed.py            ← Fyers WebSocket → Quote objects
│   ├── option_chain.py         ← fetch & filter strikes
│   ├── auth.py                 ← Fyers OAuth
│   └── algo_engine.py          ← master orchestrator
├── strategy/
│   └── microstructure_engine.py ← 4 signal evaluators
├── execution/
│   ├── fast_executor.py        ← aggressive limit + IOC
│   └── position_manager.py     ← SL/target/trailing SL
├── learning/
│   └── pattern_learner.py      ← adaptive weight table
├── data/
│   └── pattern_weights.json    ← persisted learning (auto-created)
└── logs/
    ├── algo.log
    ├── trades.csv
    └── ws.log
```

---

## Setup

```bash
# 1. Install
pip install -r requirements.txt

# 2. Add credentials in config/settings.py
FYERS_APP_ID     = "YOUR_APP_ID"
FYERS_SECRET_KEY = "YOUR_SECRET_KEY"

# 3. Paper trade (default)
python main.py

# 4. Go live when ready
# In config/settings.py: PAPER_TRADE = False
python main.py  # will ask for YES confirmation
```

---

## Key Parameters to Tune

| Parameter | Default | Tune When |
|---|---|---|
| `SPREAD_COMPRESSION_THRESH` | 0.30 | Getting too many/few signals |
| `OFI_BUY_THRESH` | 1.40 | Adjust for market regimes |
| `TICK_BUY_THRESH` | 0.62 | Raise in choppy sessions |
| `MIN_MICROSTRUCTURE_SCORE` | 2 | Set 3 for highest quality only |
| `LEARNING_DECAY` | 0.92 | Lower = forget old patterns faster |
| `LEARNING_THRESHOLD` | 0.55 | Raise to 0.60 after 2+ weeks |
| `_COOLDOWN_SEC` | 30 | Prevents re-entry on same symbol |
| `FILL_TIMEOUT_MS` | 200 | Reduce on fast execution days |

---

## Risk Warnings

- Options scalping requires **sub-second execution** — run on a fast, wired connection near NSE servers (Mumbai preferred)
- Slippage can eat into 2pt targets — **track actual fill vs signal price** in trades.csv
- The pattern learner needs **real data** — don't expect it to be useful for the first 2-3 days
- Always start with `PAPER_TRADE = True` and monitor for at least a week
- Daily loss kill-switch (`MAX_DAILY_LOSS = ₹5000`) is your safety net — don't raise it early
