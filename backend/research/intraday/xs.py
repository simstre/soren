"""Cross-sectional intraday pattern search on liquid stocks. See PREREGISTRATION_STOCKS.md.

    python -m research.intraday.xs --data DIR --out DIR             # search + confirm
    python -m research.intraday.xs --data DIR --out DIR --holdout   # final test, once

DIR holds
  universe.parquet    month (first day of month), symbol
  daily.parquet       symbol, date, open, close (split and dividend adjusted), dollar_volume
  bars5/*.parquet     symbol, ts (New York time), open, high, low, close, volume, trade_count, vwap
"""

from __future__ import annotations

import argparse
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

from .discover import CONFIRM_END, SEARCH_END, finish, labels, net_t

B = 78                                             # 5-minute bars in a session
TIMES5 = np.array([1, *range(6, 73, 6)])           # entry bar; features use bars before it
FIELDS = ["open", "high", "low", "close", "volume", "trade_count", "vwap"]
STOCK_STATES = ["rel_volume", "gap_size", "vol_level"]
MARKET_STATES = ["market_move", "market_vol"]
COST = 4e-4                                        # round trip, per unit of gross exposure
MIN_NAMES = 30


def build_cubes(folder: Path, cache: Path):
    """Write day x bar x symbol arrays to ``cache`` and return (dates, symbols)."""
    files = sorted((folder / "bars5").glob("*.parquet"))
    uni = pd.read_parquet(folder / "universe.parquet")
    symbols = pd.Index(sorted(uni.symbol.unique()))
    days = set()
    for f in files:
        ts = pd.read_parquet(f, columns=["ts"]).ts
        days |= set(pd.DatetimeIndex(ts).tz_localize(None).normalize().unique())
    dates = pd.DatetimeIndex(sorted(days))
    cache.mkdir(parents=True, exist_ok=True)
    shape = (len(dates), B, len(symbols))
    cubes = {c: np.lib.format.open_memmap(cache / f"{c}.npy", "w+", np.float32, shape) for c in FIELDS}
    for c in cubes.values():
        c[:] = np.nan
    for f in files:
        df = pd.read_parquet(f)
        ts = pd.DatetimeIndex(df.ts).tz_localize(None)
        bar = (ts.hour * 60 + ts.minute - 570) // 5
        si = symbols.get_indexer(df.symbol)
        ok = (bar >= 0) & (bar < B) & (si >= 0)
        di = dates.get_indexer(ts.normalize())
        for c in FIELDS:
            cubes[c][di[ok], bar[ok], si[ok]] = df[c].to_numpy(np.float32)[ok]
    for c in cubes.values():
        c.flush()
    seen = np.isfinite(cubes["close"])
    traded = seen.any(1).sum(1)
    late = seen[:, 72:].any(1).sum(1)
    full = late > 0.5 * np.maximum(traded, 1)       # early closes have no bars in the last half hour
    pd.DataFrame({"date": dates, "full": full}).to_parquet(cache / "dates.parquet")
    pd.Series(symbols).to_frame("symbol").to_parquet(cache / "symbols.parquet")
    return dates, symbols


def fill(raw: dict[str, np.ndarray]):
    """Pad missing bars with the last price and no volume, and record which bars are real.

    ``open_next`` is the open of the next real bar, the first price at which an
    exit could trade after a halt.
    """
    seen = np.isfinite(raw["close"])
    first = pd.DataFrame(raw["open"]).bfill(axis=1).iloc[:, 0].to_numpy()
    c = pd.DataFrame(raw["close"]).ffill(axis=1).to_numpy()
    c = np.where(np.isfinite(c), c, first[:, None])
    before = np.column_stack([first, c[:, :-1]])
    out = {"close": c, "seen": seen}
    for k in ("open", "high", "low", "vwap"):
        out[k] = np.where(seen, raw[k], before).astype(float)
    for k in ("volume", "trade_count"):
        out[k] = np.where(seen, raw[k], 0.0).astype(float)
    nxt = pd.DataFrame(np.where(seen, raw["open"], np.nan)).bfill(axis=1).to_numpy()
    out["open_next"] = np.where(np.isfinite(nxt), nxt, c[:, -1:])
    return out


