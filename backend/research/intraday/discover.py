"""Search the price data for intraday patterns. See PREREGISTRATION_DISCOVERY.md.

    python -m research.intraday.discover --data DIR --out DIR             # search + confirm
    python -m research.intraday.discover --data DIR --out DIR --holdout   # final test, once
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .engine import BARS, Panel, build_panel, cost_rate, stats
from .run import ETFS, bootstrap

TIMES = np.array([5, *range(30, 361, 30)])        # minute of entry; features use bars before it
SEARCH_END, CONFIRM_END = pd.Timestamp("2019-12-31"), pd.Timestamp("2022-12-31")
STATES = ["vol_regime", "vol_today", "tick_volume", "gap", "spread"]
N = 14


def _norm(x: np.ndarray, n: int = N) -> np.ndarray:
    """Average of the previous ``n`` days, column by column."""
    return pd.DataFrame(x).rolling(n).mean().shift(1).to_numpy()


def features(p: Panel, spread: np.ndarray) -> dict[str, np.ndarray]:
    """Day x decision-time arrays. Column j uses bars up to minute TIMES[j] - 1."""
    k = TIMES - 1
    o, c = p.open[:, :1], p.close
    dv = p.daily_vol[:, None]
    logc = np.log(np.column_stack([p.open[:, 0], c]))
    r1 = np.diff(logc, axis=1)
    hi, lo = np.maximum.accumulate(p.high, 1), np.minimum.accumulate(p.low, 1)
    mins = np.arange(BARS)[None]
    since_hi = mins - np.maximum.accumulate(np.where(p.high >= hi, mins, 0), 1)
    since_lo = mins - np.maximum.accumulate(np.where(p.low <= lo, mins, 0), 1)
    avg_px = np.cumsum((p.high + p.low + c) / 3, 1) / (mins + 1)
    move = (c / o - 1)[:, k]
    back = lambda n: c[:, k] / np.where(k - n >= 0, c[:, np.maximum(k - n, 0)], o) - 1
    rv, path = np.cumsum(r1**2, 1)[:, k], np.cumsum(np.abs(r1), 1)[:, k]
    vol = np.cumsum(p.volume, 1)[:, k]
    sp = pd.DataFrame(spread).T.rolling(5, min_periods=1).mean().T.to_numpy()[:, k]
    last = pd.Series(c[:, -1])
    day = lambda s: np.repeat(np.asarray(s, float)[:, None], len(TIMES), 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        f = {
            "gap": day(p.open[:, 0] / p.prev_close - 1) / dv,
            "move_since_open": move / _norm(np.abs(move)),
            "move_30m": back(30) / dv,
            "move_5m": back(5) / dv,
            "range_position": (c[:, k] - lo[:, k]) / (hi[:, k] - lo[:, k]),
            "vs_average_price": (c[:, k] / avg_px[:, k] - 1) / dv,
            "vol_today": rv / _norm(rv),
            "tick_volume": vol / _norm(vol),
            "spread": sp / _norm(sp),
            "efficiency": np.abs(logc[:, TIMES] - logc[:, :1]) / path,
            "since_high": since_hi[:, k] / TIMES,
            "since_low": since_lo[:, k] / TIMES,
            "prev_day": day(last.pct_change().shift(1)) / dv,
            "prev_5_days": day(last.pct_change(5).shift(1)) / dv,
            "prev_last_30m": day(pd.Series(c[:, -1] / c[:, 359] - 1).shift(1)) / dv,
            "vol_regime": day(p.daily_vol / pd.Series(p.daily_vol).rolling(250, min_periods=60)
                              .median().shift(1)),
            "_move_raw": move,
        }
    return f


def targets(p: Panel):
    """Returns from the entry minute's open: 30 minutes on, and to the close."""
    entry = p.open[:, TIMES]
    later = np.where((TIMES + 30 < BARS)[None], p.open[:, np.minimum(TIMES + 30, BARS - 1)],
                     p.close[:, -1:])
    y = np.stack([later / entry - 1, p.close[:, -1:] / entry - 1])
    return y, 2 * cost_rate(entry, p.symbol not in ETFS)


def grid(bars: pd.DataFrame, col: str, dates: pd.DatetimeIndex) -> np.ndarray:
    b = bars[~bars.index.duplicated()].between_time("09:30", "15:59")
    day = pd.DatetimeIndex(b.index.tz_localize(None).normalize())
    keep = day.isin(dates)
    g = np.full((len(dates), BARS), np.nan)
    g[dates.get_indexer(day[keep]), (b.index.hour * 60 + b.index.minute - 570)[keep]] = \
        b[col].to_numpy(float)[keep]
    return pd.DataFrame(g).ffill(axis=1).bfill(axis=1).to_numpy()


