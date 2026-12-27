"""Candidate day-trading rules. Each returns a day x minute position grid.

``pos[d, m]`` uses only bars up to ``m - 1`` of day ``d``. See PREREGISTRATION.md.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.engine.vwap_revert import (
    VWAPRevertParams, check_entry, compute_indicators,
)

from .engine import BARS, Panel


def noise_bands(p: Panel, lookback=14, width=1.0):
    o = p.open[:, :1]
    move = np.abs(p.close / o - 1)
    sigma = pd.DataFrame(move).rolling(lookback).mean().shift(1).to_numpy() * width
    prev = p.prev_close[:, None]
    return np.maximum(o, prev) * (1 + sigma), np.minimum(o, prev) * (1 - sigma)


def session_vwap(p: Panel, volume_weighted=False) -> np.ndarray:
    """Session average price. Equal-weighted by default, because the quote
    feed's volume is the vendor's own and not market volume."""
    tp = (p.high + p.low + p.close) / 3
    vol = np.cumsum(p.volume, 1)
    twap = np.cumsum(tp, 1) / np.arange(1, BARS + 1)
    if not volume_weighted:
        return twap
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(vol > 0, np.cumsum(tp * p.volume, 1) / vol, twap)


def noise_area(p: Panel, lookback=14, width=1.0, every=30,
               volume_weighted=False) -> np.ndarray:
    upper, lower = noise_bands(p, lookback, width)
    vwap = session_vwap(p, volume_weighted)
    long_stop, short_stop = np.maximum(upper, vwap), np.minimum(lower, vwap)
    pos = np.zeros_like(p.close)
    cur = np.zeros(len(pos))
    for m in range(30, BARS, every):
        c = p.close[:, m - 1]
        k = m - 1
        cur = np.where((cur > 0) & (c < long_stop[:, k]), 0, cur)
        cur = np.where((cur < 0) & (c > short_stop[:, k]), 0, cur)
        cur = np.where((c > upper[:, k]) & (c > vwap[:, k]), 1, cur)
        cur = np.where((c < lower[:, k]) & (c < vwap[:, k]), -1, cur)
        pos[:, m:m + every] = cur[:, None]
    return pos


def last_half_hour(p: Panel) -> np.ndarray:
    pos = np.zeros_like(p.close)
    side = np.nan_to_num(np.sign(p.close[:, 359] / p.prev_close - 1))
    pos[:, 360:] = side[:, None]
    return pos


def vwap_revert(p: Panel) -> np.ndarray:
    """The repo's live strategy, filled on the next bar and flat by the close.

    Its stop is checked on minute closes here.
    """
    prm = VWAPRevertParams()
    times = (p.dates.values[:, None]
             + np.arange(570, 570 + BARS).astype("timedelta64[m]")[None]).ravel()
    df = pd.DataFrame({c: getattr(p, c).ravel() for c in
                       ("open", "high", "low", "close", "volume")},
                      index=pd.DatetimeIndex(times))
    ind = compute_indicators(df)
    pos = np.zeros(len(df))
    side, entry, entry_bar, last_exit = 0, 0.0, 0, -10**9
    for i in range(len(df) - 1):
        m = i % BARS
        if m == BARS - 1:
            if side:
                side, last_exit = 0, i
            continue
        c = ind.close[i]
        if side:
            hit = (side * (c / entry - 1) <= -prm.stop_pct
                   or side * (c / entry - 1) >= prm.target_pct
                   or side * (c - ind.vwap_daily[i]) >= 0
                   or i - entry_bar >= prm.max_hold_bars)
            if hit:
                side, last_exit = 0, i
        elif i - last_exit >= prm.cooldown_bars:
            sig = check_entry(ind, i, prm)
            if sig:
                side = 1 if sig[0] == "BUY" else -1
                entry, entry_bar = df["open"].iat[i + 1], i + 1
        pos[i + 1] = side
    return pos.reshape(-1, BARS)


def orb5_trades(p: Panel, target_r=10.0) -> pd.DataFrame:
    """Opening range breakout. The stop and target can fill inside a bar, so
    this returns trades (entry and exit price) rather than a position grid.
    If one bar touches both, the stop is assumed to have filled first.
    """
    rows = []
    for d in range(len(p.dates)):
        side = np.sign(p.close[d, 4] - p.open[d, 0])
        if side == 0:
            continue
        entry = p.open[d, 5]
        stop = p.low[d, :5].min() if side > 0 else p.high[d, :5].max()
        risk = side * (entry - stop)
        if risk <= 0:
            continue
        target = entry + side * target_r * risk
        adverse = p.low[d] if side > 0 else p.high[d]
        favour = p.high[d] if side > 0 else p.low[d]
        s = np.flatnonzero(side * (adverse[5:] - stop) <= 0)
        t = np.flatnonzero(side * (favour[5:] - target) >= 0)
        si = s[0] + 5 if len(s) else BARS
        ti = t[0] + 5 if len(t) else BARS
        if si == ti == BARS:
            exit_px, em = p.close[d, -1], BARS
        elif si <= ti:
            o = p.open[d, si]
            exit_px, em = (min(o, stop) if side > 0 else max(o, stop)), si
        else:
            exit_px, em = target, ti
        rows.append((d, side, 5, em, entry, exit_px, risk / entry))
    return pd.DataFrame(rows, columns=["d", "side", "entry", "exit", "entry_px",
                                       "exit_px", "risk"])