def norm(x: np.ndarray) -> np.ndarray:
    """Average of the previous 14 days (at least 10 present), column by column."""
    return pd.DataFrame(x).rolling(14, min_periods=10).mean().shift(1).to_numpy()


def daily_measures(open_: pd.DataFrame, close: pd.DataFrame, dollar_volume: pd.DataFrame):
    """Per-day measures (date x symbol) on the full trading calendar, early closes included."""
    r = close.pct_change(fill_method=None)
    dvol = r.rolling(14, min_periods=10).std().shift(1)
    return {"gap": (open_ / close.shift(1) - 1) / dvol, "prev_day": r.shift(1) / dvol,
            "prev_5_days": close.pct_change(5, fill_method=None).shift(1) / dvol, "vol_level": dvol,
            "dollar_volume": dollar_volume.rolling(60, min_periods=40).median().shift(1)}


def stock_features(b: dict[str, np.ndarray], daily: dict[str, np.ndarray]):
    """Day x decision-time features and targets for one stock.

    Column j uses bars before TIMES5[j]. A stock is tradable at a decision only
    if it has real bars at 09:30, just before the decision and at the entry.
    """
    k = TIMES5 - 1
    seen = b["seen"]
    o, c = b["open"][:, :1], b["close"]
    dollars = b["volume"] * b["vwap"]               # unaffected by splits, unlike share volume
    dv = np.asarray(daily["vol_level"], float)[:, None]
    logc = np.log(np.column_stack([b["open"][:, 0], c]))
    r1 = np.diff(logc, axis=1)
    hi, lo = np.maximum.accumulate(b["high"], 1), np.minimum.accumulate(b["low"], 1)
    bars = np.arange(B)[None]
    since_hi = bars - np.maximum.accumulate(np.where(b["high"] >= hi, bars, 0), 1)
    since_lo = bars - np.maximum.accumulate(np.where(b["low"] <= lo, bars, 0), 1)
    day = lambda s: np.repeat(np.asarray(s, float)[:, None], len(TIMES5), 1)
    back = lambda n: c[:, k] / np.where(k - n >= 0, c[:, np.maximum(k - n, 0)], o) - 1
    some = np.where(seen.any(1), 1.0, np.nan)[:, None]
    with np.errstate(divide="ignore", invalid="ignore"):
        cum_d = np.cumsum(dollars, 1) * some
        vwap = cum_d / np.cumsum(b["volume"], 1)
        size = (cum_d / np.cumsum(b["trade_count"], 1))[:, k]
        rv = np.cumsum(r1**2, 1)[:, k] * some
        last = dollars[:, k] * some
        f = {
            "gap": day(daily["gap"]),
            "move_since_open": (c[:, k] / o - 1) / dv,
            "move_30m": back(6) / dv,
            "move_5m": back(1) / dv,
            "range_position": (c[:, k] - lo[:, k]) / (hi[:, k] - lo[:, k]),
            "vs_vwap": (c[:, k] / vwap[:, k] - 1) / dv,
            "vol_today": rv / norm(rv),
            "rel_volume": cum_d[:, k] / norm(cum_d[:, k]),
            "trade_size": size / norm(size),
            "volume_burst": last / norm(last),
            "efficiency": np.abs(logc[:, TIMES5] - logc[:, :1]) / np.cumsum(np.abs(r1), 1)[:, k],
            "since_high": since_hi[:, k] / TIMES5,
            "since_low": since_lo[:, k] / TIMES5,
            "prev_day": day(daily["prev_day"]),
            "prev_5_days": day(daily["prev_5_days"]),
            "prev_last_30m": day(pd.Series(c[:, -1] / c[:, 71] - 1).shift(1)) / dv,
            "vol_level": day(daily["vol_level"]),
            "dollar_volume": day(daily["dollar_volume"]),
        }
        f["gap_size"] = np.abs(f["gap"])
        ok = seen[:, :1] & seen[:, k] & seen[:, TIMES5]
        f = {n: np.where(ok & np.isfinite(x), x, np.nan) for n, x in f.items()}
        y = []
        for delay in (0, 1):                        # entry at the decision bar, then one bar later
            t = TIMES5 + delay
            entry = np.where(seen[:, t], b["open"][:, t], np.nan)
            later = np.where((t + 6 < B)[None], b["open_next"][:, np.minimum(t + 6, B - 1)], c[:, -1:])
            y += [later / entry - 1, c[:, -1:] / entry - 1]
    return f, np.stack(y)


