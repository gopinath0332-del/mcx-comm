# Crude Oil Mini: Opening Range Breakout (ORB) strategy

**Status: approved on 25 December 2026. Phase 2 backtest built the same day on the data Kite has. Fyers history (D1) comes later. Results and commands: section 16.**

Source requirement: [Crude_Oil_Mini_Requirement](Crude_Oil_Mini_Requirement). Researched on 25 December 2026.

## Read this first

Three facts found during research change the plan.

1. **Zerodha cannot supply the history this backtest needs.** Kite gives minute candles only for contracts that are still listed. For expired contracts it gives daily candles only [S1, S2]. Kite alone therefore covers roughly 8 to 9 trading days of the current front contract (January 2027), depending on the exact December expiry, which is far too few to judge a strategy.
2. **The winter close is 23:55, not 23:50.** The requirement says 23:50. Zerodha's bulletin for 2 November 2026 says 23:55 [S3].
3. **Zerodha closes MIS (intraday) positions 10 minutes before the market close** [S3, S4]. That is earlier than the 5-minute buffer in the requirement, so the two cannot be used together.

### Decisions

| # | Decision | Choice | Why it matters |
|---|---|---|---|
| D1 | Where does 1-minute history of expired contracts come from? | **Decided:** use what Kite has now. Fyers expired F&O API later, once your account is open (section 7) | Kite's history is too short to judge the strategy |
| D2 | Product type and square-off buffer | **Decided:** MIS, out 15 minutes before close (23:15 or 23:40) | Zerodha's own square-off then acts as a second safety net |
| D3 | After a take-profit, may the strategy trade again that day? | **Decided:** no, the day is finished | Your section 6 forbids an automatic opposite entry but does not define a new signal |
| D4 | Last time a new entry is allowed | **Decided:** 1 hour before square-off (22:15 or 22:40) | A later trade has little time to reach a 1:2 target |
| D5 | Backtest starting capital and slippage | **Decided:** ₹1,00,000. Slippage stays at the proposed 1 tick per fill | Affects drawdown % and net P&L |
| D6 | Profit exit | **Decided on 25 December 2026:** once price passes +1R, the stop moves to entry + 9 points and the trade is held until square-off. This replaces the 1:2 target, which stays available as `profit_exit: target` | A fixed target cuts the few big trend days short (section 16) |

All are settings, not fixed code. Where later sections describe a target, they describe `profit_exit: target`; the break-even stop takes its place in the same steps.

### Where this differs from your requirement

| Requirement | This design | Reason |
|---|---|---|
| Winter close 23:50 | 23:55 | Official time |
| 5-minute square-off buffer | 15 minutes | Must act before Zerodha's own MIS square-off (D2) |
| Take-profit held at Zerodha if possible | The program watches the target. Only the stop rests at the exchange | Two resting exits can both fill (section 12) |
| At square-off, cancel protective orders, then send a market order | Change the resting stop into the exit order | The position is never left without an exit order, and no double fill |
| Lot size from the instrument master | Order quantity 1, with a 10-barrel multiplier kept in the contract file and checked | Kite reportedly shows lot size 1 for MCX (section 5) |

---

## 1. Strategy overview

The high and low of the 17:00 to 18:00 IST candle form a range. After 18:00, the first price to cross out of that range sets the direction. The opposite side of the range is the stop. Once price has moved in favour by more than the risk (+1R), the stop moves to break-even and the trade is held (D6). If the original stop is hit, the strategy may reverse once. Everything is closed the same evening.

| Setting | Value |
|---|---|
| Instrument | MCX Crude Oil Mini futures (`CRUDEOILM`) |
| Contract | 10 barrels, tick ₹1 per barrel, so 1 point = ₹10 per lot [S5] |
| Range | 17:00:00 to 17:59:59 IST |
| Entry, stop, break-even stop | Intrabar cross, never candle close |
| Profit exit | From +1R, stop at entry + 9 points, then hold. No fixed target |
| Direction | Long and short |
| Size | 1 lot |
| Maximum entries per day | 2, including a reversal |
| Overnight positions | Never |

**What must go right.** Costs come to about 8 points per round trip (section 11). Ignoring evening square-offs, the win rate needed to break even is `(1 + cost ÷ risk) ÷ 3`:

| Range (risk) in points | 30 | 40 | 60 | 80 | 100 |
|---|---|---|---|---|---|
| Break-even win rate | 42.2% | 40.0% | 37.8% | 36.7% | 36.0% |

Narrow ranges are at a clear disadvantage. Wide ranges have a different problem: the target may be too far to reach before the close, so many trades may end as square-offs. The report will show both.

## 2. Entry and exit rules

Notation: `H` = range high, `L` = range low, one tick = ₹1.

**One definition of "cross" is used everywhere.** A level is crossed when a trade prints strictly beyond it. Touching the level is not a cross.

| Event | Condition | Exact price that triggers it |
|---|---|---|
| Long entry | Price crosses above `H` | `H + 1` or higher |
| Short entry | Price crosses below `L` | `L − 1` or lower |
| Long stop | Price crosses below `L` | `L − 1` or lower |
| Short stop | Price crosses above `H` | `H + 1` or higher |
| Long target `T` | Price crosses above `T` | `T + 1` or higher |
| Short target `T` | Price crosses below `T` | `T − 1` or lower |

With the break-even exit (D6) there is no target. For a long with entry fill `E` and risk `R`:

| Event | Condition | Exact price that triggers it |
|---|---|---|
| Stop moves to break-even | Price crosses above `E + R` | `E + R + 1` or higher |
| Break-even exit | After that, price crosses below `E + 9` | `E + 8` or lower |

