"""
Live funding tickers: Bitfinex WebSocket v2 with HTTP polling fallback.
"""

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

try:
    import websocket  # websocket-client
    WS_AVAILABLE = True
except ImportError:
    WS_AVAILABLE = False
    logging.getLogger(__name__).warning(
        "websocket-client not installed; using HTTP polling. "
        "pip install websocket-client to enable WebSocket."
    )

from core.client import BitfinexClient

logger = logging.getLogger(__name__)

WS_URL = "wss://api-pub.bitfinex.com/ws/2"


@dataclass
class FundingTicker:
    """Live funding ticker fields."""
    symbol: str
    frr: float
    bid: float
    bid_period: int
    bid_size: float
    ask: float
    ask_period: int
    ask_size: float
    daily_change: float
    daily_change_pct: float
    last_price: float
    volume: float
    high: float
    low: float
    updated_at: float = field(default_factory=time.time)

    @property
    def frr_apr(self) -> float:
        return self.frr * 365 * 100

    @property
    def ask_apr(self) -> float:
        return self.ask * 365 * 100

    def is_stale(self, max_age_seconds: int = 120) -> bool:
        return (time.time() - self.updated_at) > max_age_seconds


# ─── WebSocket ───────────────────────────────────────────────────────────────

class WebSocketPriceFeed:
    """
    Bitfinex WebSocket v2 ticker stream.

        feed = WebSocketPriceFeed(["fUSD", "fUST"])
        feed.on_update(callback)
        feed.start()
        ticker = feed.get("fUSD")
    """

    def __init__(self, symbols: List[str], reconnect_delay: int = 5):
        self.symbols = symbols
        self.reconnect_delay = reconnect_delay
        self._tickers: Dict[str, FundingTicker] = {}
        self._channel_map: Dict[int, str] = {}
        self._callbacks: List[Callable] = []
        self._ws: Optional[websocket.WebSocketApp] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._lock = threading.Lock()

    def on_update(self, callback: Callable[[FundingTicker], None]):
        """Register ticker update callback."""
        self._callbacks.append(callback)

    def start(self):
        """Start WebSocket in background thread."""
        if not WS_AVAILABLE:
            raise RuntimeError("Install websocket-client: pip install websocket-client")
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        logger.info("WebSocket price feed started")

    def stop(self):
        self._running = False
        if self._ws:
            self._ws.close()
        logger.info("WebSocket price feed stopped")

    def get(self, symbol: str) -> Optional[FundingTicker]:
        """Latest ticker; None if missing or stale (>2 min)."""
        with self._lock:
            ticker = self._tickers.get(symbol)
        if ticker and not ticker.is_stale():
            return ticker
        return None

    def get_all(self) -> Dict[str, FundingTicker]:
        with self._lock:
            return dict(self._tickers)

    def _run_loop(self):
        while self._running:
            try:
                self._connect()
            except Exception as e:
                logger.error(f"WebSocket error: {e}")
            if self._running:
                logger.info(f"WebSocket disconnected; reconnect in {self.reconnect_delay}s...")
                time.sleep(self.reconnect_delay)

    def _connect(self):
        self._ws = websocket.WebSocketApp(
            WS_URL,
            on_open=self._on_open,
            on_message=self._on_message,
            on_error=self._on_error,
            on_close=self._on_close,
        )
        self._ws.run_forever(ping_interval=30, ping_timeout=10)

    def _on_open(self, ws):
        logger.info("WebSocket connected")
        for symbol in self.symbols:
            sub = {
                "event": "subscribe",
                "channel": "ticker",
                "symbol": symbol,
            }
            ws.send(json.dumps(sub))
            logger.debug(f"Subscribe {symbol} ticker")

    def _on_message(self, ws, message: str):
        try:
            data = json.loads(message)
        except json.JSONDecodeError:
            return

        if isinstance(data, dict):
            if data.get("event") == "subscribed":
                chan_id = data["chanId"]
                symbol = data["symbol"]
                self._channel_map[chan_id] = symbol
                logger.debug(f"Subscribed chanId={chan_id} symbol={symbol}")
            elif data.get("event") == "error":
                logger.error(f"WebSocket subscribe error: {data}")
            return

        if isinstance(data, list) and len(data) >= 2:
            chan_id = data[0]
            payload = data[1]

            if payload == "hb":
                return

            symbol = self._channel_map.get(chan_id)
            if symbol and symbol.startswith("f"):
                self._parse_funding_ticker(symbol, payload)

    def _parse_funding_ticker(self, symbol: str, payload):
        """
        Parse funding ticker array:
        [FRR, BID, BID_PERIOD, BID_SIZE, ASK, ASK_PERIOD, ASK_SIZE,
         DAILY_CHANGE, DAILY_CHANGE_PERC, LAST_PRICE, VOLUME, HIGH, LOW]
        """
        if not isinstance(payload, list) or len(payload) < 13:
            return

        ticker = FundingTicker(
            symbol=symbol,
            frr=payload[0],
            bid=payload[1],
            bid_period=int(payload[2]),
            bid_size=payload[3],
            ask=payload[4],
            ask_period=int(payload[5]),
            ask_size=payload[6],
            daily_change=payload[7],
            daily_change_pct=payload[8],
            last_price=payload[9],
            volume=payload[10],
            high=payload[11],
            low=payload[12],
        )

        with self._lock:
            self._tickers[symbol] = ticker

        for cb in self._callbacks:
            try:
                cb(ticker)
            except Exception as e:
                logger.error(f"Ticker callback error: {e}")

    def _on_error(self, ws, error):
        logger.error(f"WebSocket error: {error}")

    def _on_close(self, ws, close_status_code, close_msg):
        logger.info(f"WebSocket closed: {close_status_code} {close_msg}")


