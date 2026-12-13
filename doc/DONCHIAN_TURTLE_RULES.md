# Donchian (Turtle) Trend-Following Rules — portable spec for commodity futures (Gold / MCX)

Self-contained rule spec for reuse in another project (e.g. an MCX gold futures engine). It is the
**classic Turtle Trading system** (Richard Dennis / William Eckhardt, 1983), the original Donchian-channel
breakout system built for commodity futures. Numbers come from the original Turtle rules; the Groww article
(groww.in/blog/turtle-trading) describes the idea but omits most numbers.

> **Status in this repo:** backtested on Nifty 500 cash equities (long only, no leverage) on 2026-12-13 and
> **rejected** there — see the evidence section. Turtle rules were designed for leveraged, shortable futures,
> so gold is closer to their natural habitat, but **nothing here has been backtested on gold**. Backtest before trading.

---

## 1. Parameters

| Parameter | System 1 (short-term) | System 2 (long-term) |
| :--- | :--- | :--- |
| Volatility `N` | 20-day ATR (Wilder) | same |
| Entry channel | 20-day Donchian high / low | 55-day Donchian high / low |
| Exit channel | 10-day Donchian low / high | 20-day Donchian low / high |
| Skip rule | Skip if the last S1 breakout was a winner (failsafe: take the 55-day breakout) | None |
| Risk per unit | 1% of account equity per 1N move | same |
| Initial stop | 2N from the entry fill | same |
| Pyramid spacing | +1 unit every 0.5N in your favour | same |
| Max units | 4 per market | same |

Turtles traded both systems, often splitting capital between them. Pick one per backtest first, then test the combination.

---

## 2. Volatility: `N`

```
TR_t = max(High_t − Low_t, |High_t − Close_{t−1}|, |Low_t − Close_{t−1}|)
N_t  = (19 × N_{t−1} + TR_t) / 20          # Wilder 20-day ATR; seed with a 20-day simple mean of TR
```

`N` is in **price points** (₹ per quoting unit). Fix `N` at the time of each fill for that unit's stop; recompute sizing from the current `N`.

---

## 3. Position sizing (unit)

```
Rupee volatility  = N × (₹ P&L per 1-point move per lot)
Unit (lots)       = floor( 1% × Account Equity / Rupee volatility )
```

If `Unit < 1`, **do not trade that contract**: it is too large for the account. Move to a smaller contract.

**₹ per 1-point move by MCX gold contract** (verify against current MCX contract specs before coding):

| Contract | Lot | Quote basis | ₹ per 1-point move per lot |
| :--- | :--- | :--- | :--- |
| GOLD | 1 kg | ₹ per 10 g | ₹100 |
| GOLDM (mini) | 100 g | ₹ per 10 g | ₹10 |
| GOLDGUINEA | 8 g | ₹ per 8 g | ₹1 |
| GOLDPETAL | 1 g | ₹ per 1 g | ₹1 |

**Example (illustrative numbers, not a market quote).** Equity ₹10,00,000, so 1% = ₹10,000.

| Contract | N (points) | Rupee volatility per lot | Unit |
| :--- | :--- | :--- | :--- |
| GOLD | ₹1,500 per 10 g | ₹1,50,000 | 0 lots: too big |
| GOLDM | ₹1,500 per 10 g | ₹15,000 | 0 lots: too big |
| GOLDPETAL | ₹150 per 1 g | ₹150 | 66 lots |

With small accounts, the 1% rule usually forces the small contracts. Recompute equity for sizing at least weekly. The Turtles cut notional equity by 10% for every 10% drawdown, and restored it as equity recovered.

---

## 4. Entries

Signals use the **daily close**. Channels use the **previous** N bars (`[1]`), so there is no lookahead.

- **Long S1:** `Close > highest(High, 20)[1]`
- **Long S2:** `Close > highest(High, 55)[1]`
- **Short S1:** `Close < lowest(Low, 20)[1]`
- **Short S2:** `Close < lowest(Low, 55)[1]`

**S1 skip rule:** track every S1 breakout as a hypothetical trade (entry at the breakout, exit at the 2N stop or the 10-day exit), whether or not you took it. If the **previous** hypothetical S1 trade in that market was a **winner**, skip the next S1 breakout. Exception: always take a 55-day breakout (the failsafe), so you don't miss a major trend.

**Fill:** the original rules used intraday stop orders at the channel level. For a daily-bar engine, fill at the **next session's open** (`T+1`). Do the same in the backtest.

---

## 5. Stops

- Initial stop for a long position is `fill − 2N`; for a short position, `fill + 2N`. That stop is 2% of equity per unit (1% × 2N).
- **Each time a unit is added, move the stop for all units** to 2N from the **latest** fill. Example: long fills at 100, 105, 110 with N = 10 give a stop of `110 − 20 = 90` for all three units.
- Stops never loosen.
- Use a daily-close stop (`Close < stop`, exit next open) to match the channel exits. With a live intraday engine, use a resting SL-M order instead, and backtest the same way.

---

## 6. Pyramiding

