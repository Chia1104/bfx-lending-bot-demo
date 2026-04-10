# Bitfinex Lending Bot

A Python lending engine that scans funding markets, picks lending terms, and manages offer lifecycle.

## Project provenance

**Most of the code and documentation in this repository was produced and iterated using [Perplexity](https://www.perplexity.ai) Computer (AI-assisted coding / computer use).** If you change it manually, the repo contents are authoritative; review, test, and accept risk before deploying or trading.

---

## Architecture

```
bfx-lending-bot/
├── main.py                  # CLI entry (start / dry-run / summary / cancel-all)
├── config/
│   └── settings.py          # Tunables (rate thresholds, periods, size limits, …)
├── core/
│   ├── client.py            # Bitfinex REST API v2 (auth, retries, rate limits)
│   ├── market_scanner.py    # Market scanner (book, optimal rate, period strategy)
│   ├── offer_manager.py     # Offers (place, cancel, rebalance, splits)
│   ├── price_feed.py        # Live tickers (WebSocket + HTTP fallback)
│   └── engine.py            # Main loop (wiring, error recovery)
└── utils/
    ├── calculator.py        # Rates (APR/APY/net/weighted)
    ├── logger.py            # Logging (color console + rotating files)
    └── notifier.py          # Notifications (Telegram Bot)
```

---

## Quick start

### 1. Create a Bitfinex API key

Go to [https://setting.bitfinex.com/api](https://setting.bitfinex.com/api):

- Click **Create New Key**
- Enable:
  - **Read**: Wallets, Orders, Funding
  - **Write**: Funding Offers only (no Order Write)
- Copy API Key and Secret (Secret is shown once)

> ⚠️ **Security:** Never enable **Withdrawal** for this bot.

### 2. Install dependencies

```bash
# Virtual environment recommended
python -m venv venv
source venv/bin/activate        # Linux/Mac
# venv\Scripts\activate         # Windows

pip install -r requirements.txt
```

### 3. Environment variables

```bash
cp .env.example .env
# Edit .env with your API key and secret
nano .env
```

`.env` example:

```
BFX_API_KEY=your_api_key
BFX_API_SECRET=your_api_secret
```

### 4. Dry-run first

```bash
# Scan markets only; no orders
python main.py --dry-run
```

Sample output:

```
======================================================================
Symbol    FRR APR   Best rate APR   Period   Pressure      Volume
----------------------------------------------------------------------
fUSD        4.23%          4.45%        7d    normal   372,500,000
fUST        3.81%          4.01%        5d     loose    45,200,000
======================================================================
```

### 5. Deep scan one market

```bash
python main.py --scan fUSD
```

### 6. Run automated lending

```bash
python main.py
```

---

## Docker

### Local Docker

```bash
# Build image
docker build -t bfx-lending-bot .

# Run in background
docker-compose up -d

# Logs
docker-compose logs -f

# Stop
docker-compose down
```

### Cloud (e.g. fly.io)

fly.io has a free tier suitable for 24/7 bots.

```bash
# Install flyctl
curl -L https://fly.io/install.sh | sh

# Login
fly auth login

# Init app
fly launch --name bfx-lending-bot --no-deploy

# Secrets (do not put API keys in fly.toml)
fly secrets set BFX_API_KEY=yourkey BFX_API_SECRET=yoursecret

# Volume for logs
fly volumes create lending_logs --size 1

# Deploy
fly deploy
```

Example `fly.toml`:

```toml
app = "bfx-lending-bot"
primary_region = "nrt"   # e.g. Tokyo for low latency

[build]

[mounts]
source = "lending_logs"
destination = "/app/logs"

[[services]]
  internal_port = 8080
  protocol = "tcp"
```

### VPS (systemd)

```bash
# Clone
git clone <repo> /opt/bfx-lending-bot
cd /opt/bfx-lending-bot

# Env
cp .env.example .env
nano .env

# Deps
pip install -r requirements.txt

# systemd unit
sudo nano /etc/systemd/system/bfx-lending.service
```

`bfx-lending.service`:

```ini
[Unit]
Description=Bitfinex Lending Bot
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/opt/bfx-lending-bot
EnvironmentFile=/opt/bfx-lending-bot/.env
ExecStart=/usr/bin/python3 /opt/bfx-lending-bot/main.py
Restart=always
RestartSec=30
StandardOutput=append:/opt/bfx-lending-bot/logs/stdout.log
StandardError=append:/opt/bfx-lending-bot/logs/stderr.log

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable bfx-lending
sudo systemctl start bfx-lending
sudo systemctl status bfx-lending
```

---

## Configuration

All parameters live in `config/settings.py`; override via env where supported.

| Parameter | Default | Description |
|-----------|---------|-------------|
| `currencies` | `["fUSD", "fUST"]` | Funding symbols to lend |
| `min_daily_rate` | `0.0001` | Min daily rate (0.01%/day ≈ 3.65% APR) |
| `frr_premium_ratio` | `0.05` | Premium over FRR |
| `max_daily_rate` | `0.005` | Max daily rate cap |
| `min_period_days` | `2` | Min lending period |
| `max_period_days` | `30` | Max lending period |
| `long_period_rate_threshold` | `0.0003` | Only long offers above this rate |
| `min_offer_amount` | `150.0` | Min offer size (USD) |
| `max_offer_amount` | `5000.0` | Max single offer |
| `reserve_balance` | `50.0` | Balance kept unlent |
| `split_offers` | `3` | Split balance into N offers |
| `scan_interval_seconds` | `60` | Market scan interval |
| `rebalance_interval_seconds` | `300` | Rebalance interval |

---

## Rate strategy

The bot uses the **median** of three candidate rates:

1. **FRR**: `FRR × (1 + frr_premium_ratio)` — flash rate plus premium  
2. **Ask**: `ask × 0.9995` — slightly under best lend ask for fill priority  
3. **Borrow side**: `weighted_borrow_rate × 0.998` — near weighted borrow demand  

Then clamps to `[min_daily_rate, max_daily_rate]`.

### Period selection

| Rate | Pressure | Suggested period | Rationale |
|------|----------|------------------|-----------|
| High (≥0.03%/day) | tight | 2–7d | Room for rates to rise; stay nimble |
| High | normal | 15d | Lock in good rate |
| High | loose | 30d | Excess supply; lock current high rate |
| Medium | tight | 5d | Short flexibility |
| Medium | loose | 2d | Unlock sooner for better opportunities |
| Low | any | 2d | Minimize lock-in |

---

## API reference

| Use | Endpoint | Type |
|-----|----------|------|
| Platform status | `GET /v2/platform/status` | Public |
| Funding ticker | `GET /v2/ticker/fUSD` | Public |
| Funding book | `GET /v2/book/fUSD/P0` | Public |
| Funding stats | `GET /v2/funding/stats/fUSD/hist` | Public |
| Wallets | `POST /v2/auth/r/wallets` | Private |
| Active offers | `POST /v2/auth/r/funding/offers` | Private |
| Submit offer | `POST /v2/auth/w/funding/offer/submit` | Private |
| Cancel offer | `POST /v2/auth/w/funding/offer/cancel` | Private |
| Cancel all | `POST /v2/auth/w/funding/offer/cancel/all` | Private |
| Active loans | `POST /v2/auth/r/funding/loans` | Private |

### Auth signature

```python
# HMAC-SHA384
nonce = str(int(time.time() * 1_000_000))
payload = f"/api/v2/{path}{nonce}{json_body}"
signature = hmac.new(api_secret.encode(), payload.encode(), hashlib.sha384).hexdigest()

headers = {
    "bfx-nonce": nonce,
    "bfx-apikey": api_key,
    "bfx-signature": signature,
    "content-type": "application/json",
}
```

---

## Troubleshooting

| Message | Cause | Fix |
|---------|-------|-----|
| `ERR_AUTH_NONCE` | Nonce not monotonic | Fix system clock; don’t share one API key across processes |
| `ERR_FUNDING_OFFER_AMT_MIN` | Below minimum size | Bitfinex min ~150 USD; raise `min_offer_amount` |
| `ERR_RATE_LIMIT` | Too many requests | Lower `scan_interval_seconds`; client already rate-limits |
| `PermissionDenied` | Missing funding write | Recreate key with Funding Offer write |
| `symbol: invalid` | Bad symbol | Use `fUSD` (`f` prefix, not `tUSD`) |

---

## Risk disclaimer

- Lending ties up capital (liquidity risk).  
- Bitfinex charges **15%** of lending income as fees.  
- This is a prototype; test thoroughly before production use.  
- Not financial advice.