A short mirrors this. The day is over after a break-even exit; there is no reversal.

Consequences:

- A long's stop and the reversal short trigger on the same event. The exit always comes first, then the new entry.
- No entry is possible before 18:00:00, when the range is final.
- If the first trade after 18:00 is already beyond `H` or `L`, that is a valid cross. The entry is at that price, not at the level.
- If `H = L`, there is no range and no trade that day.

Exit priority: **EOD square-off, then stop, then target.**

## 3. Trading session and timezone

All times are Asia/Kolkata. The trading date is the date on which the MCX session opens. MCX sessions do not cross midnight today, but sessions are stored as start and end timestamps, so one that did would still belong to its opening date.

### Closing time

MCX follows US daylight saving time.

| US clock | MCX non-agri close |
|---|---|
| Daylight saving (about mid-March to early November) | 23:30 |
| Standard time | 23:55 |

The program derives the close by asking whether New York is on daylight saving time that evening. This was checked against all known switch dates: 3 November 2025, 9 March 2026 and 2 November 2026, and the announced last winter date, 12 March 2027. All match [S3, S6, S7].

A file, `config/mcx_calendar.yml`, holds dated exceptions and always wins over the rule. It covers holidays, half days, special sessions and any revised hours. No free official machine-readable feed was found, so it is updated by hand from MCX circulars.

| Day type | Example | Treatment |
|---|---|---|
| Full holiday | 25 December 2026 | No trading |
| Morning closed, evening open from 17:00 | 24 November 2026 | Eligible. The range is then the first hour of the day, so these days are tagged and reported separately |
| Morning open, evening closed | 1 January 2026 | No 17:00 candle, so no trading |
| Muhurat or other special session | 8 November 2026 | No trading unless added to the calendar explicitly |

Zerodha's page lists four full MCX holidays from now to the end of 2027: 25 December 2026, 26 January, 26 March and 29 October 2027 (with a Muhurat session) [S8]. The 2027 half days are now in `config/mcx_calendar.yml`: the evening of 1 January is closed, and seven days open only at 17:00 (section 17).

**Fail-safe:** in live trading, if the current year's calendar is not marked as confirmed, the program makes no entries and sends an alert.

### Daily timeline (with D2 and D4)

| Step | Close 23:30 | Close 23:55 |
|---|---|---|
| Contract and calendar chosen | before 17:00 | before 17:00 |
| Range forms | 17:00 to 18:00 | 17:00 to 18:00 |
| Entries allowed | 18:00 to 22:15 | 18:00 to 22:40 |
| Forced square-off | 23:15 | 23:40 |
| Zerodha's MIS square-off | 23:20 | 23:45 |

## 4. Futures contract selection and rollover

1. Take all `CRUDEOILM` futures with their expiry dates.
2. Days remaining = expiry date − trading date, in calendar days.
3. Choose the nearest expiry with **more than 3** days remaining.
4. Fix that contract for the whole trading day.

"Current-month contract" is read as "nearest expiry", because these contracts expire around the 17th to 21st, not at month end.

**Worked example.** The January contract expires on Tuesday 19 January 2027 [S5]. On Friday 15 January it has 4 days left, so it is still traded. On Monday 18 January it has 1 day left, so the February contract is traded.

**No artificial price jumps.** The range, entry, stop, target and exit of a day all come from the same contract, and nothing is held overnight. Prices of two contracts are never compared, so no back-adjustment or continuous series is used.

If no contract has more than 3 days left, or the expiry is unknown, there is no trade. It never falls back to a near-expiry contract.

The contract is cash settled [S5], so there is no delivery risk of the kind GOLDPETAL has.

## 5. Position sizing

Fixed at 1 lot, configurable. Risk is not capped in rupees, so the loss varies with the range. A 60-point range risks about ₹600 per trade plus costs. The worst normal day is two full stops, about twice that. Gaps can make it larger.

**Quantity trap.** Kite reportedly counts MCX orders in lots and shows `lot_size = 1` for every MCX instrument, although one lot here is 10 barrels [S10]. The requirement asks for the lot size from the instrument master, but that field probably cannot supply it. The design therefore keeps two separate values:

- **Order quantity:** 1 (lots).
- **P&L multiplier:** 10 barrels, stored per contract with its source. The program stops if the instrument master shows a value that contradicts it.

Mixing these up would make orders or P&L wrong by a factor of 10.

## 6. Stop-loss and take-profit calculations

- Long: stop = `L`, risk = entry fill − `L`, target = entry fill + 2 × risk.
- Short: stop = `H`, risk = `H` − entry fill, target = entry fill − 2 × risk.

The entry fill is the actual price including slippage. A gap entry therefore has more risk and a further target. Targets are fixed at entry and never moved. If an average fill is not on a tick, the target is rounded to the tick further from entry.

| Example: H = 5,000, L = 4,970, slippage 1 tick | Long | Short |
|---|---|---|
| Trigger | 5,001 | 4,969 |
| Fill | 5,002 | 4,968 |
| Stop level | 4,970 | 5,000 |
| Risk | 32 | 32 |
| Target (`profit_exit: target`) | 5,066 | 4,904 |
| Break-even starts beyond (D6) | 5,034 | 4,936 |
| Break-even stop (D6) | 5,011 | 4,959 |

## 7. Historical data requirements

**What is needed:** 1-minute candles (open, high, low, close, volume) of each individual contract for the days it was the chosen contract, from 17:00 to the close, plus expiry dates.

**What exists:** the shared folder `../backtest-data/` has no crude oil data. `gold-mcx/` is the only MCX history there.

**Sources compared (D1):**

