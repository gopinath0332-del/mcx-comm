# CLAUDE.md

Live trading engine for MCX GOLDPETAL futures on Zerodha Kite. It is a Python port of `pine/gold.pine`. Strategy, config and layout are in `README.md`; read it first.

## Commands

- Tests: `./venv/bin/python -m pytest -q` (all offline, about 1 s). Run them after every change.
- Run the engine: `./venv/bin/python main.py`. It talks to the real broker, so don't start it unless asked.
- On the Pi it runs as the systemd unit `mcx-comm` (`restart.sh`, `stop.sh`, `deploy/`).

## Real money: hard rules

- `LIVE_ORDER_PLACEMENT=true` in `.env` places real MCX orders. Never change it, and never run anything that calls Kite order APIs, unless the user asks.
- These scripts hit the live Kite API: `scripts/verify_live_pipeline.py` and `scripts/check_last_signals.py`. `scripts/sync_state.py --set/--clear` rewrites the live position state. Ask before running them.
- `data/state.json` is the crash-recovery record of the open position. Never delete or hand-edit it. `logs/trades.log` is the trade audit trail.
- Never read out or print `.env`. The access token is borrowed from the `nifty-strike-engine` `.env` (`NSE_ENV_PATH`) and is never generated here.

## Things that aren't obvious

- Signals are computed on the **GOLD** back-adjusted continuous series (`signal_instrument_prefix`, `stitch_back_adjusted_candles` in `src/candle_builder.py`). Orders go to the **GOLDPETAL** contract (`instrument_prefix`). Don't mix them up.
- Indicators run on Heikin-Ashi candles built from 1H OHLC, not raw candles. Any change to the strategy logic must still match `pine/gold.pine` bar for bar.
- `config/settings.yml` holds every non-secret parameter; `config/settings.py` loads it with pydantic. Add new parameters there, not as constants.
- The engine polls REST once an hour. There is no WebSocket, and that is deliberate.
- The expiry guard force-exits about 8 days before expiry to avoid MCX physical-delivery tender.

## Conventions

- Rupee amounts in logs, Discord and CLI output use `rs()` from `src/formatting.py` (Indian grouping, `₹2,00,000`), never Python's `:,`.
- Logging goes through `src/logger.py` (`get_trade_logger` for trade events).
