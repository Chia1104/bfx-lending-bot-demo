"""
Rate helpers: APR / APY / daily payout / weighted averages.
"""

from typing import Optional


class RateCalculator:
    """Funding rate calculations."""

    @staticmethod
    def daily_to_apr(daily_rate: float) -> float:
        """Daily rate -> APR (simple, no compounding)."""
        return daily_rate * 365

    @staticmethod
    def apr_to_daily(apr: float) -> float:
        """APR -> daily rate."""
        return apr / 365

    @staticmethod
    def daily_to_apy(daily_rate: float) -> float:
        """Daily rate -> APY (daily compounding)."""
        return (1 + daily_rate) ** 365 - 1

    @staticmethod
    def expected_payout(amount: float, rate: float, period: int) -> float:
        """
        Gross interest for one loan (before fees).

        Args:
            amount: Loan size
            rate: Daily rate
            period: Days
        """
        return amount * rate * period

    @staticmethod
    def net_payout(amount: float, rate: float, period: int, fee_rate: float = 0.15) -> float:
        """
        Net interest after Bitfinex fee (default 15% of lending income).
        """
        gross = RateCalculator.expected_payout(amount, rate, period)
        return gross * (1 - fee_rate)

    @staticmethod
    def annualized_yield(
        total_earned: float,
        total_deployed: float,
        days_elapsed: float,
    ) -> Optional[float]:
        """
        Realized annualized yield (%).

        Args:
            total_earned: Cumulative interest
            total_deployed: Average deployed capital
            days_elapsed: Elapsed days
        """
        if total_deployed == 0 or days_elapsed == 0:
            return None
        daily = total_earned / total_deployed / days_elapsed
        return daily * 365 * 100

    @staticmethod
    def format_rate(rate: float, as_apr: bool = True) -> str:
        """Human-readable rate string."""
        if as_apr:
            apr = rate * 365 * 100
            return f"{rate:.6f}/day ({apr:.2f}% APR)"
        return f"{rate:.6f}/day"

    @staticmethod
    def portfolio_weighted_rate(loans: list) -> float:
        """
        Portfolio-weighted average daily rate.

        Args:
            loans: [{"amount": float, "rate": float}, ...]
        """
        total_amount = sum(abs(l["amount"]) for l in loans)
        if total_amount == 0:
            return 0.0
        weighted = sum(abs(l["amount"]) * l["rate"] for l in loans)
        return weighted / total_amount