| Option | What it gives | Problem |
|---|---|---|
| Kite Connect | Minute data for listed contracts | Roughly 8 to 9 usable days. Older dates of a listed contract are from when it was a thinly traded far month, which breaks the contract rule |
| **Fyers expired F&O API** (proposed) | 1-minute candles of expired contracts, up to 100 days per request. MCX history starts on 11 October 2018 [S11]. **Standard (free):** last 2 years, 10 requests a day. **Prime (₹499 a month + GST):** the full history [S21] | You need an account. In 2026 users found MCX data missing for some months, since reported fixed [S12], so coverage must be checked |
| Paid data vendor | Possibly longer history | Cost and coverage not checked |
| Save Kite data from now on | Clean data for the exact feed used live | Useful sample only after many months |

One request per monthly contract is enough. The mini contract was relaunched in March 2023, which sets the earliest useful date.

| Plan | Period | Contracts (about) | Trading days (about) |
|---|---|---|---|
| Standard, free | Last 2 years | 24 | 500 |
| Prime for one month, ₹499 + 18% GST = ₹588.82 | March 2023 to now | 45 | 940 |

Proposed: do the trial below on Standard, and pay for one month of Prime only if the data passes.

**Trial before relying on it:** download one recent expired contract, one from early 2025 (near the 2-year limit), and one live contract from both Fyers and Kite. Compare the 17:00 range and the times of crosses. If they disagree materially, stop and report.

**Whatever you choose, start saving Kite minute data early in Phase 2.** January contract data becomes unavailable after 19 January 2027.

**Storage:** `../backtest-data/crudeoilm-mcx/1min/`, one file per contract (for example `CRUDEOILM27JANFUT.csv`), with a `contracts.csv` holding expiry, multiplier, tick size and source. Each new dataset gets a row in that folder's README.

**Download rule:** read what is on disk, work out missing dates from the calendar, fetch only those, and append. Existing rows are never overwritten by shorter or different data.

**Checks on every trading day:**

| Problem | Action |
|---|---|
| Fewer than 45 of the 60 range minutes had trades | Skip the day and list it. Kite fills untraded minutes with flat zero-volume candles, and these are ignored everywhere |
| Impossible candle (high below low, zero price) | Skip the day and list it |
| Gap over 5 minutes while a trade is open | Keep the trade and flag it |
| No candles near the close | Use the last price before the deadline and flag it |
| Candles after the expected close | Flag a calendar error |

A missing minute can simply mean nobody traded, so gaps are reported and not filled with invented prices.

## 8. Intrabar execution logic

The 1-hour candle only defines the range. After 18:00 the engine walks through 1-minute candles in order. At any step it knows only the current and earlier candles. Kite stamps candles at their start, so the 17:59 candle is the last one in the range.

Prices are recorded in two parts: the **reference price** (the level or gap price) and the **fill** (reference plus slippage against us).

| Event | Reference price |
|---|---|
| Entry or stop, normal | Trigger price from section 2 |
| Entry or stop, candle opens beyond the trigger | That candle's open (worse) |
| Target, normal | The target level |
| Target, candle opens beyond it | The target level (no credit for the better price) |
| EOD square-off | Close of the last 1-minute candle that ended by the deadline |

### When one candle crosses several levels

One-minute candles do not show the order of prices inside the minute. The rules are:

| Case | Rule | Flag |
|---|---|---|
| Candle opens beyond a level | That level was crossed first. This is known | none |
| Flat, and one candle crosses both `H` and `L` from inside the range | Order unknown. Use finer data if available. Otherwise follow both paths (long, stopped, now short; and short, stopped, now long). The second position is still open when the candle ends. Continue each path from the next candle and book the **worse** day | `AMBIGUOUS_ENTRY` |
| In a trade, one candle crosses both stop and target | Assume the stop came first. If a reversal is allowed, it is stopped too, because price must then have crossed the whole range to reach the old target | `AMBIGUOUS_EXIT` |
| Entry and target in the same candle, stop not crossed | Target counts. Price must pass the entry to reach it | none |
| First trade already open before this candle, the candle opens inside the range and crosses both `H` and `L`, but not the target | The first trade is stopped. Whether the other side was crossed before or after is unknown, so assume after: the reversal is stopped too | `AMBIGUOUS_REVERSAL` |

"Entry and stop in the same candle" is the second case, because the stop is the opposite side of the range.

Booking the worse result does not use future information to choose trades. It only makes the accounting pessimistic. The report states how many trades were flagged and shows results with and without them.

**This is not tick-level accuracy**, and the report will say so. The engine reads a stream of price events, so second or tick data can replace minute candles later without changing the strategy rules.

## 9. Multiple signals and reversals

Each day follows this sequence:

```text
WAIT_RANGE --18:00--> ARMED (both sides)
ARMED --cross H--> LONG        ARMED --cross L--> SHORT
LONG/SHORT --target or break-even stop--> DONE      (D3, D6)
LONG/SHORT --stop, first trade--> reverse, once
LONG/SHORT --stop, second trade--> DONE
any state --square-off time--> flat, DONE
```

- **After a stop on the first trade:** exit, confirm the position is zero, then enter the opposite side. The first direction is not tried again.
- **If the stop is hit after the last entry time:** exit only, no reversal.
- **After a target or a break-even exit:** finished for the day (D3, D6).

**Alternative considered for D3 and rejected:** after a target, allow one new trade only if a full 1-minute candle closes back inside the range and price then crosses either side. This can enter long after a winning short, which is close to what the requirement warns against. That is why it was rejected.

**How the limit of 2 is counted:**

