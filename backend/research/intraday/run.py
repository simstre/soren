"""Run the pre-registered intraday study.

    cd backend
    python -m research.intraday.run --data DIR --out DIR             # development only
    python -m research.intraday.run --data DIR --out DIR --holdout   # opens the holdout

DIR holds <SYMBOL>_1m.parquet (New York time index; open, high, low, close,
volume at mid price) and optionally <SYMBOL>_div.csv (date, dividend).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import strategies as S
from .engine import Result, build_panel, cost_rate, run_positions, stats, vol_target_size

SPLIT = "2022-12-31"
CORE = ["SPY", "QQQ"]
ETFS = {"SPY", "QQQ", "IWM", "DIA"}
GRIDS = {"noise": S.noise_area, "last30": S.last_half_hour, "vwap_revert": S.vwap_revert}
NAMES = [*GRIDS, "orb5"]


def load(folder: Path, symbol: str, max_missing: int = 20):
    bars = pd.read_parquet(folder / f"{symbol}_1m.parquet")
    f = folder / f"{symbol}_div.csv"
    div = pd.read_csv(f, index_col=0).iloc[:, 0] if f.exists() else None
    return build_panel(symbol, bars, div, max_missing)


def run_orb(p, cost_mult=1.0) -> Result:
    t = S.orb5_trades(p)
    stock = p.symbol not in ETFS
    o = p.open[t.d, 0]
    gross = t.side * (t.exit_px - t.entry_px) / o
    cost = (t.entry_px * cost_rate(t.entry_px, stock, cost_mult)
            + t.exit_px * cost_rate(t.exit_px, stock, cost_mult)) / o
    trades = pd.DataFrame({"date": p.dates[t.d], "side": t.side, "entry": t.entry,
                           "exit": t.exit, "gross": gross, "net": gross - cost})
    day = lambda c: trades.set_index("date")[c].reindex(p.dates).fillna(0.0)
    return Result(day("net"), day("gross"), (day("side") != 0) * 2.0, trades)


def run(p, name, cost_mult=1.0) -> Result:
    if name == "orb5":
        return run_orb(p, cost_mult)
    return run_positions(p, GRIDS[name](p), p.symbol not in ETFS, cost_mult)


def cut(x, start, end):
    return x[(x.index >= pd.Timestamp(start)) & (x.index <= pd.Timestamp(end))]


def combine(parts: list[pd.Series]) -> pd.Series:
    return pd.concat(parts, axis=1, join="inner").mean(axis=1)


def random_direction(res: list[Result], start, end, n=2000, seed=7) -> dict:
    """Keep every trade's time and size, flip a fair coin for its direction.

    Both ETFs share one coin per day, since they move together.
    """
    rng = np.random.default_rng(seed)
    frames = []
    for r in res:
        t = r.trades[(r.trades.date >= pd.Timestamp(start)) & (r.trades.date <= pd.Timestamp(end))]
        frames.append(t.assign(cost=t.gross - t.net))
    t = pd.concat(frames)
    g = t.groupby("date")[["gross", "cost"]].sum() / len(res)
    index = combine([cut(r.daily, start, end) for r in res]).index
    g = g.reindex(index).fillna(0.0)
    flips = rng.choice([-1.0, 1.0], size=(n, len(g)))
    sims = flips * g.gross.to_numpy() - g.cost.to_numpy()
    sh = sims.mean(1) / sims.std(1, ddof=1) * np.sqrt(252)
    real = (g.gross - g.cost)
    real = real.mean() / real.std() * np.sqrt(252)
    return {"real": real, "median": float(np.median(sh)), "beats": float((real > sh).mean())}


def bootstrap(r: pd.Series, n=5000, block=20, seed=7) -> dict:
    rng = np.random.default_rng(seed)
    x, L = r.to_numpy(), len(r)
    k = int(np.ceil(L / block))
    ix = (rng.integers(0, L, (n, k))[:, :, None] + np.arange(block)).reshape(n, -1)[:, :L] % L
    s = x[ix]
    sh = s.mean(1) / s.std(1, ddof=1) * np.sqrt(252)
    return {"p5": float(np.percentile(sh, 5)), "p50": float(np.percentile(sh, 50)),
            "p95": float(np.percentile(sh, 95)), "p_loss": float((s.mean(1) <= 0).mean())}


def deflated_sharpe(r: pd.Series, trial_sharpes: list[float]) -> float:
    """Bailey and Lopez de Prado: chance the true Sharpe beats the best of N lucky trials."""
    from scipy.stats import kurtosis, norm, skew
    sr = r.mean() / r.std()
    v = np.var(np.array(trial_sharpes) / np.sqrt(252), ddof=1)
    n = len(trial_sharpes)
    best = np.sqrt(v) * ((1 - np.euler_gamma) * norm.ppf(1 - 1 / n)
                         + np.euler_gamma * norm.ppf(1 - 1 / (n * np.e)))
    den = np.sqrt(1 - skew(r) * sr + (kurtosis(r, fisher=False) - 1) / 4 * sr**2)
    return float(norm.cdf((sr - best) * np.sqrt(len(r) - 1) / den))


def trade_stats(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"trades": 0}
    w, l = t.net[t.net > 0], t.net[t.net <= 0]
    return {"trades": len(t), "win_rate": len(w) / len(t), "avg_net_bp": t.net.mean() * 1e4,
            "avg_gross_bp": t.gross.mean() * 1e4, "avg_win_bp": w.mean() * 1e4,
            "avg_loss_bp": l.mean() * 1e4, "profit_factor": w.sum() / -l.sum()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--holdout", action="store_true")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    syms = sorted(f.stem[:-3] for f in a.data.glob("*_1m.parquet"))
    panels = {s: load(a.data, s) for s in syms}
    first = max(panels[s].dates[14] for s in CORE)
    dev = (first, SPLIT)
    last = min(panels[s].dates[-1] for s in CORE)
    out = {"coverage": {s: [str(p.dates[0].date()), str(p.dates[-1].date()), len(p.dates)]
                        for s, p in panels.items()}}

    base = {(s, n): run(panels[s], n) for s in panels for n in NAMES}
    port = {n: combine([base[s, n].daily for s in CORE]) for n in NAMES}
    out["dev"] = {n: {**stats(cut(port[n], *dev)),
                      "gross_sharpe": stats(cut(combine([base[s, n].gross for s in CORE]), *dev))["sharpe"],
                      } for n in NAMES}
    out["dev_by_symbol"] = {f"{s}/{n}": {**stats(cut(r.daily, *dev)), **trade_stats(
        r.trades[r.trades.date <= SPLIT])} for (s, n), r in base.items()
        if len(cut(r.daily, *dev)) > 60}
    pick = max(NAMES, key=lambda n: out["dev"][n]["sharpe"])
    out["pick"] = pick

    if a.holdout:
        ho, full = ("2023-01-01", last), (first, last)
        out["holdout"] = {n: stats(cut(port[n], *ho)) for n in NAMES}
        out["holdout_by_symbol"] = {f"{s}/{n}": {**stats(cut(r.daily, *ho)), **trade_stats(
            r.trades[r.trades.date > SPLIT])} for (s, n), r in base.items()
            if len(cut(r.daily, *ho)) > 60}
        out["yearly"] = {n: {int(y): stats(g) for y, g in port[n].groupby(port[n].index.year)}
                         for n in NAMES}
        x = port[pick]
        res = [base[s, pick] for s in CORE]
        out["costs"] = {}
        for m in (0, 1, 2, 4):
            c = combine([run(panels[s], pick, m).daily for s in CORE])
            out["costs"][m] = {"dev": stats(cut(c, *dev)), "holdout": stats(cut(c, *ho))}
        out["random"] = {"dev": random_direction(res, *dev), "holdout": random_direction(res, *ho)}
        out["bootstrap"] = {"holdout": bootstrap(cut(x, *ho)), "full": bootstrap(cut(x, *full))}
        out["deflated_sharpe_full"] = deflated_sharpe(
            cut(x, *full), [stats(cut(port[n], *full))["sharpe"] for n in NAMES])
        daily = pd.DataFrame(port)
        for cap in (2.0, 4.0):
            sized = combine([base[s, pick].daily * vol_target_size(panels[s], cap=cap) for s in CORE])
            out[f"sized_{cap:g}x"] = {"dev": stats(cut(sized, *dev)), "holdout": stats(cut(sized, *ho))}
            daily[f"{pick}_sized_{cap:g}x"] = sized
        hold = combine([pd.Series(p.close[:, -1] / p.prev_close - 1, p.dates)
                        for p in (panels[s] for s in CORE)])
        daily["buy_hold"] = hold
        out["buy_hold"] = {"dev": stats(cut(hold, *dev)), "holdout": stats(cut(hold, *ho))}
        out["corr_buy_hold"] = float(cut(x, *full).corr(hold))
        # The noise paper came out in May 2024 and a later revision runs to Dec 2024.
        out["unseen"] = {start: {n: stats(cut(port[n], start, last)) for n in NAMES}
                         for start in ("2024-05-01", "2025-01-01")}
        out["unseen_bootstrap"] = {start: bootstrap(cut(x, start, last))
                                   for start in ("2024-05-01", "2025-01-01")}
        if pick in GRIDS:
            late = lambda q: np.column_stack([np.zeros(len(q)), q[:, :-1]])
            loose = {s: load(a.data, s, 180) for s in CORE}
            variants = {
                "filled one minute later": [run_positions(
                    panels[s], late(GRIDS[pick](panels[s]))).daily for s in CORE],
                "keep days with up to 180 missing minutes": [run(loose[s], pick).daily for s in CORE],
                "long only": [run_positions(panels[s], np.maximum(
                    GRIDS[pick](panels[s]), 0)).daily for s in CORE],
                "short only": [run_positions(panels[s], np.minimum(
                    GRIDS[pick](panels[s]), 0)).daily for s in CORE]}
            out["variants"] = {k: {w: stats(cut(combine(v), *d)) for w, d in
                                   (("dev", dev), ("holdout", ho))} for k, v in variants.items()}
        if pick == "noise":
            out["sensitivity"] = {
                f"lookback={lb},width={w}": {k: stats(cut(c, *v))["sharpe"]
                                             for k, v in (("dev", dev), ("holdout", ho))}
                for lb in (7, 14, 28, 56) for w in (0.75, 1.0, 1.25, 1.5)
                for c in [combine([run_positions(panels[s], S.noise_area(panels[s], lb, w)).daily
                                   for s in CORE])]}
            vw = combine([run_positions(panels[s], S.noise_area(
                panels[s], volume_weighted=True)).daily for s in CORE])
            out["sensitivity"]["vendor volume VWAP"] = {
                "dev": stats(cut(vw, *dev))["sharpe"], "holdout": stats(cut(vw, *ho))["sharpe"]}
        cut(daily, *full).to_csv(a.out / "daily_returns.csv", float_format="%.8f")
        pd.concat([base[s, pick].trades.assign(symbol=s) for s in CORE]).to_csv(
            a.out / f"trades_{pick}.csv", index=False, float_format="%.8f")
    f = a.out / ("results_holdout.json" if a.holdout else "results_dev.json")
    f.write_text(json.dumps(out, indent=1, default=float))
    print(json.dumps(out, indent=1, default=float))


if __name__ == "__main__":
    main()