def load(folder: Path, cache: Path, end: pd.Timestamp | None):
    """Features (day x time x symbol), targets, membership. Days after ``end`` are cut first."""
    done = cache / "symbols.parquet"
    newest = max(p.stat().st_mtime for p in [folder / "universe.parquet", *(folder / "bars5").glob("*.parquet")])
    if not done.exists() or done.stat().st_mtime < newest:
        build_cubes(folder, cache)
    cal = pd.read_parquet(cache / "dates.parquet")
    symbols = pd.Index(pd.read_parquet(done).symbol)
    keep = cal.full.to_numpy() & (True if end is None else (cal.date <= end).to_numpy())
    rows = np.flatnonzero(keep)                     # full sessions only; early closes are skipped
    dates = pd.DatetimeIndex(cal.date[keep])
    n = len(dates)
    cubes = {c: np.load(cache / f"{c}.npy", mmap_mode="r") for c in FIELDS}
    daily = pd.read_parquet(folder / "daily.parquet")
    daily["date"] = pd.to_datetime(daily.date)
    daily = daily[daily.date <= dates[-1]]
    wide = [daily.pivot(index="date", columns="symbol", values=c).reindex(columns=symbols)
            for c in ("open", "close", "dollar_volume")]
    dm = {k: v.reindex(dates).to_numpy() for k, v in daily_measures(*wide).items()}
    uni = pd.read_parquet(folder / "universe.parquet")
    month = pd.to_datetime(uni.month).dt.to_period("M")
    pairs = set(zip(month, uni.symbol))
    dmonth = dates.to_period("M")
    member = np.array([[(m, s) in pairs for s in symbols] for m in dmonth.unique()])
    member = member[pd.Index(dmonth.unique()).get_indexer(dmonth)]

    F, Y = None, np.full((4, n, len(TIMES5), len(symbols)), np.nan, np.float32)
    for i, s in enumerate(symbols):
        b = fill({c: np.asarray(cubes[c][:, :, i], float)[rows] for c in FIELDS})
        f, y = stock_features(b, {k: v[:, i] for k, v in dm.items()})
        if F is None:
            F = {k: np.full((n, len(TIMES5), len(symbols)), np.nan, np.float32) for k in f}
        for k, x in f.items():
            F[k][:, :, i] = x
        Y[:, :, :, i] = y
    return dates, symbols, F, Y, member


def cuts(x: np.ndarray, qs):
    """Quantiles along the last axis, ignoring NaN (linear interpolation)."""
    srt = np.sort(x, -1)
    n = np.isfinite(x).sum(-1, keepdims=True)
    out = []
    for q in qs:
        pos = np.maximum(q * (n - 1), 0)
        lo = np.floor(pos).astype(int)
        hi = np.minimum(lo + 1, np.maximum(n - 1, 0))
        a, b = np.take_along_axis(srt, lo, -1), np.take_along_axis(srt, hi, -1)
        out.append(np.where(n > 0, a + (b - a) * (pos - lo), np.nan))
    return out


def thirds(x: np.ndarray):
    """Masks for the bottom, middle and top third of each day-time cross-section."""
    a, b = cuts(x, [1 / 3, 2 / 3])
    with np.errstate(invalid="ignore"):
        return [x <= a, (x > a) & (x <= b), x > b]