| Event | Counts as an entry? |
|---|---|
| Entry filled, fully or partly | Yes |
| Reversal filled | Yes, it is the second entry |
| Order rejected, or cancelled with nothing filled | No, but there is no retry for that signal, and two failures stop the day |
| Exit orders | No |

## 10. Backtesting methodology

For each eligible day: choose the contract, check data quality, build the range, walk the minutes, force the position flat, then record the trade.

**No look-ahead:** the range is used only from 18:00, contract choice uses only the date and known expiry dates, and each candle is processed once.

**No tuning on the result.** The rules here are fixed before the first run. The report shows each year separately. If parameters are changed later, the most recent part of the history must be kept aside for a final check.

**Planned structure for Phase 2:**

| File | Purpose |
|---|---|
| `config/settings.yml` (new `crude_orb:` section), `config/settings.py` | All parameters, as project rules require. |
| `config/mcx_calendar.yml`, `src/mcx_calendar.py` | Sessions, holidays, closing times |
| `config/mcx_charges.yml`, `src/charges.py` | Dated charge rates and the calculation |
| `src/orb_strategy.py` | Rules only. No data access and no orders, so live trading can share it |
| `scripts/fetch_crude_data.py` | Finds and downloads missing data |
| `scripts/backtest_crude_orb.py` | Runs the backtest |
| `src/orb_report.py` | Metrics, CSV and HTML |
| `tests/test_orb_*.py`, `tests/test_mcx_calendar.py`, `tests/test_charges.py` | Offline tests |
| `reports/crude_orb/` | HTML report and trade CSV. The project has no reports folder yet |

**Reused:** `ContractSelector` (its rule with a cutoff of 3 days equals section 4, but it needs an as-of date and must not use its near-expiry fallback), `build_authenticated_kite`, `get_settings`, `rs()` and `inr()`, and the logger.

**Not reused:** the gold engine's `OrderManager` and `LotSizer` (since removed, last version in commit `50234a7`). They assumed NRML, ATR sizing and gold, and `OrderManager` treated an order that is still pending as filled.

**Tests will cover:** entry on both sides, touch without cross, gap entry, stop, target, each of the three ambiguous-candle rules in section 8, reversal, no trade after a target, the 2-entry limit, rollover at 4 and 3 days, closing time on each switch date, half days, missing candles near the close, charges against the worked example below, and that no position is ever open after the session.

## 11. Trading costs and charges

Zerodha commodity futures rates, checked on 25 December 2026 [S13]:

| Charge | Rate | Calculated on |
|---|---|---|
| Brokerage | 0.03% or ₹20, whichever is lower | Each executed order |
| MCX transaction charge | 0.0021% | Both sides |
| CTT (non-agri) | 0.01% | Sell side only |
| SEBI fee | ₹10 per crore | Both sides |
| Stamp duty | 0.002% | Buy side only |
| GST | 18% | Brokerage + transaction charge + SEBI fee |

Rates are stored with start dates. The transaction charge was 0.0026% before 1 October 2024 [S14], which matters for history before that date. Earlier values of the other rates were not verified, and the current ones will be used and marked as assumptions.

**Worked example:** 1 lot at ₹7,500 (value ₹75,000), one round trip.

| Item | Amount |
|---|---|
| Brokerage, 2 orders | ₹40.00 |
| Transaction charge | ₹3.15 |
| SEBI fee | ₹0.15 |
| CTT | ₹7.50 |
| Stamp duty | ₹1.50 |
| GST | ₹7.79 |
| **Charges** | **₹60.09 (6.0 points)** |
| Slippage, 1 tick × 2 fills | ₹20.00 (2.0 points) |
| **Total cost** | **₹80.09 (8.0 points)** |

Slippage of 1 tick is an assumption, not a measurement. Breakouts and stops often fill worse, so the report will also show results at 0, 1, 2, 3 and 5 ticks.

Always reported separately: gross P&L (reference prices), slippage, brokerage, exchange and statutory charges, net P&L.

Not included: income tax, the Kite Connect subscription, and Zerodha's ₹50 + GST fee if its own square-off is triggered [S4].

## 12. Zerodha order execution architecture

**Built on 25 December 2026 in `src/orb_live.py`, off by default, and tested only against a fake exchange.** It is switched on with `CRUDE_LIVE_ORDER_PLACEMENT=true` in `.env`. What was built differs from the design below in these points:

| Topic | As built |
|---|---|
| Order types | Entries and exits are limit orders priced 1% through the market, and the stop is a stop-limit with the same allowance. No market or stop-market order is used, so `market_protection` is not needed |
| Early exit | The stop is modified into a limit that fills at once. If that is refused or ignored, it is cancelled and a new exit is sent |
| Target | Follows the strategy's estimated fill, not the real fill, so a restart repeats the same decisions. The difference is a few points |
| Break-even (D6) | The program watches the level and then turns the resting stop into the exit, as for a target. The order at the exchange stays at the range stop, so if the program or its connection fails after +1R, only the range stop protects the trade |
| Old signals | An entry signal older than 60 seconds, or the first price after a feed interruption, is not traded |
| Stop filled on a price the feed did not show | The live trade is over. A reversal follows only when the feed shows the cross |
| Recovery | Each order has a tag and is written to `data/crude_live/` before it is sent. Kite's order book decides what happened. No tag is sent twice |
| Margin | Not checked beforehand. Zerodha rejects the entry and an alert is sent |

Still to verify with real orders: that a stop-limit can be modified into a limit on MCX (the cancel path covers a refusal), and that order quantity is in lots.

### Can Zerodha hold both exits?

