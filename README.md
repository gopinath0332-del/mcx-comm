# mcx-comm: MCX Crude Oil Mini

Opening range breakout (ORB) strategy for MCX Crude Oil Mini futures, using Zerodha Kite prices. It backtests on stored candles and trades each evening on live prices. **`CRUDE_LIVE_ORDER_PLACEMENT` in `.env` sets the mode: `false` (default) is paper mode, `true` is live mode with real orders.**

## Strategy in short

- The high and low from 17:00 to 18:00 IST form the range.
- Buy when price trades above the high, sell short when it trades below the low. The stop is the other side of the range.
- Once price has moved in favour by more than the risk (+1R), the stop moves to entry + 9 points and the trade is held. There is no fixed target.
- After a stop-loss, one reversal trade is allowed. After a break-even exit, the day is over.
- Last entry one hour before square-off. Square-off 15 minutes before the market closes (23:15 in US summer time, 23:40 otherwise).

Full rules, assumptions and results: [doc/CRUDE_OIL_MINI_ORB_STRATEGY.md](doc/CRUDE_OIL_MINI_ORB_STRATEGY.md).

## Setup

```bash
python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
cp .env.example .env      # set NSE_ENV_PATH and DISCORD_WEBHOOK_URL
./venv/bin/python -m pytest -q
```

The Kite access token comes from `nifty-strike-engine` through `NSE_ENV_PATH`. Its morning login skips NSE holidays: when MCX opens in the evening on such a day, run its `scripts/auto_login.py --force`.

## Backtest

```bash
./venv/bin/python scripts/fetch_crude_data.py      # read-only Kite download to ../backtest-data/crudeoilm-mcx
./venv/bin/python scripts/backtest_crude_orb.py    # offline, writes reports/crude_orb_breakeven/
./venv/bin/python scripts/backtest_crude_orb.py --exit target    # the 1:2 target instead of break-even, writes reports/crude_orb/
```

Run the download before each contract expires. Kite drops minute data at expiry.

The same signals with bought options (results in section 18 of the strategy document):

```bash
./venv/bin/python scripts/fetch_crude_options.py       # read-only, nearest option expiry; run before each one (15 January 2027 next)
./venv/bin/python scripts/backtest_crude_options.py    # offline, covers the January 2027 options, writes reports/crude_options/trades.csv
```

### On TradingView

[tradingview/crude_oil_mini_orb.pine](tradingview/crude_oil_mini_orb.pine) has the same rules for a longer history. Paste it into the Pine Editor on a 5-minute chart of `MCX:CRUDEOILM1!`. To check it, open the January 2027 contract instead and test 20 October to 24 December 2026. The Python engine on the same 5-minute candles gives 69 trades, -147 points and -₹6,378 with the target, and 68 trades, +609 points and +₹1,249 with break-even at 8 points (both at the script's 0.044% cost per side).

## Evening trading on the Raspberry Pi

`crude-orb.timer` starts `scripts/trade_crude_orb.py` at 16:50 on weekdays. It follows live prices, sends Discord messages, and stops after square-off.

After square-off it saves the evening's trades in `data/crude_orb/journal/<date>.json`, with the fields that MyTradeJournal's trade form saves, and sends one detailed Discord message: the evening's totals, then the details and journal entry of each trade, then the overall figures since the first evening. An evening without trades gets the short summary. Nothing is sent to MyTradeJournal's database.

**Paper lots:** at 18:00 the run sets the evening's lots from the ATR (14 candles of 1 hour): `risk_pct` (1%) of the capital divided by the ATR in rupees, half the ATR for options, rounded down. Futures and options each start with `initial_capital` (₹1,00,000) and add their own earlier results. The lots are stored with the evening, so later changes of settings do not alter past results. With 0 futures lots there is no futures paper trade that evening. Live orders ignore all this and use `lots` (1).

**Options paper test:** in paper mode the run also buys the at-the-money Crude Oil Mini option on paper at every signal (call for a long, put for a short) and sells it when the futures trade ends. It uses the real order book at that moment for all its lots, stored in `data/crude_orb/options/<date>.json`. After an evening with trades a second Discord message compares it with the future per lot, and `reports/crude_orb_daily/option_trades.csv` has every trade. It never changes the futures result, and it is off in live mode.

```bash
./deploy/setup_pi.sh                                   # first installation, from /home/pi/mcx-comm
./restart.sh                                           # start or restart, also after a git pull
./stop.sh                                              # stop until the next ./restart.sh
systemctl list-timers crude-orb.timer                # next start
sudo journalctl -u crude-orb -f                      # follow a run
.venv/bin/python scripts/trade_crude_orb.py --report   # rebuild reports/crude_orb_daily/
.venv/bin/python scripts/view_logs.py                  # logs/crude_orb (--trades, --errors, --follow)
```

## Live trading

Off by default. The same evening run sends real orders (MIS, 1 lot) when `.env` contains:

```text
CRUDE_LIVE_ORDER_PLACEMENT=true
```

The flag is read when the run starts, so change it before 16:50. The name differs from the old gold engine's `LIVE_ORDER_PLACEMENT` on purpose: that line has no effect here. The daily report continues in live mode, but its prices are the strategy's estimates and are labelled so. Real fills arrive in the messages that start with LIVE, and every live order is written to `data/crude_live/`.

**Not yet proven with real money.** It has only been tested against a fake exchange. Before the first live evening:

1. Register the Pi's static IP with Zerodha. API orders are refused without it.
2. Keep enough margin for 1 lot in MIS.
3. Do not trade the same contract in MIS by hand, and do not cancel the program's orders.
4. Set the flag on one machine only. Two machines would each send the orders.
5. Watch the first trades in Kite: a filled entry must be followed within seconds by a stop order in the order book.

Switching the flag off during a trade blocks new entries only. The open trade is still managed to its end. Details: section 12 of the strategy document.

## Layout

| Path | Contents |
|---|---|
| `config/settings.yml` | All strategy parameters |
| `config/mcx_calendar.yml`, `config/mcx_charges.yml` | Holidays and half days (add each new year), charge rates |
| `src/orb_strategy.py` | The rules, shared by backtest and the evening run |
| `src/orb_session.py` | Day times, opening range, trade table |
| `src/orb_day.py` | One evening on live prices, and restart recovery |
| `src/orb_journal.py` | Journal entries and the end-of-day Discord message |
| `src/orb_options.py` | Options paper test beside the evening run, reads quotes only |
| `src/orb_live.py` | Real orders, the only file with order code |
| `src/orb_report.py` | Metrics and HTML report |
| `data/crude_orb/` | Recorded prices, day records and journal entries (not in git) |
| `tradingview/` | The rules as a TradingView strategy, and `crude_oil_mini_ema_supertrend.pine`, a separate EMA + Supertrend idea for backtests only |
| `data/crude_live/` | Record of every live order (not in git) |

The earlier gold strategy was removed on 25 December 2026. Its last version is in git commit `50234a7`.
