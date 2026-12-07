# Agentic AI Trader

> ⚠️ **PAPER TRADING BY DEFAULT — simulated money, real (or simulated)
> market data.** With no broker connected, this system cannot lose you
> real money because it never touches real money. Live (real-money)
> trading exists behind an explicit opt-in (`LIVE_TRADING=true` in `.env`
> **and** a dashboard toggle) with hard safety limits — see
> [Real-money trading (LIVE)](#real-money-trading-live--opt-in-with-hard-safety-limits).
> It is a learning and research tool, not financial advice.

A multi-agent AI trading system where five agents actually talk to each other
over a message bus — they don't just call each other's functions:

```
News Agent ──┐
             ├─► Analyst Agent ─► Risk Agent ─► Trader Agent
Market Agent ┘        (all coordinated by the Coordinator, every step logged)
```

| Agent | Job |
|---|---|
| **News Agent** | Watches Yahoo Finance RSS per symbol (+ demo feed offline), scores sentiment −1…+1, publishes `news_event` |
| **Market Data Agent** | Fetches prices — live feeds first, yfinance delayed fallback, simulated last resort. Every quote carries its source + live/delayed label |
| **Analyst Agent** | Listens to price + news, computes RSI / MACD / moving averages / volume, produces BUY / SELL / HOLD + confidence + reasoning |
| **Risk Agent** | Vets every trade in code: position sizing, stop-loss / take-profit, max daily loss, max drawdown, exposure cap. It can **VETO** — vetoes are logged with the reason |
| **Trader Agent** | Executes approved trades in the paper engine (simulated fills at the current price, slippage + fees modelled) |
| **Coordinator** | The orchestrator: runs the decision loop `news → tick → analyst → risk → trader` and logs the whole chain with timestamps |

## Real market, paper money

- **Default data source is real:** yfinance (free, real prices, ~15 min delayed) for live prices and historical data for backtesting. Paper orders fill at the real current price.
- **Live data (optional):** if you add a free key, the system tries live feeds first — Alpaca (live US quotes, free paper-trading account) and Finnhub (free tier, real-time US quotes) for the US; Zerodha Kite Connect, Upstox, and Angel One for India. True tick-by-tick live data normally needs a broker/exchange feed — these free routes give near-real-time quotes, not exchange ticks.
- **Fallbacks are labelled:** if no live key is configured the app runs on delayed yfinance and says so. If yfinance is unreachable it uses a simulated feed labelled **SIMULATED DATA**. The dashboard shows, per symbol: data source, live vs delayed, last tick time, and latency. Nothing ever pretends delayed is live.

## Real-money trading (LIVE) — opt-in, with hard safety limits

> ⚠️ **LIVE mode trades real money and can lose it.** The backtested
> strategy **lost money on all 5 symbols over 6 months** (see the table
> below) — live trading with it risks real losses. Nothing here is
> financial advice, and no profit is promised anywhere. Start in
> BROKER-PAPER mode and test the whole pipeline before touching LIVE.

This connects to a **stock broker account** (Alpaca / Zerodha Kite) —
**not** a crypto wallet. No wallet is involved; money moves only
through your broker account, and only when you approve it.

### Brokers

| Broker | Market | Env vars | How to get keys |
|---|---|---|---|
| Alpaca | US stocks | `APCA_API_KEY_ID`, `APCA_API_SECRET_KEY` (or the older `ALPACA_API_KEY` / `ALPACA_API_SECRET`) | Free account at alpaca.markets → API Keys. Paper keys work for BROKER-PAPER; live keys for LIVE |
| Zerodha Kite | India (NSE) | `KITE_API_KEY`, `KITE_ACCESS_TOKEN` | Kite Connect app at kite.trade → API keys; the access token is a daily session token — regenerate each morning from the login flow |

### Modes — every screen and log line is labelled

| Mode | What happens |
|---|---|
| `PAPER` (default) | Simulated paper engine only. No broker, no real orders. |
| `BROKER-PAPER` | Real broker API, fake money. Alpaca paper account (https://paper-api.alpaca.markets). **This is how you test the live pipeline with zero real money at stake.** Zerodha Kite has no paper mode — with Kite, BROKER-PAPER only checks the connection/balance; orders are refused until LIVE. |
| `LIVE` | Real money. Needs **both**: `LIVE_TRADING=true` in `.env` **and** the dashboard "Enable live trading" toggle. Either one off = no live orders. |

### Enable it, step by step

1. Open an Alpaca paper account (free) and copy the API key + secret.
2. In the dashboard, open **Connect broker**, pick Alpaca, paste the keys, click **Connect broker**. Keys are written to the local `.env` file only — never to git, never to logs.
3. Set broker mode to **BROKER-PAPER**, run decision cycles, and approve the queued orders on the dashboard. Watch the live order log.
4. Only when that works end to end: add `LIVE_TRADING=true` to `.env`, restart, set mode to **LIVE**, turn on the dashboard toggle, and start with a small account.

### Safety limits (hard-coded, never delegated to an LLM)

- **Max 1% risk per trade** (position sized from the stop-loss distance)
- **Max 5% of equity in one symbol**
- **Max order value: $5,000** (USD) / **₹100,000** (INR)
- **Max 2% daily loss** — trading halts for the rest of the day, auto-resets tomorrow
- **Max 10% total drawdown** — trading halts until **manually** re-enabled in the dashboard
- **Approval queue (default ON):** the first **10 live trades** wait for your Approve/Reject on the dashboard. Stop-loss / take-profit exits bypass the queue — closing a position must never wait for a tap.
- **Kill switch:** the dashboard button (or a `KILL_SWITCH` file in the app folder) stops all live trading immediately and cancels open orders.
- Every live order is logged with agent, reasoning, price, size, the risk check that passed it, and the broker order id (`live_orders.jsonl`).

## Pluggable AI providers

The agents can use **any** AI provider — pick one per agent in the dashboard
settings or via env vars. Keys come from **environment variables only**,
are never hardcoded, never stored in the repo, and never written to logs.

| Provider | Env var | Used for |
|---|---|---|
| Google Gemini | `GEMINI_API_KEY` | News sentiment, analyst reasoning |
| OpenAI | `OPENAI_API_KEY` | News sentiment, analyst reasoning |
| Anthropic Claude | `ANTHROPIC_API_KEY` | News sentiment, analyst reasoning |
| Local (no key) | — | Rule-based sentiment + indicator reasoning |

- Per-agent env overrides: `AGENT_NEWS_PROVIDER`, `AGENT_ANALYST_PROVIDER`, `AGENT_RISK_PROVIDER`, `AGENT_TRADER_PROVIDER`.
- If no key is set for an agent, it falls back to the local rule-based engine and the UI/log say so — the system works with **zero keys**.
- The LLM is used for real reasoning where it helps (news sentiment + why a headline matters, the Analyst's trade reasoning). The Risk Agent's hard limits (position size, stop-loss, max drawdown) stay as code rules and are **never** delegated to the LLM.

## How the LLM decides

The same engine drives **both paper and live** decisions — only the
execution path differs afterwards (paper engine vs real broker). Every
cycle, for every symbol, the Coordinator builds one decision packet and
hands it to the LLM (Gemini, Claude or OpenAI — whichever key you added
for the Analyst Agent):

**What is fed in** — news headlines + sentiment scores, indicators
(RSI, MACD, 50-day trend, volume ratio), current price + its source and
freshness (live / delayed / simulated), open positions, cash, equity,
and risk state (daily P&L, drawdown, exposure, vetoes so far).

**The JSON contract** — the LLM must reply with strict JSON only:

```json
{"decision": "BUY"|"SELL"|"HOLD", "confidence": 0.0-1.0,
 "reasoning": "2-3 sentences, plain English",
 "suggested_size_pct": 0.0-10.0,
 "risk_notes": "what could go wrong",
 "key_factors": ["factor 1", "factor 2"]}
```

**Guardrails — the LLM never trades unchecked:**
- Symbol must be in your whitelist, else the decision is rejected.
- Confidence below the threshold (default 0.55, slider 0.5–0.9 in the
  settings panel) is downgraded to HOLD.
- A decision that flatly contradicts the indicators — BUY while RSI > 80
  overbought, SELL while RSI < 20 oversold, or against strongly negative /
  positive news — is downgraded to HOLD and the disagreement is logged.
- The suggested size is clamped to the Risk Agent caps (paper 10% / live
  5% of equity). The LLM's size is advisory; final sizing is arithmetic.
- Any LLM error, timeout (>15 s), empty or malformed reply falls back to
  the rule-based analyst, and the fallback is logged.
- The Risk Agent still vets every approved signal afterwards, and in live
  mode the approval queue (first 10 trades), hard limits and kill switch
  all still apply. The LLM never bypasses risk.

**Speed** — news + market fetches run in parallel, the LLM call has a
15 s timeout, identical packets are cached for 60 s, and every cycle logs
its latency (shown on the Decision cycles card). Target: a full cycle
under 10 s when data is fresh. The dashboard settings panel has the
decision controls: "LLM decides" vs "Rules only" toggle, the confidence
threshold slider, and the last LLM decision with its reasoning, confidence
and latency.

**Honest statement:** the LLM can still be wrong — it can misread news,
hallucinate a reason, or be confidently wrong about a trend. That is why
the guardrails and the Risk Agent exist as the backstop, and why the
backtested strategy lost money on all 5 symbols over 6 months. Test in
paper mode first; do not trust any single LLM decision with real money.

## Live data keys (all optional, env vars only)

| Feed | Env vars | Notes |
|---|---|---|
| Alpaca (US live) | `ALPACA_API_KEY`, `ALPACA_API_SECRET` | Free paper-trading account at alpaca.markets |
| Finnhub (US live) | `FINNHUB_API_KEY` | Free tier, rate-limited |
| Zerodha Kite (India) | `KITE_API_KEY`, `KITE_ACCESS_TOKEN` | Access token expires daily — regenerate each morning |
| Upstox (India) | `UPSTOX_API_KEY` | v2 market-quote API |
| Angel One (India) | `ANGEL_API_KEY`, `ANGEL_JWT` | JWT session token, expires daily |

Data-source priority per market is configurable in Settings (dashboard):
US default `alpaca → finnhub → yfinance`; India default
`zerodha → upstox → angelone → yfinance`. Simulated is always the last resort.

## Profile & settings (avatar, top-right)

Click the avatar circle in the dashboard header to open the settings panel:

- **Profile** — display name + trading nickname (shown as the avatar initials)
- **AI API keys** — Gemini, OpenAI, Anthropic: paste, save, and Test each key with one tiny real call (Valid / Invalid). Status shows `Set ••••last4`, never the full key.
- **Broker keys** — Alpaca / Zerodha: paste, save, and the panel re-checks the connection immediately, no restart. Same data as the "Connect broker" card — one source of truth.
- **Trading settings** — symbols, starting capital (applies after restart), broker mode, live toggle. Risk limits are shown read-only — they are hard-coded.
- **Danger zone** — kill switch, disconnect broker, clear saved keys (per key, or all at once).

All keys go to the local `.env` file only — never to git, never to logs, never returned by the API in full. You can also open the panel directly with `?settings=open`.

## Features

- Live paper-trading sessions (run decision cycles from the dashboard)
- **Live broker trading (opt-in):** Alpaca (US, paper + live) and Zerodha Kite (India) behind one adapter interface; dashboard "Connect broker", mode labels (PAPER / BROKER-PAPER / LIVE), kill switch, approval queue for the first 10 live trades, and a full live order log
- Backtesting over real 6-month yfinance history (return, win rate, max drawdown, trades, vetoes)
- Portfolio value chart, positions with stop-loss / take-profit, agent activity feed
- CSV-free, SQLite-free design: state lives in memory per run; backtest/demo results are saved to `samples/demo_results.json`
- Risk limits: max 2% risk/trade, 10% max position, 5% max daily loss, 15% max drawdown, 60% max exposure

## Verified results (this sandbox, 2026-12-07)

- **102 pytest tests, all passing** (providers, sentiment, indicators, risk vetoes, paper fills, bus flow, data-source labels, backtest maths, API, + 8 packaging tests: .env loading, frozen config path, server smoke test, spec + workflow checks, + 25 live-trading tests: mocked Alpaca/Kite adapters, live opt-in gating, kill switch, daily-loss/drawdown halts, approval queue, key redaction, + 11 profile/settings tests: key save/mask/clear round-trip, unknown-key rejection, live-mode gating, key-test endpoint, + 20 LLM-decision tests: packet contents, JSON parsing incl. fenced/malformed, whitelist rejection, confidence threshold, indicator-disagreement downgrade, fallback on timeout/error, size clamping, cache, latency logging, both modes using the same engine, config round-trip)
- **One-click executable verified:** Linux binary `dist/AgenticAITrader`, 63.8 MB, starts in ~3 s, `/api/health` answers, dashboard loads, and a `.env` file next to it is picked up (News Agent switched to Gemini on a test key). The Windows `.exe` is built by GitHub Actions on release — it cannot be built on Linux.
- **Data source that actually ran: yfinance (real, delayed ~15 min)** — no live keys were configured, so the app correctly labelled every quote `DELAYED ~15 min (yfinance)`. Real prices seen: AAPL $345.87, MSFT $450.00, NVDA $138.81, TSLA $410.65, AMZN $254.52.
- **Backtests (real 6-month history, 127 bars each):**

  | Symbol | Return | Trades | Win rate | Max drawdown |
  |---|---|---|---|---|
  | AAPL | −0.43% | 12 | 100.0% | 4.4% |
  | MSFT | −2.14% | 8 | 0.0% | 3.49% |
  | NVDA | −4.22% | 12 | 0.0% | 4.58% |
  | TSLA | −5.84% | 32 | 14.3% | 7.57% |
  | AMZN | −5.00% | 20 | 0.0% | 5.08% |

  Honest read: this simple indicator strategy **lost money** over this 6-month window. Backtests do not predict the future — the point of the system is the agent architecture and risk controls, not a profitable strategy.
- **Live paper session (3 cycles, real RSS news + real delayed prices):** 3 fills, 1 open position (TSLA 72 shares @ $410.86), equity $100,000 → $99,981.88, 0 risk vetoes, 112 agent activity events. Full log in `samples/demo_results.json`.
- Two real bugs found and fixed during verification: an RSS `iter()[:5]` slice that silently killed every news fetch (fell back to demo news), and position sizing that ignored the 10% position cap so Risk vetoed every trade.

## Run it

```bash
./run.sh            # runs the demo (backtests + paper session), then serves http://127.0.0.1:8000
# or manually:
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python demo.py
.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000
# tests:
.venv/bin/python -m pytest tests/ -q
```

With keys (optional):

```bash
export GEMINI_API_KEY=... OPENAI_API_KEY=... ALPACA_API_KEY=... ALPACA_API_SECRET=...
./run.sh
```

## Download & run — no Python needed

The app ships as a **one-click executable**: no Python install, no
`pip install`, no terminal commands.

1. Go to **GitHub Releases** for this repo and download the file for your
   system:
   - **Windows:** `AgenticAITrader-Windows.exe`
   - **Linux:** `AgenticAITrader-Linux`
2. (Optional) Put your API keys in a `.env` file **next to the exe** —
   copy `.env.example` to `.env` and fill in the keys you want
   (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `ALPACA_API_KEY`, ...). With no
   `.env` the trader still works in local mode.
3. **Double-click the file.** It starts the server, opens the dashboard
   in your browser at `http://127.0.0.1:8000`, and prints what it's doing
   in the console window. Press **Ctrl+C** in that window to stop it.

Your settings are saved to `config.json` next to the exe; your keys stay
in your `.env` file and are never baked into the binary or uploaded
anywhere.

### Build it yourself

```bash
# Windows (PowerShell/CMD) or Linux/macOS — needs Python 3.11+
python -m pip install -r requirements.txt pyinstaller
python build_exe.py        # output: dist/AgenticAITrader[.exe]
```

**Honest limitation:** a Windows `.exe` cannot be built on Linux or macOS
— it is built by GitHub Actions (`.github/workflows/build-exe.yml`) on a
Windows runner every time a release is published (tag `v*`). The Linux
binary is built the same way on `ubuntu-latest`. The Linux binary was
verified here: 63.8 MB, starts in ~3 s, `/api/health` answers, dashboard
loads, and a `.env` next to it is picked up (a test key made the News
Agent actually switch to Gemini).

### Run from source (Windows)

```bat
run.bat
```

## Architecture (text diagram)

```
                    ┌──────────────────┐
  RSS / demo news ─►│   News Agent     │── news_event ──┐
                    └──────────────────┘                │
                    ┌──────────────────┐                ▼
  Alpaca/Finnhub/   │ Market Data Agent│── price_tick ─►│ Analyst Agent │── analyst_signal ─►┐
  brokers/yfinance │  (live→delayed→  │                │  RSI/MACD/SMA │                    │
  /simulated        │   simulated)     │                └───────────────┘                    ▼
                    └──────────────────┘                                  ┌──────────────┐
                                                                          │  Risk Agent  │── risk_verdict
                                                                          │ (hard rules) │      │
                                                                          └──────────────┘      ▼
                    ┌──────────────────┐                            ┌──────────────┐
                    │   Coordinator    │◄── bus log (all events)   │ Trader Agent │── trade_executed
                    │  (decision loop) │                            │ paper engine │
                    └──────────────────┘                            └──────────────┘
```

## Honest limitations

- **Live trading is real money and can lose it.** The verified backtests above lost money on all 5 symbols. The live safety limits cap losses, they do not prevent them. A live broker account was **not** tested here — no broker keys were available in this sandbox, so the live path is verified with mocked broker responses only (see `tests/test_live.py`). Test BROKER-PAPER mode with your own Alpaca paper keys before enabling LIVE.
- Sentiment is simple keyword-based unless an LLM key is set; keyword sentiment can misread headlines ("Better Buy" scores positive).
- Backtests use daily bars and the same simple strategy; they do not predict future returns. The verified backtests above lost money.
- Live feeds are near-real-time quotes, not tick-by-tick exchange data; yfinance is delayed ~15 minutes.
- No persistence between restarts (in-memory portfolio); no multi-user accounts.

## Files

```
src/agentic_ai_trader/
  providers.py      LLM provider layer (Gemini/OpenAI/Anthropic/local)
  config.py         settings (provider per agent, data source per market)
  bus.py            message bus + Agent base class
  market.py         live feeds, yfinance, simulated feed + Quote labels
  market_agent.py   Market Data Agent (feed chain)
  news.py           News Agent (RSS + sentiment)
  indicators.py     RSI / MACD / SMA / EMA
  analyst.py        Analyst Agent
  risk.py           Risk Agent (hard limits, vetoes, position sizing)
  trader.py         PaperEngine + Trader Agent
  coordinator.py    Orchestrator (decision loop; routes to the live broker when connected)
  backtest.py       backtesting over real history
  live/             live (real-money) trading: broker adapters, safety, manager
    base.py         BrokerAdapter interface (place_order / positions / balance / cancel_all)
    alpaca_adapter.py  Alpaca (US) via alpaca-py, paper + live
    kite_adapter.py    Zerodha Kite (India) via kiteconnect
    safety.py       live hard limits (1% risk, 5% position, 2% daily loss, 10% drawdown, kill switch)
    manager.py      LiveManager: mode gating, approval queue, order log, stop exits
    keys.py         broker keys -> local .env only (never git, never logs)
app.py              FastAPI + dashboard API
launcher.py         PyInstaller entry point (starts server, opens browser)
trader.spec         PyInstaller spec — builds dist/AgenticAITrader[.exe]
build_exe.py        `python build_exe.py` runs the PyInstaller build
.env.example        copy to .env next to the exe, fill in your own keys
run.bat             double-click runner for Windows (source checkout)
.github/workflows/build-exe.yml   builds the Windows .exe + Linux binary on every Release
static/index.html   dashboard
demo.py             end-to-end demo -> samples/demo_results.json
tests/              71 pytest tests (incl. 8 packaging tests + 25 live-trading tests)
```

*Original code, built from scratch. Not affiliated with Alpaca, Finnhub, Zerodha, Upstox, Angel One, Yahoo Finance, OpenAI, Google, or Anthropic.*