| Method | Result |
|---|---|
| Bracket order | Not available. The installed Kite client (5.2.2) has no bracket order type, and Zerodha's forum says they are deprecated [S15] |
| GTT OCO (stop and target, one cancels the other) | **Not proven for the API on MCX.** Kite's app now offers GTT on MCX [S16], and Zerodha's trailing-stop page lists MCX and OCO [S17]. Developer forum posts from 2025 say it was unavailable [S15]. It works for CNC, NRML and MTF, not MIS [S18] |
| Separate stop and target orders | **Rejected.** Both can fill before one is cancelled, leaving a new unwanted position |
| **One exit order that changes role** (proposed) | One stop order rests at the exchange. If the target is reached, the program modifies that same order into an immediate exit |

### Proposed flow

1. The program watches live ticks and detects the cross.
2. It places the entry order.
3. When the fill is confirmed, it immediately places one stop order at the exchange for the **filled** quantity.
4. It watches for the target. On a cross, it **modifies the stop order** into a market order with protection. There is never a second exit order, so exits cannot fill twice.
5. After any exit, it reads orders and positions from Zerodha and continues only when the quantity is zero.
6. If this was the first stop, it then places the reversal entry.

If the program or its connection fails, the stop stays at the exchange. The target does not, because it depends on the program. That is the price of removing the double-fill risk. GTT OCO would keep both at Zerodha, but it is a trigger on Zerodha's servers that then sends an order, not an order resting at the exchange, and it requires NRML.

### Failure handling

| Event | Action |
|---|---|
| Entry partly filled | Protect the filled quantity at once and cancel the rest |
| Entry rejected | Alert, no retry for that signal |
| Stop order rejected | Close the position at once and alert |
| Modification rejected | Read the order's state. If the stop already filled, finish. Otherwise the stop still protects, so retry |
| Order status unknown | Never assume filled. Read orders and positions first |
| Restart during a trade | Rebuild from its own state file and Zerodha's positions, and confirm the stop exists |
| Tick feed stale | No new entries. The stop remains. Alert |

### EOD square-off

At the deadline, whatever the strategy state:

1. Block new entries and cancel any pending entry.
2. Modify the resting stop into an immediate exit. If there is none, send one exit order.
3. Read positions from Zerodha. If quantity remains, retry for that quantity only.
4. Cancel leftover orders and confirm that quantity and open orders are both zero.
5. If still open 3 minutes after the deadline, send an urgent alert that repeats.

**D2 options (MIS chosen):**

| | MIS, 15-minute buffer (chosen) | NRML, 5-minute buffer (as in the requirement) |
|---|---|---|
| Square-off | 23:15 or 23:40 | 23:25 or 23:50 |
| If the program fails | Zerodha normally closes it at 10 minutes before close | Position is carried overnight |
| GTT OCO possible later | No | Perhaps |
| Cost | 10 minutes less trading | Breaks your non-negotiable rule on failure |

Zerodha says it has no obligation to square off [S4], so MIS is a backstop and not a guarantee.

### Account and process

- The gold engine was removed from this project on 25 December 2026. Other engines on the same account can still use the margin crude needs, so check margin before each entry.
- Since 1 April 2026, API orders must come from a registered static IP [S19].

### To verify before live trading

| Item | Status | How |
|---|---|---|
| Market and stop-market orders on MCX need a `market_protection` value | Zerodha says unprotected ones are rejected. Scope for commodities is conflicting [S20] | Zerodha support, then one supervised order |
| Stop-market orders are accepted for MCX futures through the API | Not confirmed | Same. Fallback: stop-limit with a wide limit |
| A stop order can be modified into a market order on MCX | Not confirmed | Same. Fallback: cancel, confirm cancelled, then exit |
| GTT OCO through the API on MCX | Conflicting | Zerodha support |
| Number of WebSocket connections shared with your other engines | Not checked | Kite documentation |
| Order quantity is in lots | One third-party source | Instrument dump and Kite margin API |

### Backtest compared with live

| Topic | Backtest | Live |
|---|---|---|
| Price path | 1-minute candles, pessimistic when unclear | Real ticks |
| Entry | Level plus fixed slippage | Delay, spread and variable slippage |
| Reversal | Instant | Exit must be confirmed first, so later and possibly worse |
| Fills | Always complete | May be partial, rejected or price-limited |
| Range | Historical candles | Built from ticks, checked against Kite's candle |
| Charges | Calculated | Contract note |

## 13. Edge cases and assumptions

| Case | Treatment |
|---|---|
| Price only touches `H` or `L` | No trade |
| No cross all evening | No trade |
| Stop hit by a gap | Fill at the gap price. The loss exceeds 1R |
| Circuit limit or trading halt | Backtest: exit at the next traded price and flag. Live: alert, since no exit may be possible |
| Neither stop nor target by the deadline | Exit reason `EOD_SQUARE_OFF` |
| Trade open when data ends | Close at the last price of that day and flag it |
| Halt still in force at the close | The one case where "never overnight" cannot be guaranteed by any design |
| US inventory report (Wednesday, 20:00 or 21:00 IST) | Traded normally. No filter requested |
| The fixed 17:00 range and US clock changes | The range is one hour further from the US open in winter. Results are shown for both periods |

## 14. Performance metrics

**Overall:** initial capital, trades, wins, losses, win rate, gross profit, gross loss, total charges, net profit, total and average points, profit factor, expectancy, maximum drawdown and its period, longest winning and losing runs, average and largest win and loss.

**Breakdowns:** long and short, first breakout direction, first trade and reversal, month, year, contract, trades per day, summer and winter closing time, half days, range size.

**Exits:** share by stop, target and EOD. For EOD exits: count, total and average P&L, and the largest move for and against the trade before square-off.

**Costs and quality:** charges as a percentage of gross profit, slippage sensitivity, flagged trades, skipped days with reasons.