def load(folder: Path, end: pd.Timestamp | None):
    """Feature, target and cost arrays shaped day x time x symbol."""
    panels, spreads = {}, {}
    for f in sorted(folder.glob("*_1m.parquet")):
        s = f.stem[:-3]
        if s not in ETFS:
            continue
        bars = pd.read_parquet(f)
        if end is not None:
            bars = bars[bars.index.tz_localize(None) <= end + pd.Timedelta(days=1)]
        d = folder / f"{s}_div.csv"
        panels[s] = build_panel(s, bars, pd.read_csv(d, index_col=0).iloc[:, 0] if d.exists() else None)
        spreads[s] = bars
    dates = None
    for p in panels.values():
        dates = p.dates if dates is None else dates.intersection(p.dates)
    F, Y, C = [], [], []
    for s, p in panels.items():
        feats = features(p, grid(spreads[s], "spread_bp", p.dates))
        ix = p.dates.get_indexer(dates)
        F.append({n: v[ix] for n, v in feats.items()})
        y, cost = targets(p)
        Y.append(y[:, ix]); C.append(cost[ix])
    F = {n: np.stack([f[n] for f in F], -1) for n in F[0]}
    raw = F.pop("_move_raw")
    scale = np.stack([_norm(np.abs(raw[..., i])) for i in range(raw.shape[-1])], -1)
    F["vs_other_etfs"] = (raw - raw.mean(-1, keepdims=True)) / scale
    return dates, list(panels), F, np.stack(Y, -1), np.stack(C, -1)


def signals(F: dict, dates: pd.DatetimeIndex, fit: np.ndarray):
    """Base rules as -1/0/+1 arrays, day x time x symbol. Cut points come from ``fit`` days."""
    cut = lambda x, q: np.nanquantile(x[fit], q, axis=(0, 2))[None, :, None]
    with np.errstate(invalid="ignore"):
        ext = {n: (x >= cut(x, 0.8)).astype(np.int8) - (x <= cut(x, 0.2)).astype(np.int8)
               for n, x in F.items()}
        third = {n: [(F[n] <= cut(F[n], 1 / 3)), (F[n] > cut(F[n], 1 / 3)) & (F[n] <= cut(F[n], 2 / 3)),
                     (F[n] > cut(F[n], 2 / 3))] for n in STATES}
    names, S = ["always"], [np.ones_like(ext["gap"])]
    for d, w in enumerate(["Mon", "Tue", "Wed", "Thu", "Fri"]):
        names.append(f"weekday={w}")
        S.append(np.broadcast_to((dates.day_of_week == d)[:, None, None], S[0].shape).astype(np.int8))
    for n, s in ext.items():
        names.append(n); S.append(s)
        for st in STATES:
            if st != n:
                for lvl, m in zip(("low", "mid", "high"), third[st]):
                    names.append(f"{n} | {st}={lvl}"); S.append(s * m)
    return names, np.stack(S)


def rule_pnl(S, Y, C):
    """Gross profit and cost per day for every rule x (time, horizon), averaged over symbols.

    Order: per-time rules for the 30-minute horizon, then to-the-close, then the
    30-minute rule pooled over all times.
    """
    Sf = S.astype(np.float32)
    g = [np.einsum("hdts,dts->htd", Sf, Y[i].astype(np.float32)) / S.shape[-1] for i in (0, 1)]
    c = np.einsum("hdts,dts->htd", np.abs(Sf), C.astype(np.float32)) / S.shape[-1]
    H, T, D = c.shape
    G = np.concatenate([g[0].reshape(H * T, D), g[1].reshape(H * T, D), g[0].mean(1)])
    return G, np.concatenate([c.reshape(H * T, D), c.reshape(H * T, D), c.mean(1)])


def labels(names):
    clock = [f"{9 + (30 + m) // 60}:{(30 + m) % 60:02d}" for m in TIMES]
    per = lambda hz: [f"{n} @ {t} {hz}" for n in names for t in clock]
    return per("for 30m") + per("to close") + [f"{n} @ all times for 30m" for n in names]


