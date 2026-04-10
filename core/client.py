"""
Bitfinex REST API v2 client: auth, signing, rate limits, retries.
"""

import hashlib
import hmac
import json
import time
import logging
from typing import Any, Dict, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logger = logging.getLogger(__name__)

BASE_URL = "https://api.bitfinex.com"
PUB_URL = "https://api-pub.bitfinex.com"


class BitfinexAPIError(Exception):
    """Raised when the API returns an error payload or non-200."""
    def __init__(self, status_code: int, message: str, raw: Any = None):
        self.status_code = status_code
        self.raw = raw
        super().__init__(f"[{status_code}] {message}")


class RateLimiter:
    """
    Simple spacing between calls.
    Bitfinex public/private: ~60 req/min; we stay under with margin.
    """
    def __init__(self, calls_per_minute: int = 45):
        self.calls_per_minute = calls_per_minute
        self.min_interval = 60.0 / calls_per_minute
        self._last_call: float = 0.0

    def wait(self):
        elapsed = time.monotonic() - self._last_call
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_call = time.monotonic()


class BitfinexClient:
    """
    Bitfinex REST v2.

    Auth:
        signature_payload = f"/api/v2/{path}{nonce}{body_json}"
        signature = HMAC-SHA384(api_secret, signature_payload)
    """

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        timeout: int = 15,
        max_retries: int = 3,
    ):
        if not api_key or not api_secret:
            raise ValueError(
                "API key and secret required; set BFX_API_KEY and BFX_API_SECRET"
            )

        self.api_key = api_key
        self.api_secret = api_secret.encode("utf-8")
        self.timeout = timeout

        self.session = requests.Session()
        retry_strategy = Retry(
            total=max_retries,
            backoff_factor=1.5,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET", "POST"],
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self.session.mount("https://", adapter)

        self._rate_limiter = RateLimiter(calls_per_minute=45)

    # ─── Internals ────────────────────────────────────────────────────────────

    def _nonce(self) -> str:
        """Microsecond nonce for monotonic ordering."""
        return str(int(time.time() * 1_000_000))

    def _sign(self, path: str, nonce: str, body: str) -> str:
        msg = f"/api/v2/{path}{nonce}{body}".encode("utf-8")
        return hmac.new(self.api_secret, msg, hashlib.sha384).hexdigest()

    def _auth_headers(self, path: str, nonce: str, body: str) -> Dict[str, str]:
        return {
            "bfx-nonce": nonce,
            "bfx-apikey": self.api_key,
            "bfx-signature": self._sign(path, nonce, body),
            "content-type": "application/json",
        }

    def _handle_response(self, resp: requests.Response) -> Any:
        try:
            data = resp.json()
        except ValueError:
            raise BitfinexAPIError(resp.status_code, resp.text)

        if resp.status_code != 200:
            msg = data[2] if isinstance(data, list) and len(data) > 2 else str(data)
            raise BitfinexAPIError(resp.status_code, msg, raw=data)

        if isinstance(data, list) and data and data[0] == "error":
            raise BitfinexAPIError(0, data[2] if len(data) > 2 else "Unknown error", raw=data)

        return data

    # ─── Public ───────────────────────────────────────────────────────────────

    def get_platform_status(self) -> int:
        """
        1 = operational, 0 = maintenance.
        GET /v2/platform/status
        """
        self._rate_limiter.wait()
        url = f"{PUB_URL}/v2/platform/status"
        resp = self.session.get(url, timeout=self.timeout)
        data = self._handle_response(resp)
        return data[0] if data else 0

    def get_ticker(self, symbol: str) -> Dict[str, Any]:
        """
        Funding ticker.
        GET /v2/ticker/{symbol} — e.g. fUSD, fUST

        Raw: [FRR, BID, BID_PERIOD, BID_SIZE, ASK, ASK_PERIOD, ASK_SIZE,
              DAILY_CHANGE, DAILY_CHANGE_PERC, LAST_PRICE, VOLUME, HIGH, LOW]
        """
        self._rate_limiter.wait()
        url = f"{PUB_URL}/v2/ticker/{symbol}"
        resp = self.session.get(url, timeout=self.timeout)
        raw = self._handle_response(resp)
        return {
            "symbol": symbol,
            "frr": raw[0],
            "bid": raw[1],
            "bid_period": raw[2],
            "bid_size": raw[3],
            "ask": raw[4],
            "ask_period": raw[5],
            "ask_size": raw[6],
            "daily_change": raw[7],
            "daily_change_pct": raw[8],
            "last_price": raw[9],
            "volume": raw[10],
            "high": raw[11],
            "low": raw[12],
        }

    def get_funding_book(self, symbol: str, precision: str = "P0", limit: int = 25) -> list:
        """
        Funding order book.
        GET /v2/book/{symbol}/{precision}
        precision: P0–P3 (aggregated), R0 (raw)

        Rows: [[RATE, PERIOD, COUNT, AMOUNT], ...]
        AMOUNT > 0 = lend side; AMOUNT < 0 = borrow side
        """
        self._rate_limiter.wait()
        url = f"{PUB_URL}/v2/book/{symbol}/{precision}"
        resp = self.session.get(url, params={"len": limit}, timeout=self.timeout)
        raw = self._handle_response(resp)
        orders = []
        for entry in raw:
            rate, period, count, amount = entry[0], entry[1], entry[2], entry[3]
            orders.append({
                "rate": rate,
                "period": int(period),
                "count": count,
                "amount": amount,
                "side": "lend" if amount > 0 else "borrow",
            })
        return orders

    def get_funding_stats(self, symbol: str, limit: int = 30) -> list:
        """
        Historical funding stats.
        GET /v2/funding/stats/{symbol}/hist
        """
        self._rate_limiter.wait()
        url = f"{PUB_URL}/v2/funding/stats/{symbol}/hist"
        resp = self.session.get(url, params={"limit": limit}, timeout=self.timeout)
        raw = self._handle_response(resp)
        stats = []
        for entry in raw:
            stats.append({
                "timestamp": entry[0],
                "frr": entry[1],
                "avg_period": entry[2],
                "funding_amount": entry[7] if len(entry) > 7 else None,
                "funding_used": entry[8] if len(entry) > 8 else None,
            })
        return stats

    # ─── Private ─────────────────────────────────────────────────────────────

    def _private_post(self, path: str, body: Optional[Dict] = None) -> Any:
        self._rate_limiter.wait()
        body_str = json.dumps(body or {})
        nonce = self._nonce()
        headers = self._auth_headers(path, nonce, body_str)
        url = f"{BASE_URL}/v2/{path}"
        resp = self.session.post(url, headers=headers, data=body_str, timeout=self.timeout)
        return self._handle_response(resp)

    def get_wallets(self) -> list:
        """
        POST /v2/auth/r/wallets
        [[WALLET_TYPE, CURRENCY, BALANCE, UNSETTLED_INTEREST, AVAILABLE, ...], ...]
        """
        raw = self._private_post("auth/r/wallets")
        wallets = []
        for w in raw:
            wallets.append({
                "type": w[0],
                "currency": w[1],
                "balance": w[2],
                "unsettled": w[3],
                "available": w[4],
            })
        return wallets

    def get_funding_wallet_balance(self, currency: str = "USD") -> float:
        """Available balance in funding wallet for currency."""
        wallets = self.get_wallets()
        for w in wallets:
            if w["type"] == "funding" and w["currency"] == currency:
                return float(w["available"] or 0.0)
        return 0.0

    def get_active_funding_offers(self, symbol: str = "") -> list:
        """
        POST /v2/auth/r/funding/offers/{Symbol}
        """
        path = f"auth/r/funding/offers/{symbol}" if symbol else "auth/r/funding/offers"
        raw = self._private_post(path)
        offers = []
        for o in raw:
            offers.append({
                "id": o[0],
                "symbol": o[1],
                "created_at": o[2],
                "updated_at": o[3],
                "amount": o[4],
                "amount_orig": o[5],
                "type": o[6],
                "flags": o[9] if len(o) > 9 else 0,
                "status": o[10] if len(o) > 10 else "",
                "rate": o[14] if len(o) > 14 else 0.0,
                "period": o[15] if len(o) > 15 else 0,
                "renew": bool(o[19]) if len(o) > 19 else False,
            })
        return offers

    def get_active_funding_loans(self, symbol: str = "") -> list:
        """
        Active loans (filled funding).
        POST /v2/auth/r/funding/loans/{Symbol}
        """
        path = f"auth/r/funding/loans/{symbol}" if symbol else "auth/r/funding/loans"
        raw = self._private_post(path)
        loans = []
        for lo in raw:
            loans.append({
                "id": lo[0],
                "symbol": lo[1],
                "side": lo[2],
                "created_at": lo[3],
                "updated_at": lo[4],
                "amount": lo[5],
                "status": lo[7] if len(lo) > 7 else "",
                "rate": lo[11] if len(lo) > 11 else 0.0,
                "period": lo[12] if len(lo) > 12 else 0,
                "opened_at": lo[13] if len(lo) > 13 else None,
                "last_payout_at": lo[14] if len(lo) > 14 else None,
                "renew": bool(lo[18]) if len(lo) > 18 else False,
            })
        return loans

    def submit_funding_offer(
        self,
        symbol: str,
        amount: float,
        rate: float,
        period: int,
        offer_type: str = "LIMIT",
        renew: bool = False,
    ) -> Dict[str, Any]:
        """
        POST /v2/auth/w/funding/offer/submit

        symbol — e.g. fUSD
        amount — lend size (> 0)
        rate — daily (e.g. 0.0003 = 0.03%/day)
        period — 2–30 days
        offer_type — LIMIT or FRR_DELTA
        renew — auto-renew on expiry
        """
        body = {
            "type": offer_type,
            "symbol": symbol,
            "amount": str(amount),
            "rate": str(rate),
            "period": period,
            "flags": 0,
        }
        if renew:
            body["flags"] = 512

        logger.info(
            f"Submit funding offer: {symbol} {amount:.2f} @ {rate:.6f}/day ({period}d)"
        )
        return self._private_post("auth/w/funding/offer/submit", body)

    def cancel_funding_offer(self, offer_id: int) -> Dict[str, Any]:
        """POST /v2/auth/w/funding/offer/cancel"""
        logger.info(f"Cancel funding offer id={offer_id}")
        return self._private_post("auth/w/funding/offer/cancel", {"id": offer_id})

    def cancel_all_funding_offers(self, currency: str = "") -> Dict[str, Any]:
        """POST /v2/auth/w/funding/offer/cancel/all"""
        body = {"currency": currency} if currency else {}
        logger.warning(f"Cancel all funding offers: {currency or 'all'}")
        return self._private_post("auth/w/funding/offer/cancel/all", body)

    def get_funding_info(self, symbol: str) -> Dict[str, Any]:
        """POST /v2/auth/r/info/funding/{symbol}"""
        raw = self._private_post(f"auth/r/info/funding/{symbol}")
        if isinstance(raw, list) and len(raw) >= 3:
            info = raw[2]
            return {
                "yield_loan": info[0] if info else None,
                "yield_lend": info[1] if len(info) > 1 else None,
                "duration_loan": info[2] if len(info) > 2 else None,
                "duration_lend": info[3] if len(info) > 3 else None,
            }
        return {}
