"""
Lending engine main loop.
Wires: market scan -> price feed -> offer management -> error recovery.
"""

import logging
import signal
import time
from datetime import datetime, timedelta
from typing import Optional

from core.client import BitfinexClient, BitfinexAPIError
from core.market_scanner import MarketScanner
from core.offer_manager import OfferManager
from core.price_feed import create_price_feed
from utils.notifier import create_notifier
from utils.calculator import RateCalculator
from config.settings import LendingConfig

logger = logging.getLogger(__name__)


class LendingEngine:
    """
    Lending engine.

    Main loop:
        while running:
            1. Check platform status
            2. Scan all funding markets
            3. Rebalance offers
            4. Log portfolio summary
            5. Sleep until next cycle

    Errors:
        - API: exponential backoff; pause after threshold
        - Network: reconnect (client / price feed)
        - Low balance: skip cycle, retry next
        - Unknown: log, pause, notify
    """

    def __init__(self, config: LendingConfig):
        self.config = config
        self.client = BitfinexClient(
            api_key=config.api_key,
            api_secret=config.api_secret,
            timeout=config.request_timeout_seconds,
        )
        self.scanner = MarketScanner(self.client, config)
        self.manager = OfferManager(self.client, config)
        self.notifier = create_notifier(config)
        self.calculator = RateCalculator()

        self._running = False
        self._consecutive_errors = 0
        self._last_rebalance: Optional[datetime] = None
        self._cycle_count = 0
        self._start_time: Optional[datetime] = None

        # Live tickers (background)
        self._price_feed = create_price_feed(
            self.client,
            config.currencies,
            use_websocket=True,
        )

        signal.signal(signal.SIGINT, self._handle_shutdown)
        signal.signal(signal.SIGTERM, self._handle_shutdown)

    def start(self):
        """Start the lending engine."""
        logger.info("=" * 60)
        logger.info("Bitfinex lending bot starting")
        logger.info(f"Symbols: {', '.join(self.config.currencies)}")
        logger.info(f"Scan interval: {self.config.scan_interval_seconds}s")
        logger.info(f"Min daily rate: {self.config.min_daily_rate:.6f} ({self.config.min_daily_rate*365*100:.2f}% APR)")
        logger.info("=" * 60)

        if not self._validate_connection():
            logger.error("API connection failed; check API key and secret")
            return

        self._price_feed.start()

        self._running = True
        self._start_time = datetime.now()

        self._main_loop()

    def stop(self):
        """Graceful shutdown."""
        logger.info("Shutting down lending engine...")
        self._running = False
        self._price_feed.stop()

        self._print_session_summary()

    # ─── Main loop ─────────────────────────────────────────────────────────────

    def _main_loop(self):
        while self._running:
            cycle_start = time.monotonic()
            self._cycle_count += 1

            logger.info(f"\n{'─'*50}")
            logger.info(f"Cycle {self._cycle_count} | {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

            try:
                self._run_cycle()
                self._consecutive_errors = 0

            except BitfinexAPIError as e:
                self._handle_api_error(e)

            except Exception as e:
                self._handle_unexpected_error(e)

            elapsed = time.monotonic() - cycle_start
            wait_time = max(0, self.config.scan_interval_seconds - elapsed)

            if self._running:
                logger.debug(f"Cycle took {elapsed:.1f}s, sleeping {wait_time:.1f}s")
                time.sleep(wait_time)

    def _run_cycle(self):
        """One scan cycle."""
        status = self.client.get_platform_status()
        if status != 1:
            logger.warning("Bitfinex platform in maintenance; skipping cycle")
            return

        snapshots = self.scanner.scan_all()
        if not snapshots:
            logger.warning("Market scan returned no results")
            return

        self._log_market_summary(snapshots)

        should_rebalance = self._should_rebalance()

        if should_rebalance:
            logger.info("Rebalancing offers...")
            results = self.manager.rebalance_all(snapshots)
            self._last_rebalance = datetime.now()
            self._log_rebalance_results(results)
        else:
            next_rebalance = self._last_rebalance + timedelta(
                seconds=self.config.rebalance_interval_seconds
            ) if self._last_rebalance else datetime.now()
            logger.info(f"Offers OK; next rebalance ~ {next_rebalance.strftime('%H:%M:%S')}")

        if self._cycle_count % (3600 // self.config.scan_interval_seconds) == 0:
            self._log_portfolio_summary()

    # ─── Market scan ───────────────────────────────────────────────────────────

    def _log_market_summary(self, snapshots):
        logger.info("\n[Market snapshot]")
        for snap in snapshots:
            logger.info(
                f"  {snap.symbol}: "
                f"FRR={snap.frr*365*100:.2f}% APR  "
                f"best={snap.optimal_rate*365*100:.2f}% APR  "
                f"period={snap.optimal_period}d  "
                f"pressure={snap.market_pressure}  "
                f"vol={snap.volume_24h:,.0f}"
            )

    def _log_rebalance_results(self, results):
        total_placed = sum(r["placed"] for r in results)
        total_cancelled = sum(r["cancelled"] for r in results)
        logger.info(f"[Rebalance] placed {total_placed}, cancelled {total_cancelled}")

    def _log_portfolio_summary(self):
        try:
            summary = self.manager.get_portfolio_summary()
            logger.info("\n[Portfolio summary]")
            logger.info(f"  Active loans: {summary['active_loans']} ({summary['total_loaned']:.2f} loaned)")
            logger.info(f"  Active offers: {summary['active_offers']} ({summary['total_offered']:.2f} pending)")
            logger.info(f"  Weighted avg APR: {summary['avg_apr']:.2f}%")
            logger.info(f"  Est. daily revenue: {summary['daily_revenue_est']:.4f}")
            logger.info(f"  Est. annual revenue: {summary['annual_revenue_est']:.2f}")
            self.notifier.notify_summary(summary)
        except Exception as e:
            logger.error(f"Failed to fetch portfolio summary: {e}")

    # ─── Rebalance gate ───────────────────────────────────────────────────────

    def _should_rebalance(self) -> bool:
        """Whether to run rebalance this cycle."""
        if self._last_rebalance is None:
            return True
        elapsed = (datetime.now() - self._last_rebalance).total_seconds()
        return elapsed >= self.config.rebalance_interval_seconds

    # ─── Errors ───────────────────────────────────────────────────────────────

    def _handle_api_error(self, error: BitfinexAPIError):
        self._consecutive_errors += 1
        logger.error(
            f"API error ({self._consecutive_errors} consecutive): {error}"
        )

        if self._consecutive_errors >= self.config.max_consecutive_errors:
            logger.critical(
                f"{self._consecutive_errors} consecutive API errors — "
                f"pausing {self.config.error_pause_seconds}s"
            )
            self.notifier.notify_error(
                f"{self._consecutive_errors} consecutive API errors, pausing {self.config.error_pause_seconds}s\n{error}"
            )
            time.sleep(self.config.error_pause_seconds)
            self._consecutive_errors = 0
        else:
            wait = min(60 * (2 ** (self._consecutive_errors - 1)), 300)
            logger.info(f"Backoff sleep {wait}s")
            time.sleep(wait)

    def _handle_unexpected_error(self, error: Exception):
        self._consecutive_errors += 1
        logger.exception(f"Unexpected error: {error}")
        self.notifier.notify_error(f"Unexpected error: {type(error).__name__}: {error}")

        if self._consecutive_errors >= self.config.max_consecutive_errors:
            logger.critical("Too many errors; stopping engine")
            self._running = False

    # ─── Helpers ───────────────────────────────────────────────────────────────

    def _validate_connection(self) -> bool:
        """Verify API connectivity and key permissions."""
        try:
            status = self.client.get_platform_status()
            logger.info(f"Platform: {'operational' if status == 1 else 'maintenance'}")

            wallets = self.client.get_wallets()
            funding_wallets = [w for w in wallets if w["type"] == "funding"]
            logger.info(f"Funding wallets: {len(funding_wallets)}")
            for w in funding_wallets:
                logger.info(f"  {w['currency']}: balance={w['balance']:.4f}, available={w['available']:.4f}")

            return True
        except BitfinexAPIError as e:
            logger.error(f"API validation failed: {e}")
            return False
        except Exception as e:
            logger.error(f"Connection test failed: {e}")
            return False

    def _handle_shutdown(self, signum, frame):
        logger.info(f"\nShutdown signal received (signal={signum})")
        self.stop()

    def _print_session_summary(self):
        if not self._start_time:
            return
        duration = datetime.now() - self._start_time
        logger.info("\n" + "=" * 60)
        logger.info("Session summary")
        logger.info(f"  Uptime: {duration}")
        logger.info(f"  Cycles: {self._cycle_count}")
        logger.info(f"  Offers placed: {self.manager._placed_count}")
        logger.info(f"  Offers cancelled: {self.manager._cancelled_count}")
        logger.info(f"  Errors: {self.manager._error_count}")
        logger.info("=" * 60)