**Outputs in `reports/crude_orb/`:**

- One self-contained HTML file with configuration, date range, summary, equity curve, drawdown, monthly P&L, long and short comparison, full trade list and data-quality notes. Charts are embedded, so it opens offline.
- One CSV of all trades: contract, times, prices, stop, target, points, gross P&L, each charge, slippage, net P&L, exit reason, flags.

All rupee amounts use Indian grouping through `rs()`.

## 15. Limitations and risks

1. **Data is the largest risk.** If D1 fails, there is no meaningful backtest. A few weeks of Kite data would test the code, not the strategy.
2. **Limited history.** Even March 2023 onward covers only a few market conditions.
3. **Costs are large for this contract size.** ₹20 per order weighs heavily on 10 barrels.
4. **Slippage is assumed.** Real breakout fills may be worse, mainly around news.
5. **One-minute candles hide the order of prices.** Flagged trades are booked pessimistically, and the true result is unknown.
6. **False breakouts are expensive.** A stop followed by a failed reversal loses about twice the range plus two sets of costs.
7. **Thin trading in the mini contract** can produce candles unlike what a live order would get. Volume at entry is recorded.
8. **The break-even stop and the target depend on the program running** (section 12).
9. **Rules change.** Trading hours, charges, API order rules and contract terms were checked only on the date above.
10. A profitable backtest does not mean live trading will be profitable.

---

## Sources

Zerodha, MCX-related and broker pages. `kite.trade` pages block automated reading, so items marked † come from search excerpts and not from the full page.