- Add 1 unit (same size as the first) each time price closes **0.5N beyond the last fill** in your favour.
- Maximum 4 units per market. Each add raises the stop for the whole position (section 5).
- Fully built (fills at +0, +0.5N, +1N, +1.5N; stop at −0.5N), the units lose 2N + 1.5N + 1N + 0.5N = 5N if the stop is hit, which is **~5% of equity**. Not 1%.

---

## 7. Exits

Exit the **whole position** (all units) on the first of:

| Exit | Long | Short |
| :--- | :--- | :--- |
| Stop | Close < stop (section 5) | Close > stop |
| S1 channel | Close < lowest(Low, 10)[1] | Close > highest(High, 10)[1] |
| S2 channel | Close < lowest(Low, 20)[1] | Close > highest(High, 20)[1] |

There is no profit target. The channel exit is the only way a winner closes. Expect to give back a large part of open profit at the end of each trend; that is the cost of the system.

---

## 8. Portfolio limits (original rules)

| Limit | Units |
| :--- | :--- |
| Single market | 4 |
| Closely correlated markets (e.g. GOLD + GOLDM + SILVER) | 6 |
| Loosely correlated markets | 10 |
| One direction (all longs or all shorts) | 12 |

**Gold-only engine:** GOLD, GOLDM, GOLDGUINEA and GOLDPETAL are the **same market**. Trade one contract, with a 4-unit maximum. A single-market Turtle has no diversification. The original system's returns came from about 20 uncorrelated markets, where a few big trends paid for many small losses. Expect long flat or losing stretches.

---

## 9. Futures mechanics (MCX)

- **Signals on a continuous series:** compute channels and `N` on a back-adjusted continuous contract. A rollover price gap must not create a false breakout or stop.
- **Rollover:** roll open units to the next contract a few sessions before expiry or before the tender/delivery period (check MCX rules; gold futures can go into compulsory delivery). Keep the unit count, and translate the stop by the roll spread.
- **Margin:** sizing is risk-based, not margin-based. Check that `units × lots × margin per lot` fits the account with headroom for additional margin (ELM/volatility margin hikes) on big gold moves.
- **Costs to model:** brokerage, CTT (0.01% on the sell side of non-agri futures), exchange transaction charges, SEBI fee, stamp duty (buy side), GST, and slippage on the open fill.
- **Session:** MCX trades into the night (to 23:30/23:55 IST). Define the "daily close" (the session close) consistently in data, signals and backtest.

---

## 10. Optional filters from `nifty-portfolio` (test only; not Turtle rules)

The equity strategy here beats pure Turtle on Nifty 500 because of filters Turtle doesn't have. Equivalents worth A/B testing on gold, **one at a time, against the plain rules**:

| nifty-portfolio rule | Gold equivalent to test |
| :--- | :--- |
| Stage 2 trend: Close > 50 EMA > 200 SMA | Longs only if Close > 50 EMA > 200 SMA; shorts only if the reverse |
| 52W-high proximity (within 10%) | Longs only within X% of the 52W high |
| Profit lock: gain ≥ +25% and Close < 20 EMA | Exit when open gain ≥ kN and Close < 20 EMA |
| Hard % stop (−8%) | Already covered by the 2N stop |
| Market regime (Nifty 500 ≥ 50 EMA) | No direct analogue. Optionally USDINR or DXY trend |

Equity-portfolio rules that **do not transfer**: breakout × RVOL ranking, 12 slots, sector cap, 15% allocation cap.

---

## 11. Evidence from this repo (Nifty 500 equities, not gold)

`scripts/test_turtle_classic.py`, ₹2,00,000, charges on, pre-tax, long only, no leverage. Median of 3 runs (full tables in `doc/research/RESEARCH_LOG.md`):

| | 2026 YTD | Last 12M | Last 2Y | Last 5Y | 5Y max DD |
| :--- | :--- | :--- | :--- | :--- | :--- |
| nifty-portfolio production | ₹3,06,132 | ₹3,45,083 | ₹3,74,971 | ₹8,65,296 | −29.4% |
| Turtle S1 (20/10) | ₹1,57,503 | ₹2,37,643 | ₹1,53,550 | ₹6,83,685 | −58.1% |
| Turtle S2 (55/20) | ₹1,54,756 | ₹1,94,140 | ₹1,61,172 | ₹4,75,513 | −36.6% |

Why it failed on stocks: one 1%/N unit cost 30–50% of capital without leverage (2–3 stocks, path-dependent); no trend filter (win rate 11–25%); no shorting. On gold futures, leverage removes the first problem and shorting is allowed. **Single-market concentration and false breakouts remain: backtest them.**

---

## 12. Backtest checklist for the gold project

1. Continuous back-adjusted daily series, 5+ years of history, plus a warm-up of at least 55 bars for channels and 20 bars for `N`.
2. Signals on the `T` close, fills on the `T+1` open, rollover modelled, full MCX costs and slippage.
3. Run S1, S2 and S1+S2 separately; compare with buy-and-hold gold and a 1-unit no-pyramid version.
4. Report return, CAGR, max drawdown, profit factor, win rate, trade count, average hold, and the longest flat period.
5. Check path sensitivity: rerun with small perturbations (cost ±1 tick, fill at open ± slippage). If results swing a lot, the edge isn't real.
6. Add the optional filters from section 10 one at a time; keep only those that win on every horizon.
