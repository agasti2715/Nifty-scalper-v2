# ═══════════════════════════════════════════════════════════════
#  learning/pattern_learner.py  –  Adaptive weight table
# ═══════════════════════════════════════════════════════════════
"""
Learns which signal patterns actually work using exponentially
weighted win-rate estimation.

Every closed trade updates the pattern table:
  pattern_key → {weighted_wins, weighted_total}

Confidence = weighted_wins / weighted_total

Recent trades count exponentially more than old ones via LEARNING_DECAY.

The table persists to JSON so it improves across sessions.
Day 1: random-ish (not enough data) → falls back to raw score
Day 5: starting to filter bad patterns
Day 20: confident differentiation by time-of-day, spread level, option type

Thread-safe: single RLock guards the table.
"""

import json
import os
import threading
import logging
import time
from dataclasses import dataclass, field, asdict
from typing import Optional

from config.settings import (
    LEARNING_DECAY, LEARNING_MIN_SAMPLES,
    LEARNING_THRESHOLD, PATTERN_DB_FILE,
)

log = logging.getLogger(__name__)


@dataclass
class PatternStats:
    weighted_wins:  float = 0.0
    weighted_total: float = 0.0
    trade_count:    int   = 0
    last_updated:   float = field(default_factory=time.time)

    @property
    def win_rate(self) -> float:
        if self.weighted_total < 1e-9:
            return 0.0
        return self.weighted_wins / self.weighted_total

    @property
    def is_reliable(self) -> bool:
        return self.trade_count >= LEARNING_MIN_SAMPLES


class PatternLearner:

    def __init__(self):
        self._lock:  threading.RLock = threading.RLock()
        self._table: dict[str, PatternStats] = {}
        self._load()

    # ── Query ─────────────────────────────────────────────────

    def get_confidence(self, pattern_key: str) -> float:
        """
        Returns win-rate for this pattern (0.0 - 1.0).
        Returns 0.5 (neutral) if not enough samples yet.
        """
        with self._lock:
            stats = self._table.get(pattern_key)
            if stats is None or not stats.is_reliable:
                return 0.5   # unknown → neutral confidence
            return stats.win_rate

    def is_approved(self, pattern_key: str) -> bool:
        """
        True if:
          - Not enough history yet (give benefit of doubt), OR
          - Win rate ≥ LEARNING_THRESHOLD
        """
        with self._lock:
            stats = self._table.get(pattern_key)
            if stats is None or not stats.is_reliable:
                return True    # insufficient data → allow (learn from it)
            return stats.win_rate >= LEARNING_THRESHOLD

    def describe(self, pattern_key: str) -> str:
        with self._lock:
            stats = self._table.get(pattern_key)
            if not stats:
                return f"{pattern_key} → no data"
            return (
                f"{pattern_key} → "
                f"WR={stats.win_rate*100:.1f}% "
                f"n={stats.trade_count} "
                f"{'✅' if stats.win_rate >= LEARNING_THRESHOLD else '❌'}"
            )

    def all_patterns(self) -> dict[str, PatternStats]:
        with self._lock:
            return dict(self._table)

    # ── Update ────────────────────────────────────────────────

    def record_trade(self, pattern_key: str, won: bool):
        """
        Call after every trade closes.
        Applies exponential decay to existing weights before adding new outcome.
        """
        with self._lock:
            if pattern_key not in self._table:
                self._table[pattern_key] = PatternStats()

            stats = self._table[pattern_key]

            # Decay existing weight
            stats.weighted_wins  *= LEARNING_DECAY
            stats.weighted_total *= LEARNING_DECAY

            # Add new observation (weight = 1.0 for newest trade)
            stats.weighted_wins  += 1.0 if won else 0.0
            stats.weighted_total += 1.0
            stats.trade_count    += 1
            stats.last_updated    = time.time()

            log.info(
                f"[LEARN] {pattern_key} | "
                f"{'WIN' if won else 'LOSS'} | "
                f"New WR={stats.win_rate*100:.1f}% "
                f"(n={stats.trade_count})"
            )

        self._save()

    # ── Persistence ───────────────────────────────────────────

    def _save(self):
        try:
            os.makedirs(os.path.dirname(PATTERN_DB_FILE), exist_ok=True)
            with self._lock:
                payload = {
                    k: asdict(v) for k, v in self._table.items()
                }
            with open(PATTERN_DB_FILE, "w") as f:
                json.dump(payload, f, indent=2)
        except Exception as e:
            log.warning(f"Pattern save error: {e}")

    def _load(self):
        if not os.path.exists(PATTERN_DB_FILE):
            log.info("No pattern DB found – starting fresh.")
            return
        try:
            with open(PATTERN_DB_FILE) as f:
                raw = json.load(f)
            with self._lock:
                for k, v in raw.items():
                    self._table[k] = PatternStats(**v)
            total = sum(s.trade_count for s in self._table.values())
            log.info(
                f"Pattern DB loaded: {len(self._table)} patterns, "
                f"{total} total historical trades."
            )
            # Print top patterns
            for k, s in sorted(
                self._table.items(),
                key=lambda x: x[1].win_rate, reverse=True
            )[:5]:
                log.info(f"  {self.describe(k)}")
        except Exception as e:
            log.warning(f"Pattern load error: {e} – starting fresh.")

    def print_report(self):
        """Print all patterns sorted by win-rate."""
        print("\n══ Pattern Learner Report ══════════════════════")
        with self._lock:
            items = sorted(
                self._table.items(),
                key=lambda x: x[1].win_rate, reverse=True
            )
        if not items:
            print("  No patterns recorded yet.")
            return
        for k, s in items:
            bar = "█" * int(s.win_rate * 20)
            print(
                f"  {k:<40} "
                f"WR={s.win_rate*100:5.1f}% |{bar:<20}| "
                f"n={s.trade_count:4d}"
            )
        print("═" * 50)
