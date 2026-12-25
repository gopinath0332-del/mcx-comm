"""
src/orb_report.py
=================
Metrics and the self-contained HTML report for the Crude Oil Mini ORB backtest and daily trading.
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from html import escape

import pandas as pd

from src.formatting import inr, rs

REASONS = {"STOP_LOSS": "Stop-loss", "TAKE_PROFIT": "Take-profit", "TRAILING_STOP": "Trailing stop", "EOD_SQUARE_OFF": "EOD square-off"}


def _longest(wins: list[bool], value: bool) -> int:
    best = run = 0
    for w in wins:
        run = run + 1 if w is value else 0
        best = max(best, run)
    return best


def metrics(t: pd.DataFrame, capital: float) -> dict:
    """Win, loss, profit factor and drawdown all use net P&L, trade by trade."""
    if t.empty:
        return {"trades": 0, "wins": 0, "losses": 0, "win_rate": 0.0, "gross": 0.0, "charges": 0.0, "slippage": 0.0, "net": 0.0,
                "profit": 0.0, "loss": 0.0, "points": 0.0, "avg_points": 0.0, "profit_factor": None, "expectancy": 0.0,
                "max_dd": 0.0, "max_dd_pct": 0.0, "dd_from": None, "dd_to": None, "dd_recovered": None, "win_run": 0, "loss_run": 0,
                "avg_win": 0.0, "avg_loss": 0.0, "best": 0.0, "worst": 0.0}
    net = t["net_pnl"]
    win, loss = net[net > 0], net[net <= 0]
    equity = pd.concat([pd.Series([0.0]), net.cumsum()], ignore_index=True) + capital
    dd = equity - equity.cummax()
    trough = int(dd.idxmin())
    peak = int(equity[: trough + 1].idxmax())
    after = equity[trough:][equity[trough:] >= equity[peak]]
    when = [t["date"].iloc[0], *t["date"]]
    flags = [bool(x) for x in net > 0]
    return {
        "trades": len(t), "wins": len(win), "losses": len(loss), "win_rate": 100 * len(win) / len(t),
        "gross": t["gross_pnl"].sum(), "charges": t["charges"].sum(), "slippage": t["slippage"].sum(), "net": net.sum(),
        "profit": win.sum(), "loss": loss.sum(), "points": t["points"].sum(), "avg_points": t["points"].mean(),
        "profit_factor": win.sum() / -loss.sum() if loss.sum() else None, "expectancy": net.mean(),
        "max_dd": -dd.min(), "max_dd_pct": 100 * -(dd / equity.cummax()).min(),
        "dd_from": when[peak], "dd_to": when[trough], "dd_recovered": when[after.index[0]] if len(after) else None,
        "win_run": _longest(flags, True), "loss_run": _longest(flags, False),
        "avg_win": win.mean() if len(win) else 0.0, "avg_loss": loss.mean() if len(loss) else 0.0,
        "best": net.max(), "worst": net.min(),
    }


# -- HTML helpers -------------------------------------------------------------------

def _table(headers: list[str], rows: list[list], cls: str = "") -> str:
    head = "".join(f'<th scope="col">{escape(h)}</th>' for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(c))}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="scroll"><table class="{cls}"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _pf(m: dict) -> str:
    return "-" if m["profit_factor"] is None else f"{m['profit_factor']:.2f}"


GROUP_HEAD = ["", "Trades", "Win rate", "Points", "Gross P&L", "Charges", "Slippage", "Net P&L", "Per trade", "Profit factor"]


def _group_row(name: str, t: pd.DataFrame, capital: float) -> list:
    m = metrics(t, capital)
    return [name, m["trades"], f"{m['win_rate']:.1f}%", inr(m["points"], sign=True), rs(m["gross"], sign=True), rs(m["charges"]),
            rs(m["slippage"]), rs(m["net"], sign=True), rs(m["expectancy"], sign=True), _pf(m)]


def _groups(t: pd.DataFrame, key, capital: float, names: dict | None = None) -> str:
    rows = [_group_row(str((names or {}).get(k, k)), g, capital) for k, g in t.groupby(key, sort=True, observed=True)]
    return _table(GROUP_HEAD, rows, "num")


def exit_name(cfg) -> str:
    if cfg.profit_exit == "target":
        return f"Target at 1:{cfg.risk_reward:g}"
    start = f" from +{cfg.trail_start_r:g}R" if cfg.trail_start_r else ""
    if cfg.profit_exit == "r_trail":
        return f"Trail {cfg.trail_distance_r:g}R behind best price{start}"
    if cfg.profit_exit == "breakeven":
        return f"Break-even stop{start}, then hold"
    return f"Supertrend ({cfg.supertrend_period},{cfg.supertrend_multiplier:g}) trail, {cfg.supertrend_minutes} min{start}"


def _day(d) -> str:
    return "not yet" if d is None else f"{d.day} {d:%b %Y}"


def _daily_section(t: pd.DataFrame, used: pd.DataFrame, tested: pd.DataFrame, cfg, cap: float) -> str:
    """Real fill quality, and the evenings against the backtest rules on the same evenings."""
    slips = [["Entry", len(t), f"{t['entry_slip'].mean():+.1f}", f"{t['entry_slip'].max():+.0f}"]]
    slips += [[REASONS[k], len(g), f"{g['exit_slip'].mean():+.1f}", f"{g['exit_slip'].max():+.0f}"] for k, g in t.groupby("exit_reason")]
    if "tested" not in used:
        used = used.assign(tested=False)
    both = used[used["tested"].eq(True)]
    rows = []
    for r in both.itertuples():
        mine = t[t["date"] == r.date]
        other = tested[tested["date"] == r.date] if len(tested) else mine[:0]
        a, b = mine["net_pnl"].sum(), other["net_pnl"].sum()
        rows.append([_day(r.date), len(mine), rs(a, sign=True), len(other), rs(b, sign=True), rs(a - b, sign=True), int(r.gaps)])
    return f"""<section><h2>Fill quality</h2><p>Points lost against the planned price. The backtest assumes {cfg.slippage_ticks:g} point per fill.</p>
{_table(["Fill", "Count", "Average", "Worst"], slips, "num")}</section>
<section><h2>Trades against backtest on the same evenings</h2>{_table(["Date", "Trades", "Net", "Backtest trades", "Backtest net", "Difference", "Feed interruptions"], rows, "num")}</section>"""


def render_html(t: pd.DataFrame, days: pd.DataFrame, cfg, slippage: list, tested: pd.DataFrame | None = None, exit_tests: list = ()) -> str:
    """`tested` (backtest trades on the same days) turns this into the daily trading report."""
    daily = tested is not None
    cap = cfg.initial_capital
    m, front = metrics(t, cap), t[t["front_month"]]
    used = days[days["status"].isin(["traded", "no breakout"])]
    skipped = days[~days.index.isin(used.index)]
    month = pd.to_datetime(t["date"]).dt.strftime("%Y-%m")
    monthly = t.groupby(month)["net_pnl"].sum()

    equity = [{"x": "Start", "y": cap, "d": 0.0}]
    level = peak = cap
    for r in t.itertuples():
        level += r.net_pnl
        peak = max(peak, level)
        equity.append({"x": f"{_day(r.date)}, trade {r.trade_no}", "y": round(level, 2), "d": round(level - peak, 2)})
    chart_data = {"equity": equity, "monthly": [{"x": pd.Timestamp(k + "-01").strftime("%b %Y"), "y": round(v, 2)} for k, v in monthly.items()]}

    tiles = [("Net P&L", rs(m["net"], sign=True), f"{100 * m['net'] / cap:+.1f}% of {rs(cap)}"),
             ("Trades", str(m["trades"]), f"{m['wins']} won, {m['losses']} lost"),
             ("Win rate", f"{m['win_rate']:.1f}%", f"profit factor {_pf(m)}"),
             ("Maximum drawdown", rs(m["max_dd"]), f"{m['max_dd_pct']:.1f}% of peak"),
             ("Charges and slippage", rs(m["charges"] + m["slippage"]), f"{rs(m['charges'])} + {rs(m['slippage'])}")]

    share = 100 * m["charges"] / t.loc[t["gross_pnl"] > 0, "gross_pnl"].sum() if (t["gross_pnl"] > 0).any() else None
    overall = [
        ["Initial capital", rs(cap)], ["Final capital", rs(cap + m["net"])], ["Total trades", m["trades"]],
        ["Winning / losing trades", f"{m['wins']} / {m['losses']}"], ["Win rate", f"{m['win_rate']:.1f}%"],
        ["Total of winning trades (net)", rs(m["profit"])], ["Total of losing trades (net)", rs(m["loss"])],
        ["Gross P&L before costs", rs(m["gross"], sign=True)], ["Total charges", rs(m["charges"])], ["Slippage", rs(m["slippage"])],
        ["Net P&L", rs(m["net"], sign=True)], ["Total points", inr(m["points"], sign=True)], ["Average points per trade", f"{m['avg_points']:+.1f}"],
        ["Profit factor", _pf(m)], ["Expectancy per trade", rs(m["expectancy"], sign=True)],
        ["Maximum drawdown", f"{rs(m['max_dd'])} ({m['max_dd_pct']:.1f}%)"],
        ["Drawdown period", f"{_day(m['dd_from'])} to {_day(m['dd_to'])}, recovered: {_day(m['dd_recovered'])}"],
        ["Longest winning / losing run", f"{m['win_run']} / {m['loss_run']}"], ["Average win / loss", f"{rs(m['avg_win'])} / {rs(m['avg_loss'])}"],
        ["Largest win / loss", f"{rs(m['best'])} / {rs(m['worst'])}"],
        ["Charges as % of gross profit (trades with a gross gain)", "-" if share is None else f"{share:.1f}%"]]

    half, flagged = t["session"] == "evening_only", t["flags"] != ""
    by_month = [] if daily else [
        _group_row("Front month (your contract rule)", front, cap),
        _group_row("Earlier days, contract not yet front month", t[~t["front_month"]], cap)]
    samples = _table(GROUP_HEAD, [
        _group_row("All usable days", t, cap), *by_month,
        _group_row("Without evening-only holidays", t[~half], cap),
        _group_row("Without flagged trades", t[~flagged], cap)], "num")

    eod = t[t["exit_reason"] == "EOD_SQUARE_OFF"]
    exits = t["exit_reason"].value_counts(normalize=True) * 100
    eod_text = (f"{len(eod)} square-offs, total {rs(eod['net_pnl'].sum(), sign=True)}, average {rs(eod['net_pnl'].mean(), sign=True)}. "
                f"Largest move in favour before square-off {eod['mfe_points'].max():.0f} points, against {-eod['mae_points'].min():.0f} points."
                if len(eod) else "No EOD square-offs.")
    exit_text = "Share of exits: " + ", ".join(f"{REASONS[k]} {v:.1f}%" for k, v in exits.items()) + "."
    buckets = pd.cut(t["range"], [0, 40, 60, 80, float("inf")], labels=["Up to 40 points", "41 to 60", "61 to 80", "Over 80"])
    counts = used["entries"].value_counts().sort_index()

    slip = _table(["Slippage per fill", "Trades", "Win rate", "Net P&L, all days", "Net P&L, front month"],
                  [[f"{k} tick{'s' if k != 1 else ''}", a["trades"], f"{a['win_rate']:.1f}%", rs(a["net"], sign=True), rs(b["net"], sign=True)]
                   for k, a, b in slippage], "num")

    if daily:
        extra, title = _daily_section(t, used, tested, cfg, cap), "Crude Oil Mini daily trading"
        sub = f"Live prices, estimated fills, {{span}}. {len(used)} usable evenings."
        warning = ("<strong>These are estimated fills, not Zerodha's, and usually look better than real trading.</strong> They use the best bid or ask at the moment of the signal. "
                   "They leave out order delay, partial fills and rejections. About three months is enough to check fills and reliability, but only a rough guide to profit.")
        notes = f"""<li>Fills use live bid and ask. Without a quote the fill is the price plus {cfg.slippage_ticks:g} tick, flagged NO_QUOTE.</li>