def tstat(x):
    sd = x.std(-1, ddof=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(sd > 0, x.mean(-1) / sd * np.sqrt(x.shape[-1]), 0.0)


def net_t(G, C):
    side = np.where(G.mean(-1) >= 0, 1.0, -1.0)
    return tstat(side[:, None] * G - C), side


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--holdout", action="store_true")
    ap.add_argument("--shuffles", type=int, default=200)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)

    dates, syms, F, Y, C = load(a.data, None if a.holdout else CONFIRM_END)
    start = 80
    dates, Y, C = dates[start:], Y[:, start:], C[start:]
    F = {n: v[start:] for n, v in F.items()}
    search = dates <= SEARCH_END
    names, S = signals(F, dates, search)
    lab = labels(names)
    G, K = rule_pnl(S, Y, C)

    rng = np.random.default_rng(11)
    best = []
    for _ in range(a.shuffles):
        perm = rng.permutation(search.sum())
        g, k = rule_pnl(S[:, search], Y[:, search][:, perm], C[search][perm])
        best.append(net_t(g, k)[0].max())
    finish(a.out, a.holdout, lab, G, K, dates, best, {"symbols": syms})


def finish(out_dir: Path, holdout: bool, lab, G, K, dates, best, extra: dict, name="discover",
           G_late=None):
    """Rank on the search period, confirm the top 20, and (with ``holdout``) run the final test."""
    search, confirm = dates <= SEARCH_END, (dates > SEARCH_END) & (dates <= CONFIRM_END)
    t_search, side = net_t(G[:, search], K[:, search])
    bar = float(np.percentile(best, 95))
    net = side[:, None] * G - K
    order, kept = np.argsort(-t_search), []
    for i in order:
        if len(kept) == 20:
            break
        if all(abs(np.corrcoef(net[i, search], net[j, search])[0, 1]) < 0.7 for j in kept):
            kept.append(int(i))
    t_conf = tstat(net[kept][:, confirm])
    out = {**extra, "first_day": str(dates[0].date()), "last_day": str(dates[-1].date()),
           "days": {"search": int(search.sum()), "confirm": int(confirm.sum())},
           "rules_tested": len(lab), "luck_bar_t": bar, "median_luck_best_t": float(np.median(best)),
           "rules_beating_luck_bar": int((t_search > bar).sum()), "kept": []}
    confirmed = []
    for i, tc in zip(kept, t_conf):
        active = float((K[i, search] > 0).mean())
        ok = bool(tc >= 2.8)
        out["kept"].append({
            "rule": lab[i], "direction": "with" if side[i] > 0 else "against",
            "search_t": float(t_search[i]), "confirm_t": float(tc), "confirmed": ok,
            "days_active": active,
            "search_net_bp_per_day": float(net[i, search].mean() * 1e4),
            "confirm_net_bp_per_day": float(net[i, confirm].mean() * 1e4),
            "confirm_gross_bp_per_day": float((side[i] * G[i, confirm]).mean() * 1e4)})
        if G_late is not None:
            late = side[i] * G_late[i] - K[i]
            out["kept"][-1]["search_t_entry_one_bar_later"] = float(tstat(late[search]))
            out["kept"][-1]["confirm_t_entry_one_bar_later"] = float(tstat(late[confirm]))
        if ok:
            confirmed.append(i)
    out["confirmed"] = [lab[i] for i in confirmed]

    if holdout:
        frozen = json.loads((out_dir / f"{name}.json").read_text())["confirmed"]
        if frozen != out["confirmed"]:
            raise SystemExit(f"confirmed rules differ from the saved search: {frozen} vs {out['confirmed']}")
    if holdout and confirmed:
        final = dates > CONFIRM_END
        idx = dates[final]
        combo = pd.Series(net[confirmed][:, final].mean(0), idx)
        double = pd.Series((side[confirmed, None] * G[confirmed] - 2 * K[confirmed])[:, final].mean(0), idx)
        out["final"] = {"combined": stats(combo), "combined_double_cost": stats(double),
                        "bootstrap": bootstrap(combo),
                        "yearly": {int(y): stats(g) for y, g in combo.groupby(combo.index.year)},
                        "by_rule": {lab[i]: stats(pd.Series(net[i, final], idx)) for i in confirmed},
                        "confirm_period_combined": stats(pd.Series(
                            net[confirmed][:, confirm].mean(0), dates[confirm]))}
        if G_late is not None:
            late = (side[confirmed, None] * G_late[confirmed] - K[confirmed])[:, final].mean(0)
            out["final"]["combined_entry_one_bar_later"] = stats(pd.Series(late, idx))
        pd.DataFrame(net[confirmed].T, dates, [lab[i] for i in confirmed]).to_csv(
            out_dir / f"{name}_rules_daily.csv", float_format="%.8f")
    f = out_dir / (f"{name}_final.json" if holdout else f"{name}.json")
    f.write_text(json.dumps(out, indent=1, default=float))
    print(json.dumps(out, indent=1, default=float))


if __name__ == "__main__":
    main()
