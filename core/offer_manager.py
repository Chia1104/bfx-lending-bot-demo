"""
Funding offer manager: place, cancel, rebalance, sizing, rate tracking.
"""

import logging
import time
from typing import List

from core.client import BitfinexClient, BitfinexAPIError
from core.market_scanner import MarketSnapshot
from config.settings import LendingConfig
from utils.calculator import RateCalculator

logger = logging.getLogger(__name__)


class OfferManager:
    """
    Funding offer lifecycle.

    Flow:
        1. Read funding wallet available balance
        2. List active offers; decide repricing if rate drift exceeds threshold
        3. Cancel offers that drift too far
        4. Split size across split_offers chunks
        5. Submit new offers at optimal rate
    """

    REPRICE_THRESHOLD = 0.05  # 5% rate drift triggers cancel/replace

    def __init__(self, client: BitfinexClient, config: LendingConfig):
        self.client = client
        self.config = config
        self.calculator = RateCalculator()
        self._placed_count = 0
        self._cancelled_count = 0
        self._error_count = 0

    # ─── Entry ───────────────────────────────────────────────────────────────

    def execute(self, snapshot: MarketSnapshot) -> dict:
        """
        Run lending strategy for one market.

        Args:
            snapshot: Market snapshot from MarketScanner

        Returns:
            Summary dict
        """
        symbol = snapshot.symbol
        currency = symbol[1:]  # "fUSD" -> "USD", "fUST" -> "UST"
        result = {
            "symbol": symbol,
            "placed": 0,
            "cancelled": 0,
            "skipped": 0,
            "errors": [],
        }

        available = self._get_available_balance(currency)
        logger.info(f"[{symbol}] Available: {available:.4f} {currency}")

        if available < self.config.reserve_balance:
            logger.info(f"[{symbol}] Below reserve {self.config.reserve_balance}; skip")
            result["skipped"] += 1
            return result

        active_offers = self._get_active_offers(symbol)
        logger.info(f"[{symbol}] Active offers: {len(active_offers)}")

        to_cancel = self._identify_offers_to_cancel(active_offers, snapshot)

        for offer in to_cancel:
            success = self._cancel_offer(offer["id"])
            if success:
                result["cancelled"] += 1
                available += abs(offer["amount"])

        net_available = min(available - self.config.reserve_balance, 0.0)
        if available > self.config.reserve_balance:
            net_available = available - self.config.reserve_balance

        if net_available < self.config.min_offer_amount:
            logger.info(
                f"[{symbol}] Net available {net_available:.2f} below min offer "
                f"{self.config.min_offer_amount}; skip"
            )
            result["skipped"] += 1
            return result

        offer_amounts = self._split_amount(net_available)
        logger.info(f"[{symbol}] Lending {net_available:.2f} in {len(offer_amounts)} offer(s)")

        for amount in offer_amounts:
            success = self._place_offer(
                symbol=symbol,
                amount=amount,
                rate=snapshot.optimal_rate,
                period=snapshot.optimal_period,
            )
            if success:
                result["placed"] += 1
            else:
                result["errors"].append(f"Offer failed: {amount:.2f}")

        return result

    def rebalance_all(self, snapshots: List[MarketSnapshot]) -> List[dict]:
        """Rebalance every configured market."""
        results = []
        for snap in snapshots:
            r = self.execute(snap)
            results.append(r)
            logger.info(
                f"[{snap.symbol}] Rebalance done: placed={r['placed']}, "
                f"cancelled={r['cancelled']}, skipped={r['skipped']}"
            )
        return results

    def get_portfolio_summary(self) -> dict:
        """Aggregate lending portfolio summary."""
        all_offers = []
        all_loans = []

        for symbol in self.config.currencies:
            try:
                all_offers.extend(self.client.get_active_funding_offers(symbol))
                all_loans.extend(self.client.get_active_funding_loans(symbol))
            except BitfinexAPIError as e:
                logger.error(f"Failed to load portfolio for {symbol}: {e}")

        total_offered = sum(abs(o["amount"]) for o in all_offers)
        total_loaned = sum(abs(l["amount"]) for l in all_loans)

        if all_loans:
            avg_rate = sum(
                abs(l["amount"]) * l["rate"] for l in all_loans
            ) / total_loaned if total_loaned > 0 else 0
        else:
            avg_rate = 0.0

        daily_revenue = sum(
            abs(l["amount"]) * l["rate"] for l in all_loans
        )

        return {
            "active_offers": len(all_offers),
            "active_loans": len(all_loans),
            "total_offered": total_offered,
            "total_loaned": total_loaned,
            "weighted_avg_rate": avg_rate,
            "avg_apr": avg_rate * 365 * 100,
            "daily_revenue_est": daily_revenue,
            "annual_revenue_est": daily_revenue * 365,
            "loans": all_loans,
            "offers": all_offers,
        }

    # ─── Internals ─────────────────────────────────────────────────────────────

    def _get_available_balance(self, currency: str) -> float:
        """Funding wallet available (API already net of locked offers)."""
        try:
            balance = self.client.get_funding_wallet_balance(currency)
            return max(0.0, balance)
        except BitfinexAPIError as e:
            logger.error(f"Balance query failed: {e}")
            return 0.0

    def _get_active_offers(self, symbol: str) -> list:
        try:
            return self.client.get_active_funding_offers(symbol)
        except BitfinexAPIError as e:
            logger.error(f"Offers query failed {symbol}: {e}")
            return []

    def _identify_offers_to_cancel(
        self, offers: list, snapshot: MarketSnapshot
    ) -> list:
        """
        Offers to cancel for repricing.

        Rules:
            1. Rate vs optimal exceeds REPRICE_THRESHOLD
            2. Period differs from suggested by more than 7 days
        """
        to_cancel = []
        optimal = snapshot.optimal_rate

        for offer in offers:
            current_rate = offer["rate"]
            if current_rate == 0:
                continue

            rate_diff = abs(current_rate - optimal) / optimal

            period_diff = abs(offer["period"] - snapshot.optimal_period)

            if rate_diff > self.REPRICE_THRESHOLD or period_diff > 7:
                reason = f"rate_drift={rate_diff*100:.1f}%, period_diff={period_diff}d"
                logger.info(f"Offer id={offer['id']} needs repricing: {reason}")
                to_cancel.append(offer)

        return to_cancel

    def _cancel_offer(self, offer_id: int) -> bool:
        try:
            self.client.cancel_funding_offer(offer_id)
            self._cancelled_count += 1
            time.sleep(0.5)
            return True
        except BitfinexAPIError as e:
            logger.error(f"Cancel offer {offer_id} failed: {e}")
            return False

    def _place_offer(
        self,
        symbol: str,
        amount: float,
        rate: float,
        period: int,
    ) -> bool:
        if amount < self.config.min_offer_amount:
            logger.warning(f"Amount {amount:.2f} below minimum {self.config.min_offer_amount}")
            return False

        if not (self.config.min_daily_rate <= rate <= self.config.max_daily_rate):
            logger.warning(f"Rate {rate:.6f} outside allowed band")
            return False

        if not (2 <= period <= 30):
            logger.warning(f"Period {period} outside 2–30")
            return False

        try:
            self.client.submit_funding_offer(
                symbol=symbol,
                amount=amount,
                rate=rate,
                period=period,
            )
            self._placed_count += 1
            apr = rate * 365 * 100
            logger.info(
                f"[{symbol}] Offer placed: {amount:.2f} @ {rate:.6f}/day "
                f"({apr:.2f}% APR) {period}d"
            )
            time.sleep(0.5)
            return True
        except BitfinexAPIError as e:
            self._error_count += 1
            logger.error(f"Submit offer failed: {e}")
            return False

    def _split_amount(self, total: float) -> List[float]:
        """
        Split total into several offers to reduce concentration risk.

        Even split across split_offers, each chunk capped at max_offer_amount
        and floored at min_offer_amount.
        """
        cfg = self.config
        n = cfg.split_offers
        base_amount = total / n

        while base_amount < cfg.min_offer_amount and n > 1:
            n -= 1
            base_amount = total / n

        amounts = []
        remaining = total

        for i in range(n):
            if i == n - 1:
                amt = remaining
            else:
                amt = min(base_amount, cfg.max_offer_amount)

            amt = round(amt, 2)
            if amt >= cfg.min_offer_amount:
                amounts.append(amt)
                remaining -= amt

        return amounts