<li>DATA_GAP marks trades open or entered when the price feed was interrupted. {int(flagged.sum())} of {len(t)} trades carry a flag.</li>
<li>The opening range comes from Kite's 1-minute candles. A day is used only if at least {cfg.min_traded_range_minutes} of the 60 minutes had trades.</li>"""
    else:
        extra, title = f"""<section><h2>Slippage test</h2><p>The main result assumes {cfg.slippage_ticks:g} tick per fill. Real breakout fills may be worse.</p>{slip}</section>
<section><h2>Profit exit test</h2><p>This report uses: {exit_name(cfg)}. The first entry of each day and the range stop are the same in every row; only the profit exit changes. After a profit exit the day is over, so the number of reversals can differ.</p>
<h3>All days</h3>{_table(GROUP_HEAD + ["Max drawdown"], [_group_row(n, x, cap) + [rs(metrics(x, cap)["max_dd"])] for n, x in exit_tests], "num")}
<h3>Front month only</h3>{_table(GROUP_HEAD + ["Max drawdown"], [_group_row(n, f, cap) + [rs(metrics(f, cap)["max_dd"])] for n, x in exit_tests for f in [x[x["front_month"]]]], "num")}</section>""", "Crude Oil Mini ORB backtest"
        sub = f"Backtest on 1-minute candles, {{span}}. {len(used)} usable days, {len(front['date'].unique())} trading days on the front-month contract."
        warning = f"""<strong>This sample is too small to judge the strategy.</strong> Zerodha has no minute data for expired contracts. Only
{int(used['front_month'].sum())} days follow your contract rule. The others use the January 2027 contract before it became the front month, when it traded less, so real fills could have been worse."""
        notes = f"""<li>One-minute candles do not show the order of prices inside a minute. This is not tick-level accuracy. Unclear cases are booked against the strategy and flagged: {int(flagged.sum())} of {len(t)} trades carry a flag.</li>
<li>Times are the start of the minute in which the event happened. A cross means a trade strictly beyond the level.</li>
<li>Minutes without trades are ignored. A day is used only if at least {cfg.min_traded_range_minutes} of the 60 range minutes had trades. This limit was set before any result was seen.</li>
<li>Largest moves for and against a trade are measured on whole candles, so they are approximate.</li>"""

    trade_rows = [[_day(r.date), r.contract, "yes" if r.front_month else "no", r.direction + (" (reversal)" if r.reversal else ""),
                   f"{r.orb_high:.0f} / {r.orb_low:.0f}", f"{r.entry_time:%H:%M}", inr(r.entry_price), inr(r.stop), inr(r.target) if math.isfinite(r.target) else "-",
                   f"{r.exit_time:%H:%M}", inr(r.exit_price), REASONS[r.exit_reason], inr(r.points, sign=True), rs(r.gross_pnl, sign=True), rs(r.slippage),
                   rs(r.brokerage, 2), rs(r.transaction + r.sebi, 2), rs(r.ctt, 2), rs(r.stamp, 2), rs(r.gst, 2), rs(r.net_pnl, sign=True), r.flags or "-"]
                  for r in t.itertuples()]
    trade_table = _table(["Date", "Contract", "Front month", "Direction", "Range high / low", "Entry time", "Entry", "Stop", "Target", "Exit time", "Exit",
                          "Exit reason", "Points", "Gross P&L", "Slippage", "Brokerage", "Exchange + SEBI", "CTT", "Stamp", "GST", "Net P&L", "Flags"],
                         trade_rows, "num trades")
    config = _table(["Setting", "Value"], [[k.replace("_", " "), rs(v) if k == "initial_capital" else v] for k, v in cfg.model_dump().items()])
    skip_table = _table(["Date", "Contract", "Reason"], [[_day(r.date), r.contract, r.status] for r in skipped.itertuples()])
    span = f"{_day(used['date'].iloc[0])} to {_day(used['date'].iloc[-1])}"

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><style>{CSS}</style></head><body><main>
<header><h1>Crude Oil Mini: opening range breakout</h1>
<p class="sub">{sub.format(span=span)}</p></header>
<aside>{warning}</aside>
<section class="tiles">{''.join(f'<div><span>{escape(a)}</span><b>{escape(b)}</b><small>{escape(c)}</small></div>' for a, b, c in tiles)}</section>
<section><h2>Results by sample</h2>{samples}</section>
<section><h2>Equity after each trade</h2><div class="chart" id="equity"></div></section>
<section><h2>Drawdown from the previous peak</h2><div class="chart" id="drawdown"></div></section>
<section><h2>Net P&amp;L by month</h2><div class="chart" id="monthly"></div>{_groups(t, month.rename('m'), cap)}</section>
<section><h2>Overall performance</h2>{_table(['Measure', 'Value'], overall)}</section>
<section><h2>Long and short</h2>{_groups(t, 'direction', cap)}<h3>By first breakout of the day</h3>{_groups(t, 'first_direction', cap)}
<h3>First trade and reversal</h3>{_groups(t, 'reversal', cap, {False: 'First trade', True: 'Reversal after a stop'})}</section>
<section><h2>How trades ended</h2><p>{escape(exit_text)}</p>{_groups(t, 'exit_reason', cap, REASONS)}<p>{escape(eod_text)}</p></section>
{extra}
<section><h2>Other breakdowns</h2><h3>Range size</h3>{_groups(t, buckets, cap)}
<h3>Market close (23:30 summer, 23:55 winter)</h3>{_groups(t, 'close_time', cap)}
<h3>Contract</h3>{_groups(t, 'contract', cap)}<h3>Year</h3>{_groups(t, pd.to_datetime(t['date']).dt.year.rename('y'), cap)}
<h3>Trades per day</h3>{_table(['Trades that day', 'Days'], [[int(k), v] for k, v in counts.items()])}</section>
<section><h2>All trades</h2>{trade_table}</section>
<section><h2>Data quality and assumptions</h2><ul>
{notes}
<li>The P&amp;L multiplier is {cfg.barrels_per_lot} barrels per lot. Order quantity at Zerodha is counted in lots.</li>
<li>Charges use Zerodha rates checked on 25 December 2026. Income tax and margin availability are not included.</li></ul>
<details><summary>{len(skipped)} skipped days</summary>{skip_table}</details>
<details><summary>Strategy configuration</summary>{config}</details></section>
<footer>Generated {datetime.now():%d %b %Y, %H:%M}. Past results do not predict future results.</footer>
<div id="tip" role="status"></div></main><script>const DATA={json.dumps(chart_data)};{JS}</script></body></html>"""


CSS = """
:root{color-scheme:light;--bg:#fff;--soft:#f5f5f4;--ink:#191919;--muted:#666;--line:#e3e3e1;--up:#257de0;--down:#ec4647;--note:#fff6e0}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#191919;--soft:#232323;--ink:#efefef;--muted:#9c9c9c;--line:#383838;--up:#338ced;--down:#eb6263;--note:#3a2f14}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,sans-serif}
main{max-width:1080px;margin:auto;padding:32px 20px}h1{font-size:26px;margin:0}h2{font-size:18px;margin:40px 0 12px}h3{font-size:15px;margin:22px 0 8px}
.sub,small,footer{color:var(--muted)}aside{background:var(--note);padding:14px 16px;border-radius:8px;margin:20px 0}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}.tiles div{background:var(--soft);border-radius:8px;padding:14px}
.tiles span,.tiles small{display:block;font-size:13px;color:var(--muted)}.tiles b{font-size:22px;font-weight:600}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:14px;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line);white-space:nowrap}th{color:var(--muted);font-weight:500}
.num:not(.trades) th:not(:first-child),.num:not(.trades) td:not(:first-child){text-align:right}
.trades{font-size:13px}.chart{overflow-x:auto}.chart svg{width:100%;min-width:720px;height:auto;display:block}.chart text{fill:var(--muted);font-size:12px}
details{margin:14px 0}summary{cursor:pointer}footer{margin-top:40px;font-size:13px}
#tip{position:fixed;pointer-events:none;display:none;background:var(--ink);color:var(--bg);padding:6px 10px;border-radius:6px;font-size:13px}
"""

JS = r"""
const NS='http://www.w3.org/2000/svg',W=1000,H=260,L=84,R=16,T=16,B=30,tip=document.getElementById('tip');
const rs=v=>(v<0?'-':'')+'₹'+Math.abs(Math.round(v)).toLocaleString('en-IN');
const el=(p,n,a,t)=>{const e=document.createElementNS(NS,n);for(const k in a)e.setAttribute(k,a[k]);if(t!=null)e.textContent=t;p.append(e);return e};
function show(ev,text){tip.textContent=text;tip.style.display='block';const x=Math.min(ev.clientX+14,innerWidth-tip.offsetWidth-8);tip.style.left=x+'px';tip.style.top=(ev.clientY-38)+'px'}
const hide=()=>tip.style.display='none';
function frame(id,lo,hi,label){const s=el(document.getElementById(id),'svg',{viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':label});
 const raw=(hi-lo||1)/4,p=10**Math.floor(Math.log10(raw)),step=[1,2,5,10].map(k=>k*p).find(k=>k>=raw);lo=Math.floor(lo/step)*step;hi=Math.ceil(hi/step)*step;if(lo===hi)hi+=step;
 const y=v=>T+(H-T-B)*(hi-v)/(hi-lo);for(let v=lo;v<=hi+step/2;v+=step){el(s,'line',{x1:L,x2:W-R,y1:y(v),y2:y(v),stroke:'var(--line)'});el(s,'text',{x:L-8,y:y(v)+4,'text-anchor':'end'},rs(v))}
 return{s,y}}
function line(id,key,color,label,area){const d=DATA.equity,v=d.map(p=>p[key]),{s,y}=frame(id,Math.min(...v),Math.max(...v),label);
 const x=i=>L+(W-L-R)*i/Math.max(1,d.length-1),path=d.map((p,i)=>(i?'L':'M')+x(i)+' '+y(p[key])).join('');
 if(area)el(s,'path',{d:path+`L${x(d.length-1)} ${y(0)}L${x(0)} ${y(0)}Z`,fill:color,opacity:.15});
 el(s,'path',{d:path,fill:'none',stroke:color,'stroke-width':2,'stroke-linejoin':'round'});
 el(s,'text',{x:L,y:H-8},'Start');el(s,'text',{x:W-R,y:H-8,'text-anchor':'end'},d.at(-1).x);
 const c=el(s,'line',{y1:T,y2:H-B,stroke:'var(--muted)',visibility:'hidden'}),dot=el(s,'circle',{r:4,fill:color,stroke:'var(--bg)','stroke-width':2,visibility:'hidden'});
 s.addEventListener('pointermove',e=>{const b=s.getBoundingClientRect(),i=Math.max(0,Math.min(d.length-1,Math.round(((e.clientX-b.left)*W/b.width-L)/(W-L-R)*(d.length-1))));
  c.setAttribute('x1',x(i));c.setAttribute('x2',x(i));dot.setAttribute('cx',x(i));dot.setAttribute('cy',y(d[i][key]));c.style.visibility=dot.style.visibility='visible';show(e,rs(d[i][key])+'  '+d[i].x)});
 s.addEventListener('pointerleave',()=>{c.style.visibility=dot.style.visibility='hidden';hide()})}
line('equity','y','var(--up)','Equity after each trade');line('drawdown','d','var(--down)','Drawdown from the previous peak',true);
{const d=DATA.monthly,v=d.map(p=>p.y),{s,y}=frame('monthly',Math.min(0,...v),Math.max(0,...v),'Net profit or loss by month'),w=(W-L-R)/d.length,bw=Math.min(56,w*.6);
 d.forEach((p,i)=>{const cx=L+w*(i+.5),a=y(Math.max(0,p.y)),b=y(Math.min(0,p.y));const r=el(s,'rect',{x:cx-bw/2,width:bw,y:a,height:Math.max(1,b-a),rx:3,fill:p.y<0?'var(--down)':'var(--up)'});
  el(s,'text',{x:cx+bw/2+8,y:(a+b)/2+4},rs(p.y));el(s,'text',{x:cx,y:H-8,'text-anchor':'middle'},p.x);r.addEventListener('pointermove',e=>show(e,rs(p.y)+'  '+p.x));r.addEventListener('pointerleave',hide)});
 el(s,'line',{x1:L,x2:W-R,y1:y(0),y2:y(0),stroke:'var(--muted)'})}
"""