- S1 † [Kite historical data documentation](https://kite.trade/docs/connect/v3/historical/)
- S2 † [Forum: MCX futures history, daily candles only](https://kite.trade/forum/discussion/11025/historical-data-commodities-futures-how-far-back-available)
- S3 [Zerodha: hours from 2 November 2026](https://zerodha.com/marketintel/bulletin/459705/revision-in-commodity-market-trading-hours-from-november-02-2026)
- S4 [Zerodha: auto square-off timings](https://support.zerodha.com/category/trading-and-markets/trading-faqs/market-sessions/articles/intraday-auto-square-off-timings)
- S5 Contract size, tick and cash settlement: [Dhan CRUDEOILM page](https://dhan.co/commodity/crude-oil-mini-futures-summary/). 2027 expiry dates: † [MCX circular 370/2026](https://www.mcxindia.com/docs/default-source/circulars/english/2026/june/circular---370---2026.pdf)
- S6 [Zerodha: hours from 9 March 2026](https://zerodha.com/marketintel/bulletin/441795/mcx-revision-in-trading-hours-from-march-09-2026)
- S7 † [Groww: hours from 3 November 2025](https://groww.in/blog/revision-in-mcx-trading-hours) and [Upstox: 2 November 2026 to 12 March 2027](https://upstox.com/announcements/revised-timings/mcx-and-nco-trading-hours-revised-due-to-daylight-saving-time-in-the-usa/)
- S8 [Zerodha holiday calendar](https://zerodha.com/marketintel/holiday-calendar/)
- S9 [MCX 2026 holidays with sessions, HDFC Securities](https://www.hdfcsec.com/mcx-holidays-list)
- S10 † [OpenAlgo pull request on Kite MCX quantity](https://github.com/marketcalls/openalgo/pull/1998)
- S11 [Fyers expired F&O data API](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-fo-data/)
- S12 [Fyers community: MCX 1-minute history](https://fyers.in/community/t/mcx-f-o-historical-1-minute-data-missing-apr-1-jun-29-2026/24549)
- S13 [Zerodha charges](https://zerodha.com/charges)
- S14 † [Zerodha: MCX transaction charge change, October 2024](https://support.zerodha.com/category/account-opening/resident-individual/ri-charges/articles/why-am-i-being-charged-higher-transaction-charges)
- S15 † [Forum: GTT for commodity options through the API](https://kite.trade/forum/discussion/15670/gtt-orders-for-commodity-options-goldm-using-api)
- S16 [Zerodha: GTT orders for MCX](https://zerodha.com/z-connect/business-updates/updates-for-commodity-traders)
- S17 [Zerodha: trailing stoploss, supported exchanges](https://support.zerodha.com/category/trading-and-markets/charts-and-orders/gtt/articles/trailing-stop-loss)
- S18 [Zerodha: GTT products and OCO](https://support.zerodha.com/category/trading-and-markets/charts-and-orders/gtt/articles/how-can-i-use-the-gtt-feature)
- S19 [Zerodha: static IP rule](https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip)
- S20 † [Zerodha: Kite Connect API FAQ](https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/kite-connect-api-faqs)
- S21 [Fyers: plans and rate limits](https://fyers.in/api-docs/v3/getting-started/plans-and-limits/) and [pricing](https://fyers.in/pricing)

## 16. Phase 2 results on Kite data

**This sample is too small to judge the strategy.** The table uses the 1:2 target (`--exit target`). 1 lot, ₹1,00,000 capital, 1 tick slippage per fill, 20 October to 24 December 2026.

| Sample | Days | Trades | Win rate | Net P&L | Profit factor |
|---|---|---|---|---|---|
| All usable days | 36 | 49 | 34.7% | -₹2,451 | 0.84 |
| Front month only (the contract rule in section 4) | 8 | 11 | 45.5% | +₹1,140 | 1.59 |

The other 28 days use the January 2027 contract before it became the front month. They are included because Kite has nothing else, and they are tagged in every output. Set `allow_far_month: false` in `config/settings.yml` to leave them out.

```bash
./venv/bin/python scripts/fetch_crude_data.py
./venv/bin/python scripts/backtest_crude_orb.py
```

The first command makes read-only calls to Kite and needs a fresh token. Run it before each contract expires. The second works offline and writes `report.html` and `trades.csv` to `reports/crude_orb_breakeven/`, or to `reports/crude_orb/` with `--exit target`.

### Exit test: Supertrend trail instead of the 1:2 target

Tested on 25 December 2026, not adopted. The Supertrend (1,1) line replaces only the target: the range stop and single reversal stay, the trail starts on the minute after entry, and a trail exit ends the day. The exit is an intrabar cross of the last finished candle's line. The 1-hour candle was chosen before the run because it is the strategy's timeframe; the others show sensitivity only. All 36 usable days:

| Profit exit | Trades | Win rate | Net P&L | Profit factor | Max drawdown | Net, front month only |
|---|---|---|---|---|---|---|
| Target 1:2 | 49 | 34.7% | -₹2,451 | 0.84 | ₹7,096 | +₹1,140 |
| **Supertrend, 60 min** | 49 | 26.5% | -₹471 | 0.97 | ₹7,064 | +₹1,640 |
| Supertrend, 15 min | 36 | 41.7% | +₹1,585 | 1.24 | ₹1,992 | +₹1,540 |
| Supertrend, 5 min | 37 | 21.6% | -₹585 | 0.90 | ₹3,290 | +₹800 |
| Supertrend, 1 min | 36 | 22.2% | -₹2,485 | 0.29 | ₹3,232 | -₹600 |

The 60-minute gain of ₹1,980 comes from one day: 2 November 2026 alone adds ₹2,460. Without that day the trail is ₹480 worse than the target. Repeat the test on Fyers history before deciding.

```bash
./venv/bin/python scripts/backtest_crude_orb.py --exit supertrend    # writes reports/crude_orb_supertrend/
```

### Exit test 2: exits that start once the trade is in profit

Tested on 25 December 2026. `breakeven` was adopted the same day with 9 points instead of 8 (D6). Four exits, fixed before the run. R is the trade's risk (entry fill to range stop). Until the start level is crossed, only the range stop applies. The level for each minute uses only earlier minutes, and an exit at it ends the day.

| Profit exit (`--exit` name) | Trades | Win rate | Net P&L | Profit factor | Max drawdown | Net, front month only | Gain over target without its best day |
|---|---|---|---|---|---|---|---|
| Target 1:2 (`target`) | 49 | 34.7% | -₹2,451 | 0.84 | ₹7,096 | +₹1,140 | - |
| From +1R, trail 1R behind the best price (`r_trail`) | 48 | 47.9% | +₹259 | 1.02 | ₹4,806 | +₹1,030 | +₹1,700 |
| From +1R, stop at entry + 8 points, then hold (`breakeven`) | 48 | 27.1% | +₹1,859 | 1.16 | ₹5,614 | +₹1,540 | +₹1,850 |
| From +2R, trail 1R behind the best price (`lock_trail`) | 49 | 34.7% | -₹1,201 | 0.92 | ₹7,096 | +₹2,340 | +₹390 |
| From +1R, Supertrend (10,3) on 15 min (`supertrend_10_3`) | 48 | 29.2% | -₹461 | 0.97 | ₹6,874 | +₹1,700 | -₹470 |

Without its single best trade every row is a loss, and at 3 ticks of slippage every row is a loss too. If each minute's low is assumed to follow its high, `r_trail` falls to -₹1,081; `breakeven` and `lock_trail` do not change. Carry `breakeven` and `r_trail` to the Fyers history; drop Supertrend.

**Chosen setting, 9 points:** 48 trades, 50.0% win rate, +₹1,989, profit factor 1.18, max drawdown ₹5,574; front month only +₹1,560. The extra point turns most break-even exits from a small loss into about zero, which is why the win rate jumps. On TradingView's continuous contract (3-minute candles, 2 November to 24 December 2026) 9 points gave +₹7,897 on 54 trades, against +₹195 for the 1:2 target. Without its two best trades it lost ₹1,606, so this is a choice to test on paper, not proof. The value was picked after seeing these results. In the Python test 15 points or more turned the result into a loss.

**Calendar:** 2026 and 2027 are complete. The 2027 half days come from two matching secondary lists that cite MCX circular MCX/TRD/719/2026, because MCX blocks scripted access to the PDF. Add the 2023 to 2025 holidays before using Fyers history.

**Connecting to live trading later:** `src/orb_strategy.py` holds the rules without data or order code, and paper trading (section 17) now runs them on live ticks. Live trading still needs the order handling in section 12 and the checks listed there. That handling was added later and is off by default (section 12).

## 17. Evening trading

Planned for about three months from 28 December 2026. It uses the same rules code as the backtest. `CRUDE_LIVE_ORDER_PLACEMENT=false` is paper mode and places no orders; `true` is live mode (section 12).

| Step | What happens |
|---|---|
| 16:50 on weekdays | `crude-orb.timer` starts `scripts/trade_crude_orb.py`. It picks the contract from Kite's list with the rule in section 4 |
| 18:00 | It reads the 17:00 to 17:59 candles from Kite and sets the range |
| Until square-off | It follows live ticks. Buys fill at the best ask, sells at the best bid |
| After square-off | It saves the evening's 1-minute candles, writes the trades to `data/crude_orb/journal/<date>.json`, rebuilds `reports/crude_orb_daily/report.html` and sends the detailed Discord message |

**Recovery:** every price is saved in `data/crude_orb/ticks/`, and trades are recomputed from it. After a crash the run continues where it stopped, and affected trades are flagged `DATA_GAP`. If it first starts after a breakout, the evening is recorded as missed.

**Evening-only MCX days:** the morning login of `nifty-strike-engine` skips NSE holidays, so there is no valid Kite token on 10 and 22 March, 14, 15 and 19 April, 17 May and 16 June 2027. On those mornings run `scripts/auto_login.py --force` there.

**What it can show:** about 60 evenings and roughly 80 trades. That is enough to measure fills and reliability, and only a rough guide to profit. The Fyers backtest is still needed. Paper trading leaves out order delay, partial fills, rejections and margin limits.

## 18. Options test: buying a call or put on the same signals

Run on 29 December 2026 with real 1-minute prices of the January 2027 Crude Oil Mini options from Kite. Signals and exits are the futures rules (break-even exit). A long signal buys a call, a short one a put. Entry is the first option price after the signal minute, exit the first one after the exit minute. 1 lot, option charges, 0.5 points lost per fill. Fixed before the run: these rules and the deltas 0.30 to 0.70.

**This sample is too small to judge options or to rank deltas.** Of 49 signals, 12 are from 15 December on, when options traded enough. Before that nearly all are unfilled.

Same 9 trades, 16 to 28 December 2026 (0.70 left out: it could be filled on only 6 of them):

| Bought | Win rate | Average | Net | Net without best 2 | Worst fall | t score | Average premium |
|---|---|---|---|---|---|---|---|
| At the money | 44% | +₹78 | +₹698 | -₹423 | ₹891 | 0.62 | ₹3,062 |
| Delta 0.30 | 44% | +₹10 | +₹94 | -₹569 | ₹659 | 0.14 | ₹1,480 |
| Delta 0.40 | 44% | +₹46 | +₹416 | -₹494 | ₹775 | 0.45 | ₹2,165 |
| Delta 0.50 | 44% | +₹81 | +₹729 | -₹381 | ₹853 | 0.66 | ₹2,987 |
| Delta 0.60 | 44% | +₹102 | +₹915 | -₹350 | ₹991 | 0.72 | ₹3,988 |
| Future | 67% | +₹299 | +₹2,689 | +₹509 | ₹1,011 | 1.40 | |

Added after seeing these results, as an estimate only: with prices from the Black-76 formula, 28 signals had enough option trades to estimate volatility. All five deltas lost about the same (-₹1,415 to -₹1,696, depending on the volatility assumption); the future lost ₹1,145 on them.

On 29 December at 18:59 the buy-sell gap was 0.30 to 0.45 points at deltas 0.3 to 0.5, 0.70 at 0.6 and 1.20 at 0.7, one snapshot in a busy market.

### Options paper test

Runs beside the futures paper test (section 17), in paper mode only: Kite's limit on quote requests is shared, and real orders need them first. `src/orb_options.py` reads quotes and has no order code.

| Rule | Choice |
|---|---|
| Option | Strike nearest to the price of the option's own future. Nearest option expiry with more than `rollover_days` left, so from 12 January 2027 the February option, while the signal still comes from the January future until 15 January |
| Size | By ATR, see below. Compared with the future per lot; more lots pay less brokerage per lot |
| Entry | Average ask for all lots from the order book at the signal. If the 5 visible levels do not hold them within 60 seconds the trade is missed, never bought late |
| Exit | Average bid for all lots when the futures trade ends. Without enough buyers it is shown as "no exit price" and not counted |
| Stored | Best bid and ask, fill and future price at both moments. They cannot be recomputed, so `data/crude_orb/options/` is their only record |

Trades that are not counted make the total look better or worse than it was, so read their number next to the profit.

### Paper lots from the ATR

Chosen on 29 December 2026 for paper futures and paper options. **Live orders stay at `lots` (1).**

Lots = `risk_pct` (1%) of the capital / (ATR x 10 barrels), rounded down. The ATR covers 14 candles of 1 hour finished by 18:00 and is halved for options. Futures lots must also fit a margin of 36% of the contract value, and option premium 20% of the capital. Futures and options each start with ₹1,00,000 and add their own results of earlier evenings. Lots, ATR and capital are stored in the day record. Without an ATR the run uses `lots`.

Backtest on the trades of this section and section 16, from ₹1,00,000, after costs. The rules were fixed before the run:

| Trades | Lots | Net | Without best 2 | Worst trade | Worst fall | t score |
|---|---|---|---|---|---|---|
| Futures, 49 | fixed 1 | +₹2,709 | -₹2,658 | -₹1,391 | ₹5,574 | 0.46 |
| Futures, 47 (2 skipped) | ATR 1%, 1 to 2 | +₹7,323 | +₹1,468 | -₹750 | ₹5,517 | 1.14 |
| Futures, 49 | ATR 2%, 1 to 4 | +₹15,520 | +₹2,906 | -₹2,859 | ₹15,211 | 0.99 |
| Futures, 44 (5 skipped) | stop distance 1%, 1 to 3 | +₹10,500 | +₹3,348 | -₹1,134 | ₹7,120 | 1.27 |
| ATM options, 10 | fixed 5 | +₹4,348 | -₹1,634 | -₹2,436 | ₹3,891 | 0.75 |
| ATM options, 10 | ATR 1%, 3 to 4 | +₹3,952 | -₹814 | -₹1,480 | ₹2,391 | 0.94 |
| ATM options, 10 | ATR 2%, 6 to 7 | +₹5,394 | -₹1,802 | -₹2,914 | ₹4,913 | 0.76 |

Too few trades to prove a difference. The two skipped futures trades both lost (₹1,462 together at 1 lot). The 1% is not a loss limit: the real stop is the other side of the opening range, and one trade risked 3.2% to its stop.
