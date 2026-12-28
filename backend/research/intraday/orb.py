"""Opening range breakout on the day's most active stocks. See PREREGISTRATION_ORB.md.

Inputs are long tables:
  daily   symbol, date, open, high, low, close, volume, split_factor
  or5     symbol, date, open, high, low, close, volume   (09:30 to 09:35)
  minutes symbol, date, minute, open, high, low, close   (minute 5 = 09:35)
"""

from __future__ import annotations

import numpy as np
import pandas as pd

LOOKBACK = 14


def eligible(daily: pd.DataFrame) -> pd.DataFrame:
    """Stock-days passing the price, volume and ATR filters. Returns symbol, date, atr."""
    d = daily.sort_values(["symbol", "date"]).reset_index(drop=True)
    g = d.groupby("symbol", sort=False)
    prev_close = g.close.shift(1)
    tr = np.maximum(d.high - d.low, np.maximum((d.high - prev_close).abs(),
                                               (d.low - prev_close).abs()))
    roll = lambda s: s.groupby(d.symbol, sort=False).transform(
        lambda x: x.rolling(LOOKBACK).mean().shift(1))
    d["atr"], avg_vol = roll(tr), roll(d.volume.astype(float))
    f = d.split_factor
    same = f.groupby(d.symbol, sort=False).transform(
        lambda x: x.rolling(LOOKBACK + 2).max() == x.rolling(LOOKBACK + 2).min())
    keep = (d.open > 5) & (avg_vol >= 1e6) & (d.atr > 0.5) & same
    return d.loc[keep, ["symbol", "date", "atr"]]


def pick(or5: pd.DataFrame, elig: pd.DataFrame, top: int = 20) -> pd.DataFrame:
    """Top stocks by relative opening volume, with their breakout side and level."""
    o = or5.sort_values(["symbol", "date"]).reset_index(drop=True)
    base = o.groupby("symbol", sort=False).volume.transform(
        lambda x: x.rolling(LOOKBACK).mean().shift(1))
    o["rel_vol"] = o.volume / base
    o["side"] = np.sign(o.close - o.open)
    o = o.merge(elig, on=["symbol", "date"])
    o = o[(o.rel_vol >= 1) & (o.side != 0) & np.isfinite(o.rel_vol)]
    o["rank"] = o.groupby("date").rel_vol.rank(ascending=False, method="first")
    o["trigger"] = np.where(o.side > 0, o.high, o.low)
    return o.loc[o["rank"] <= top, ["symbol", "date", "side", "trigger", "atr", "rel_vol", "rank"]]


def simulate(picks: pd.DataFrame, minutes: pd.DataFrame, slippage=0.01, commission=0.0035,
             same_minute_stop=True, stop_atr=0.10, risk=0.01, cap=0.20) -> pd.DataFrame:
    """One row per filled trade; ``ret`` is the fraction of equity gained."""
    by = {k: v for k, v in minutes[minutes.minute >= 5].sort_values("minute").groupby(
        ["symbol", "date"], sort=False)}
    rows = []
    for p in picks.itertuples(index=False):
        m = by.get((p.symbol, p.date))
        if m is None:
            continue
        o, h, l, c = (m[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        s = p.side
        hit = np.flatnonzero(s * ((h if s > 0 else l) - p.trigger) >= 0)
        if not len(hit):
            continue
        i = hit[0]
        entry = max(o[i], p.trigger) if s > 0 else min(o[i], p.trigger)
        dist = stop_atr * p.atr
        stop = entry - s * dist
        adverse = l if s > 0 else h
        out = np.flatnonzero(s * (adverse[i + 1:] - stop) <= 0) + i + 1
        if same_minute_stop and s * (adverse[i] - stop) <= 0:
            exit_, why = stop, "stop"
        elif len(out):
            j = out[0]
            exit_, why = (min(o[j], stop) if s > 0 else max(o[j], stop)), "stop"
        else:
            exit_, why = c[-1], "close"
        shares = min(risk / dist, cap / entry)
        per_share = s * (exit_ - entry) - 2 * (slippage + commission)
        rows.append((p.date, p.symbol, s, entry, exit_, why, shares * entry,
                     s * (exit_ - entry) / dist, shares * per_share))
    return pd.DataFrame(rows, columns=["date", "symbol", "side", "entry", "exit", "why",
                                       "weight", "gross_r", "ret"])


def daily_returns(trades: pd.DataFrame, dates) -> pd.Series:
    return trades.groupby("date").ret.sum().reindex(pd.DatetimeIndex(dates)).fillna(0.0)