# ─── HTTP fallback ───────────────────────────────────────────────────────────

class HTTPPriceFeed:
    """Poll tickers over REST when WebSocket is unavailable."""

    def __init__(self, client: BitfinexClient, symbols: List[str], interval: int = 30):
        self.client = client
        self.symbols = symbols
        self.interval = interval
        self._tickers: Dict[str, FundingTicker] = {}
        self._callbacks: List[Callable] = []
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._lock = threading.Lock()

    def on_update(self, callback: Callable):
        self._callbacks.append(callback)

    def start(self):
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._thread.start()
        logger.info(f"HTTP polling price feed started (interval {self.interval}s)")

    def stop(self):
        self._running = False

    def get(self, symbol: str) -> Optional[FundingTicker]:
        with self._lock:
            ticker = self._tickers.get(symbol)
        return ticker if ticker and not ticker.is_stale(max_age_seconds=self.interval * 3) else None

    def get_all(self) -> Dict[str, FundingTicker]:
        with self._lock:
            return dict(self._tickers)

    def _poll_loop(self):
        while self._running:
            for symbol in self.symbols:
                try:
                    raw = self.client.get_ticker(symbol)
                    ticker = FundingTicker(
                        symbol=symbol,
                        frr=raw["frr"],
                        bid=raw["bid"],
                        bid_period=raw["bid_period"],
                        bid_size=raw["bid_size"],
                        ask=raw["ask"],
                        ask_period=raw["ask_period"],
                        ask_size=raw["ask_size"],
                        daily_change=raw["daily_change"],
                        daily_change_pct=raw["daily_change_pct"],
                        last_price=raw["last_price"],
                        volume=raw["volume"],
                        high=raw["high"],
                        low=raw["low"],
                    )
                    with self._lock:
                        self._tickers[symbol] = ticker
                    for cb in self._callbacks:
                        try:
                            cb(ticker)
                        except Exception as e:
                            logger.error(f"Ticker callback error: {e}")
                except Exception as e:
                    logger.warning(f"Poll {symbol} failed: {e}")

            time.sleep(self.interval)


def create_price_feed(client: BitfinexClient, symbols: List[str], use_websocket: bool = True):
    """Factory: WebSocket when possible, else HTTP polling."""
    if use_websocket and WS_AVAILABLE:
        return WebSocketPriceFeed(symbols)
    return HTTPPriceFeed(client, symbols, interval=30)
