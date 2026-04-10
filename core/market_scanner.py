"""
Funding market scanner: order book, optimal lend rate, opportunity signals.
"""

import logging
import statistics
from dataclasses import dataclass
from typing import List, Optional

from core.client import BitfinexClient
from config.settings import LendingConfig

logger = logging.getLogger(__name__)


@dataclass
class MarketSnapshot:
    """Single-market funding snapshot."""
    symbol: str
    frr: float
    frr_apr: float
    bid: float
    bid_period: int
    ask: float
    ask_period: int
    volume_24h: float
    spread: float
    lend_depth: float
    borrow_depth: float
    optimal_rate: float
    optimal_period: int
    market_pressure: str
    top_lend_orders: List[dict]


class MarketScanner:
    """
    Funding market analysis.

    Steps:
        1. Load book; split lend (amount > 0) vs borrow (amount < 0)
        2. Weighted average rate and depth
        3. Optimal lend rate from FRR premium, ask, borrow weighting
        4. Pick period from rate + pressure (avoid long lock at low rates)
    """

    def __init__(self, client: BitfinexClient, config: LendingConfig):
        self.client = client
        self.config = config

    def scan(self, symbol: str) -> Optional[MarketSnapshot]:
        """
        Scan one funding symbol.

        Args:
            symbol: e.g. "fUSD"
        """
        try:
            ticker = self.client.get_ticker(symbol)
            book = self.client.get_funding_book(symbol, precision="P0", limit=self.config.orderbook_depth)
        except Exception as e:
            logger.error(f"Scan failed for {symbol}: {e}")
            return None

        lend_orders = [o for o in book if o["side"] == "lend"]
        borrow_orders = [o for o in book if o["side"] == "borrow"]

        lend_depth = sum(o["amount"] for o in lend_orders)
        borrow_depth = abs(sum(o["amount"] for o in borrow_orders))

        frr = ticker["frr"]
        ask = ticker["ask"]
        bid = ticker["bid"]

        weighted_borrow_rate = self._weighted_avg_rate(borrow_orders)

        optimal_rate = self._calculate_optimal_rate(frr, ask, bid, weighted_borrow_rate)

        pressure = self._assess_market_pressure(lend_depth, borrow_depth, ask, bid)

        optimal_period = self._select_period(optimal_rate, pressure)

        snapshot = MarketSnapshot(
            symbol=symbol,
            frr=frr,
            frr_apr=frr * 365 * 100,
            bid=bid,
            bid_period=ticker["bid_period"],
            ask=ask,
            ask_period=ticker["ask_period"],
            volume_24h=ticker["volume"],
            spread=ask - bid,
            lend_depth=lend_depth,
            borrow_depth=borrow_depth,
            optimal_rate=optimal_rate,
            optimal_period=optimal_period,
            market_pressure=pressure,
            top_lend_orders=lend_orders[:5],
        )

        logger.info(
            f"[{symbol}] FRR={frr:.6f} ({frr*365*100:.2f}% APR) "
            f"best={optimal_rate:.6f} ({optimal_rate*365*100:.2f}% APR) "
            f"period={optimal_period}d | pressure={pressure}"
        )

        return snapshot

    def scan_all(self) -> List[MarketSnapshot]:
        """Scan all configured symbols."""
        results = []
        for symbol in self.config.currencies:
            snap = self.scan(symbol)
            if snap:
                results.append(snap)
        return results

    def _weighted_avg_rate(self, orders: List[dict]) -> float:
        """Amount-weighted average rate."""
        if not orders:
            return 0.0
        total_amount = sum(abs(o["amount"]) for o in orders)
        if total_amount == 0:
            return 0.0
        weighted = sum(o["rate"] * abs(o["amount"]) for o in orders)
        return weighted / total_amount

    def _calculate_optimal_rate(
        self,
        frr: float,
        ask: float,
        bid: float,
        weighted_borrow_rate: float,
    ) -> float:
        """
        Optimal lend daily rate.

        Candidates:
            FRR * (1 + frr_premium_ratio)
            ask * 0.9995 (slightly inside best lend for fills)
            weighted_borrow_rate * 0.998
        Median of candidates, then clamp to [min_daily_rate, max_daily_rate].
        """
        cfg = self.config

        candidates = []

        if frr > 0:
            frr_based = frr * (1 + cfg.frr_premium_ratio)
            candidates.append(frr_based)

        if ask > 0:
            ask_based = ask * 0.9995
            candidates.append(ask_based)

        if weighted_borrow_rate > 0:
            borrow_based = weighted_borrow_rate * 0.998
            candidates.append(borrow_based)

        if not candidates:
            return cfg.min_daily_rate

        optimal = statistics.median(candidates)

        optimal = max(optimal, cfg.min_daily_rate)
        optimal = min(optimal, cfg.max_daily_rate)

        return round(optimal, 8)

    def _assess_market_pressure(
        self, lend_depth: float, borrow_depth: float, ask: float, bid: float
    ) -> str:
        """
        Supply/demand pressure label.

        Returns:
            "tight"  — borrow demand vs lend supply; rates may rise
            "normal" — balanced
            "loose"  — excess lend supply; downward pressure on rates
        """
        if borrow_depth == 0:
            return "loose"

        ratio = lend_depth / borrow_depth
        spread_pct = (ask - bid) / bid if bid > 0 else 0

        if ratio < 0.8 and spread_pct > 0.01:
            return "tight"
        elif ratio > 1.5 or spread_pct < 0.001:
            return "loose"
        else:
            return "normal"

    def _select_period(self, rate: float, pressure: str) -> int:
        """
        Lending period from rate and pressure.

        High rate + tight → short (2–7d) for flexibility.
        Mid rate → medium.
        Low rate + loose → minimum days to unlock sooner.
        """
        cfg = self.config

        if rate < cfg.min_daily_rate * 1.5:
            return cfg.min_period_days

        if rate >= cfg.long_period_rate_threshold:
            if pressure == "tight":
                return min(7, cfg.max_period_days)
            elif pressure == "normal":
                return min(15, cfg.max_period_days)
            else:
                return cfg.max_period_days

        if pressure == "tight":
            return min(5, cfg.max_period_days)
        elif pressure == "loose":
            return cfg.min_period_days
        else:
            return min(7, cfg.max_period_days)
