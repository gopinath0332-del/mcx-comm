# CLAUDE.md

MCX Crude Oil Mini opening range breakout: backtest and paper trading on Zerodha Kite prices. Rules and decisions are in `doc/CRUDE_OIL_MINI_ORB_STRATEGY.md`, layout and commands in `README.md`; read them first. The old gold engine was removed (last version: commit `50234a7`).

## Commands

- Tests: `./venv/bin/python -m pytest -q` (all offline, about 1 s). Run them after every change.
- Backtest: `./venv/bin/python scripts/backtest_crude_orb.py` (offline).
- `scripts/fetch_crude_data.py` and `scripts/paper_crude_orb.py` make read-only calls to Kite, except that the second sends orders when the live flag is on.
- On the Pi, `crude-paper.timer` runs paper trading on weekday evenings.

## Hard rules

- Order code lives only in `src/orb_live.py`, added on the user's request on 25 December 2026. It runs only with `CRUDE_LIVE_ORDER_PLACEMENT=true` in `.env`. Never switch that on, and never call Kite order APIs yourself: tests use a fake exchange.
- Never go back to the name `LIVE_ORDER_PLACEMENT`: the gold engine used it, and an old `.env` may still say true.
- Never read out or print `.env`. The access token is borrowed from the `nifty-strike-engine` `.env` (`NSE_ENV_PATH`) and is never generated here.
- `data/crude_paper/` is the only record of paper trading and `data/crude_live/` of live orders. Neither can be recreated. Never delete or edit them.
- `data/state.json` and `logs/trades.log`, where they still exist, are the old gold engine's position and trade records. Never delete or edit them.

## Things that aren't obvious

- `src/orb_strategy.py` is shared by the backtest and paper trading. After changing it, check that the backtest totals change only as intended.
- Paper results are recomputed from the recorded ticks, so changing the rules or `settings.yml` changes past paper results. `data/crude_paper/journal/` is a copy written each evening for MyTradeJournal; nothing reads it, and it keeps the old values.
- Kite fills untraded minutes with flat zero-volume candles; drop them before use.
- Kite reports `lot_size` 1 for Crude Oil Mini. The 10-barrel multiplier is in `settings.yml`.
- `config/settings.yml` holds every parameter; `config/settings.py` loads it with pydantic. Add new parameters there, not as constants.

## Conventions

- Rupee amounts in logs, Discord and CLI output use `rs()` from `src/formatting.py` (Indian grouping, `₹2,00,000`), never Python's `:,`.
- Logging goes through `src/logger.py` (`get_trade_logger` for trade events).
