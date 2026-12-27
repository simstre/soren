"""Vectorised day x minute backtester for strategies that are flat by the close.

Position ``pos[d, m]`` is held from the open of minute ``m`` and may depend only
on bars up to ``m - 1``. Trades fill at that open and pay a cost on turnover.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

BARS = 390  # 09:30 to 15:59


@dataclass(frozen=True)
class Panel:
    symbol: str
    dates: pd.DatetimeIndex
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    prev_close: np.ndarray  # previous session's close, less any dividend going ex today
    daily_vol: np.ndarray   # std of the 14 daily returns before today

    def between(self, start=None, end=None) -> "Panel":
        keep = np.ones(len(self.dates), bool)
        if start is not None:
            keep &= self.dates >= pd.Timestamp(start)
        if end is not None:
            keep &= self.dates <= pd.Timestamp(end)
        arrays = {k: getattr(self, k)[keep] for k in
                  ("open", "high", "low", "close", "volume", "prev_close", "daily_vol")}
        return replace(self, dates=self.dates[keep], **arrays)


def build_panel(symbol: str, bars: pd.DataFrame, dividends: pd.Series | None = None,
                max_missing: int = 20, vol_days: int = 14) -> Panel:
    """Build a panel from 1-minute bars with a New York time index.

    Days with more than ``max_missing`` absent minutes (including early closes)
    are not traded, but their last price still serves as the next day's
    previous close.
    """
    bars = bars[~bars.index.duplicated()].sort_index()
    bars = bars.between_time("09:30", "15:59")
    idx = bars.index
    minute = idx.hour * 60 + idx.minute - 570
    day = pd.DatetimeIndex(idx.tz_localize(None).normalize())
    dates, row = np.unique(day.values, return_inverse=True)
    dates = pd.DatetimeIndex(dates)

    grid = {}
    for col in ("open", "high", "low", "close", "volume"):
        g = np.full((len(dates), BARS), np.nan)
        g[row, minute] = bars[col].to_numpy(float)
        grid[col] = g
    present = np.isfinite(grid["close"]).sum(1)

    # A missing minute is a flat bar at the last traded price.
    first_open = pd.DataFrame(grid["open"]).bfill(axis=1).iloc[:, 0].to_numpy()
    filled = pd.DataFrame(grid["close"]).ffill(axis=1)
    filled = filled.apply(lambda c: c.fillna(pd.Series(first_open)))
    close = filled.to_numpy()
    before = np.column_stack([first_open, close[:, :-1]])
    gap = ~np.isfinite(grid["close"])
    for col in ("open", "high", "low"):
        grid[col] = np.where(gap, before, grid[col])
    grid["close"] = np.where(gap, before, close)
    grid["volume"] = np.nan_to_num(grid["volume"])

    last = pd.Series(grid["close"][:, -1], index=dates)
    div = pd.Series(0.0, index=dates)
    if dividends is not None and len(dividends):
        d = dividends.copy()
        d.index = pd.DatetimeIndex(pd.to_datetime(d.index)).tz_localize(None).normalize()
        div = d.reindex(dates).fillna(0.0)
    prev = last.shift(1) - div
    rets = last / prev - 1
    vol = rets.rolling(vol_days).std().shift(1)

    keep = present >= BARS - max_missing
    return Panel(symbol, dates[keep], *(grid[c][keep] for c in
                 ("open", "high", "low", "close", "volume")),
                 prev.to_numpy()[keep], vol.to_numpy()[keep])


def cost_rate(price, single_stock: bool = False, mult: float = 1.0):
    """One-way cost as a fraction of traded value."""
    if single_stock:
        return np.full_like(np.asarray(price, float), 2e-4 * mult)
    return np.maximum(0.01 / np.asarray(price, float), 0.5e-4) * mult


@dataclass
class Result:
    daily: pd.Series       # net return per day at 1x size
    gross: pd.Series
    turnover: pd.Series    # sum of absolute position changes per day
    trades: pd.DataFrame   # date, side, entry, exit (minute), gross, net


def run_positions(p: Panel, pos: np.ndarray, single_stock=False, cost_mult=1.0) -> Result:
    """Evaluate a target-position grid. Sizes are fractions of start-of-day equity."""
    pos = np.nan_to_num(pos)
    ref = p.open[:, :1]
    nxt = np.column_stack([p.open[:, 1:], p.close[:, -1]])
    pnl = pos * (nxt - p.open) / ref
    step = np.diff(np.column_stack([np.zeros(len(pos)), pos, np.zeros(len(pos))]), axis=1)
    px = np.column_stack([p.open, p.close[:, -1]])
    cost = np.abs(step) * px / ref * cost_rate(px, single_stock, cost_mult)
    gross, net = pnl.sum(1), pnl.sum(1) - cost.sum(1)

    rows = []
    for d in np.flatnonzero(np.abs(pos).sum(1)):
        change = np.flatnonzero(step[d])
        for a, b in zip(change[:-1], change[1:]):
            q = pos[d, a]
            if q == 0:
                continue
            g = q * (px[d, b] - px[d, a]) / ref[d, 0]
            c = abs(q) * (px[d, a] * cost_rate(px[d, a], single_stock, cost_mult)
                          + px[d, b] * cost_rate(px[d, b], single_stock, cost_mult)) / ref[d, 0]
            rows.append((p.dates[d], np.sign(q), a, b, g, g - c))
    trades = pd.DataFrame(rows, columns=["date", "side", "entry", "exit", "gross", "net"])
    return Result(pd.Series(net, p.dates), pd.Series(gross, p.dates),
                  pd.Series(np.abs(step).sum(1), p.dates), trades)


def vol_target_size(p: Panel, target=0.02, cap=4.0) -> np.ndarray:
    size = np.minimum(cap, target / p.daily_vol)
    return np.where(np.isfinite(size), size, 0.0)


def stats(r: pd.Series) -> dict:
    r = r.dropna()
    eq = (1 + r).cumprod()
    years = len(r) / 252
    dd = eq / np.maximum(eq.cummax(), 1.0) - 1
    sd = r.std()
    return {
        "days": len(r),
        "total": eq.iloc[-1] - 1,
        "cagr": eq.iloc[-1] ** (1 / years) - 1,
        "vol": sd * np.sqrt(252),
        "sharpe": r.mean() / sd * np.sqrt(252) if sd > 0 else 0.0,
        "max_dd": dd.min(),
        "t": r.mean() / sd * np.sqrt(len(r)) if sd > 0 else 0.0,
    }
