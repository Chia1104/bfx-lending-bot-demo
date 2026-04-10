"""
Bitfinex lending bot configuration.
All tunables live here; no need to touch business logic for normal adjustments.
"""

import os
from dataclasses import dataclass, field
from typing import List


@dataclass
class LendingConfig:
    # ── API auth ──────────────────────────────────────────────
    api_key: str = field(default_factory=lambda: os.getenv("BFX_API_KEY", ""))
    api_secret: str = field(default_factory=lambda: os.getenv("BFX_API_SECRET", ""))

    # ── Lending symbols ───────────────────────────────────────
    # e.g. fUSD, fUST (Tether), fBTC, fETH
    currencies: List[str] = field(default_factory=lambda: ["fUSD", "fUST"])

    # ── Rate strategy ─────────────────────────────────────────
    # Min daily rate (do not lend below): 1% APR ≈ 0.0001 / day
    min_daily_rate: float = 0.0001          # 0.01% / day ≈ 3.65% APR
    # Premium over FRR (0.05 = FRR + 5%)
    frr_premium_ratio: float = 0.05
    # Max daily rate cap (safety)
    max_daily_rate: float = 0.005           # 0.5% / day ≈ 182% APR
    # Allow Flash Return Rate (FRR) dynamic adjustment
    use_frr: bool = False

    # ── Lending period ────────────────────────────────────────
    min_period_days: int = 2                # Bitfinex minimum 2 days
    max_period_days: int = 30               # Max 30 days (long only when rate high)
    # Only use max period when rate above this (avoid locking at low rates)
    long_period_rate_threshold: float = 0.0003   # > 0.03%/day for long tenor

    # ── Capital management ────────────────────────────────────
    min_offer_amount: float = 150.0         # Min per-offer size (USD)
    max_offer_amount: float = 5000.0        # Max per offer (split to reduce concentration)
    reserve_balance: float = 50.0           # Keep unlent (avoid zero balance)
    split_offers: int = 3                   # Split balance into N offers

    # ── Scan cadence ──────────────────────────────────────────
    scan_interval_seconds: int = 60         # Market scan every 60s
    rebalance_interval_seconds: int = 300   # Re-evaluate active offers every 5 min

    # ── Order book depth ──────────────────────────────────────
    orderbook_depth: int = 25               # Top N book levels for metrics

    # ── Risk controls ───────────────────────────────────────────
    max_consecutive_errors: int = 5         # Pause after this many API errors
    error_pause_seconds: int = 300          # Pause duration (seconds)
    request_timeout_seconds: int = 15       # Per-request HTTP timeout

    # ── Logging ───────────────────────────────────────────────
    log_level: str = "INFO"
    log_file: str = "logs/lending_bot.log"
    log_rotation_mb: int = 10
    log_backup_count: int = 5

    # ── Notifications (optional) ──────────────────────────────
    telegram_bot_token: str = field(
        default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", "")
    )
    telegram_chat_id: str = field(
        default_factory=lambda: os.getenv("TELEGRAM_CHAT_ID", "")
    )


config = LendingConfig()