def decile_pnl(x: np.ndarray, Y: np.ndarray):
    """Long the top tenth, short the bottom tenth. Returns gross (targets x day x time) and active."""
    lo, hi = cuts(x, [0.1, 0.9])
    with np.errstate(invalid="ignore", divide="ignore"):
        L, S = x >= hi, x <= lo
        ok = (np.isfinite(x).sum(-1) >= MIN_NAMES) & (hi > lo)[..., 0]
        Yz = np.nan_to_num(Y)
        g = ((L * Yz).sum(-1) / L.sum(-1) - (S * Yz).sum(-1) / S.sum(-1)) / 2
    return np.where(ok, g, 0.0), ok


def rules(F: dict, member: np.ndarray, fit: np.ndarray):
    """Yield (name, feature array with untradable entries set to NaN)."""
    m = member[:, None, :]
    base = {n: np.where(m, x, np.nan) for n, x in F.items() if n != "gap_size"}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mkt = {"market_move": np.nanmean(base["move_since_open"], -1),
               "market_vol": np.nanmean(np.log(base["vol_today"]), -1)}
    day_masks = {}
    for n, x in mkt.items():
        a, b = np.nanquantile(x[fit], [1 / 3, 2 / 3], axis=0)
        day_masks[n] = [x <= a, (x > a) & (x <= b), x > b]
    stock_masks = {n: thirds(np.where(m, F[n], np.nan)) for n in STOCK_STATES}
    for n, x in base.items():
        yield n, x
        for st in STOCK_STATES:
            if st != n and not (st == "gap_size" and n == "gap"):
                for lvl, mask in zip(("low", "mid", "high"), stock_masks[st]):
                    yield f"{n} | {st}={lvl}", np.where(mask, x, np.nan)
        for st in MARKET_STATES:
            for lvl, mask in zip(("low", "mid", "high"), day_masks[st]):
                yield f"{n} | {st}={lvl}", np.where(mask[:, :, None], x, np.nan)


def all_pnl(F, Y, member, fit):
    """Gross profit and cost per rule and day, plus the same with entry one bar later."""
    names, g, act = [], [], []
    for name, x in rules(F, member, fit):
        gi, ok = decile_pnl(x, Y)
        names.append(name); g.append(gi.transpose(0, 2, 1)); act.append(ok.T)
    g, act = np.array(g, np.float32), np.array(act, np.float32) * COST
    H, _, T, D = g.shape
    stack = lambda a30, acl: np.concatenate([a30.reshape(H * T, D), acl.reshape(H * T, D), a30.mean(1)])
    return names, stack(g[:, 0], g[:, 1]), stack(act, act), stack(g[:, 2], g[:, 3])


def luck(G, K, n=500, block=5, seed=11):
    """Best net t-statistic when no rule has an edge: block bootstrap of recentred profits."""
    rng = np.random.default_rng(seed)
    G0 = G - G.mean(1, keepdims=True)
    D = G.shape[1]
    best = []
    for _ in range(n):
        ix = (rng.integers(0, D, -(-D // block))[:, None] + np.arange(block)).ravel()[:D] % D
        best.append(net_t(G0[:, ix], K[:, ix])[0].max())
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--holdout", action="store_true")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    dates, symbols, F, Y, member = load(a.data, a.data / "cache", None if a.holdout else CONFIRM_END)
    start = 80
    dates, Y, member = dates[start:], Y[:, start:], member[start:]
    F = {n: v[start:] for n, v in F.items()}
    search = dates <= SEARCH_END
    names, G, K, G_late = all_pnl(F, Y, member, search)
    lab = labels(names)
    best = luck(G[:, search], K[:, search])
    finish(a.out, a.holdout, lab, G, K, dates, best,
           {"symbols_ever": len(symbols), "avg_members": float(member.sum(1).mean())},
           name="stocks", G_late=G_late)


if __name__ == "__main__":
    main()
