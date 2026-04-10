"""
Notifications — Telegram push.
Extensible: Discord webhook, LINE Notify, Slack, etc.
"""

import logging
from typing import Optional

import requests

logger = logging.getLogger(__name__)


class TelegramNotifier:
    """Telegram bot notifications."""

    BASE_URL = "https://api.telegram.org/bot{token}/sendMessage"

    def __init__(self, bot_token: str, chat_id: str):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.enabled = bool(bot_token and chat_id)

    def send(self, message: str, parse_mode: str = "Markdown") -> bool:
        if not self.enabled:
            return False

        url = self.BASE_URL.format(token=self.bot_token)
        payload = {
            "chat_id": self.chat_id,
            "text": message,
            "parse_mode": parse_mode,
        }

        try:
            resp = requests.post(url, json=payload, timeout=10)
            resp.raise_for_status()
            return True
        except requests.RequestException as e:
            logger.warning(f"Telegram notification failed: {e}")
            return False

    def notify_offer_placed(
        self, symbol: str, amount: float, rate: float, period: int
    ):
        apr = rate * 365 * 100
        msg = (
            f"✅ *Funding offer placed*\n"
            f"Symbol: `{symbol}`\n"
            f"Amount: `{amount:.2f}`\n"
            f"Rate: `{rate:.6f}/day ({apr:.2f}% APR)`\n"
            f"Period: `{period} days`"
        )
        self.send(msg)

    def notify_error(self, error_msg: str):
        msg = f"❌ *Lending bot error*\n```\n{error_msg}\n```"
        self.send(msg)

    def notify_summary(self, summary: dict):
        msg = (
            f"📊 *Lending portfolio summary*\n"
            f"Active loans: `{summary.get('active_loans', 0)}`\n"
            f"Active offers: `{summary.get('active_offers', 0)}`\n"
            f"Total loaned: `{summary.get('total_loaned', 0):.2f}`\n"
            f"Weighted avg APR: `{summary.get('avg_apr', 0):.2f}%`\n"
            f"Est. daily revenue: `{summary.get('daily_revenue_est', 0):.4f}`\n"
            f"Est. annual revenue: `{summary.get('annual_revenue_est', 0):.2f}`"
        )
        self.send(msg)


class NullNotifier:
    """No-op notifier when not configured."""
    def send(self, *args, **kwargs): pass
    def notify_offer_placed(self, *args, **kwargs): pass
    def notify_error(self, *args, **kwargs): pass
    def notify_summary(self, *args, **kwargs): pass


def create_notifier(config):
    """Build notifier from config."""
    if config.telegram_bot_token and config.telegram_chat_id:
        return TelegramNotifier(config.telegram_bot_token, config.telegram_chat_id)
    return NullNotifier()
