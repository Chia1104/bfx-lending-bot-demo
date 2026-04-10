#!/usr/bin/env python3
"""
Bitfinex lending bot — main entrypoint

Usage:
    python main.py                    # Start automated lending
    python main.py --dry-run          # Dry run (scan only, no orders)
    python main.py --summary          # Print portfolio summary and exit
    python main.py --cancel-all       # Cancel all offers
    python main.py --scan fUSD        # Scan a single market
"""

import argparse
import sys

from config.settings import LendingConfig
from utils.logger import setup_logger


def main():
    parser = argparse.ArgumentParser(
        description="Bitfinex cryptocurrency lending bot",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--dry-run", action="store_true", help="Dry run: scan markets only, submit no offers")
    parser.add_argument("--summary", action="store_true", help="Print portfolio summary and exit")
    parser.add_argument("--cancel-all", action="store_true", help="Cancel all offers and exit")
    parser.add_argument("--scan", metavar="SYMBOL", help="Scan one market and exit (e.g. fUSD)")
    parser.add_argument("--config", metavar="FILE", help="Path to JSON config file")
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])

    args = parser.parse_args()

    # Init config
    config = LendingConfig()
    config.log_level = args.log_level

    # Logging
    setup_logger(config)

    import logging
    logger = logging.getLogger(__name__)

    # ── Dry run ──────────────────────────────────────────────
    if args.dry_run:
        logger.info("=== Dry run (no offers will be submitted) ===")
        from core.client import BitfinexClient
        from core.market_scanner import MarketScanner

        client = BitfinexClient(config.api_key, config.api_secret)
        scanner = MarketScanner(client, config)
        snapshots = scanner.scan_all()

        print("\n" + "=" * 70)
        print(f"{'Symbol':<8} {'FRR APR':>10} {'Best APR':>14} {'Period':>8} {'Pressure':>8} {'Volume':>12}")
        print("-" * 70)
        for snap in snapshots:
            print(
                f"{snap.symbol:<8} "
                f"{snap.frr_apr:>9.2f}%  "
                f"{snap.optimal_rate*365*100:>13.2f}%  "
                f"{snap.optimal_period:>7}d  "
                f"{snap.market_pressure:>8}  "
                f"{snap.volume_24h:>12,.0f}"
            )
        print("=" * 70)
        return

    # ── Single-market scan ────────────────────────────────────
    if args.scan:
        from core.client import BitfinexClient
        from core.market_scanner import MarketScanner

        client = BitfinexClient(config.api_key, config.api_secret)
        scanner = MarketScanner(client, config)
        snap = scanner.scan(args.scan)

        if not snap:
            logger.error(f"Scan failed for {args.scan}")
            sys.exit(1)

        print(f"\n{'='*50}")
        print(f"  Market: {snap.symbol}")
        print(f"{'='*50}")
        print(f"  FRR:          {snap.frr:.6f}/day ({snap.frr_apr:.2f}% APR)")
        print(f"  Ask:          {snap.ask:.6f}/day ({snap.ask*365*100:.2f}% APR)")
        print(f"  Bid:          {snap.bid:.6f}/day ({snap.bid*365*100:.2f}% APR)")
        print(f"  Best rate:    {snap.optimal_rate:.6f}/day ({snap.optimal_rate*365*100:.2f}% APR)")
        print(f"  Suggested period: {snap.optimal_period} days")
        print(f"  Market pressure: {snap.market_pressure}")
        print(f"  24h volume:   {snap.volume_24h:,.2f}")
        print(f"  Lend depth:   {snap.lend_depth:,.2f}")
        print(f"  Borrow depth: {snap.borrow_depth:,.2f}")
        print()
        print("  Top 5 lend orders:")
        for o in snap.top_lend_orders:
            apr = o['rate'] * 365 * 100
            print(f"    {o['rate']:.6f}/day ({apr:.2f}% APR)  {o['period']}d  amt:{o['amount']:.2f}")
        print(f"{'='*50}")
        return

    # ── Portfolio summary ────────────────────────────────────
    if args.summary:
        from core.client import BitfinexClient
        from core.offer_manager import OfferManager

        client = BitfinexClient(config.api_key, config.api_secret)
        manager = OfferManager(client, config)
        summary = manager.get_portfolio_summary()

        print(f"\n{'='*60}")
        print("  Lending portfolio summary")
        print(f"{'='*60}")
        print(f"  Active loans:        {summary['active_loans']}")
        print(f"  Total loaned:        {summary['total_loaned']:.4f}")
        print(f"  Weighted avg rate:   {summary['weighted_avg_rate']:.6f}/day")
        print(f"  Weighted avg APR:    {summary['avg_apr']:.2f}%")
        print(f"  Est. daily revenue:  {summary['daily_revenue_est']:.4f}")
        print(f"  Est. annual revenue: {summary['annual_revenue_est']:.2f}")
        print(f"  Active offers:       {summary['active_offers']}")
        print(f"  Amount in offers:    {summary['total_offered']:.4f}")
        print(f"{'='*60}")

        if summary["loans"]:
            print("\n  Loan details:")
            print(f"  {'ID':<12} {'Amount':>10} {'APR':>10} {'Days':>6} Status")
            print(f"  {'-'*55}")
            for loan in summary["loans"]:
                apr = loan["rate"] * 365 * 100
                print(
                    f"  {loan['id']:<12} "
                    f"{abs(loan['amount']):>10.4f} "
                    f"{apr:>9.2f}%  "
                    f"{loan['period']:>5}d  "
                    f"{loan['status']}"
                )
        return

    # ── Cancel all offers ─────────────────────────────────────
    if args.cancel_all:
        from core.client import BitfinexClient
        import builtins

        client = BitfinexClient(config.api_key, config.api_secret)
        confirm = builtins.input("Cancel ALL funding offers? (type YES to confirm): ")
        if confirm.strip().upper() == "YES":
            for currency_sym in config.currencies:
                currency = currency_sym[1:]  # fUSD -> USD
                client.cancel_all_funding_offers(currency)
                logger.info(f"Cancelled all offers for {currency}")
        else:
            logger.info("Cancelled by user")
        return

    # ── Normal start ─────────────────────────────────────────
    from core.engine import LendingEngine
    engine = LendingEngine(config)
    engine.start()


if __name__ == "__main__":
    main()
