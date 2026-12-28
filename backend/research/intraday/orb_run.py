"""Run the pre-registered opening range breakout study.

    python -m research.intraday.orb_run --data DIR --out DIR             # 2016 to 2023
    python -m research.intraday.orb_run --data DIR --out DIR --holdout   # opens 2024 on

DIR holds daily.parquet, or5.parquet and minutes/*.parquet (see orb.py).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from .engine import stats
from .orb import daily_returns, eligible, pick, simulate
from .run import bootstrap

SPLIT = pd.Timestamp("2023-12-31")
CASES = {"base": dict(slippage=0.01), "slippage $0.02": dict(slippage=0.02),
         "no slippage": dict(slippage=0.0),
         "paper's assumptions": dict(slippage=0.0, same_minute_stop=False)}


def report(trades: pd.DataFrame, dates) -> dict:
    r = daily_returns(trades, dates)
    return {**stats(r), "trades": len(trades), "win_rate": float((trades.ret > 0).mean()),
            "stopped": float((trades.why == "stop").mean()),
            "avg_gross_r": float(trades.gross_r.mean()),
            "avg_weight": float(trades.weight.mean()),
            "trades_per_day": len(trades) / max(len(dates), 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--holdout", action="store_true")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)

    def load(name):
        df = pd.read_parquet(a.data / name)
        df["date"] = pd.to_datetime(df["date"])
        return df if a.holdout else df[df.date <= SPLIT]

    daily, or5, minutes = load("daily.parquet"), load("or5.parquet"), load("minutes")
    picks = pick(or5, eligible(daily))
    dates = sorted(or5.date.unique())[15:]
    picks = picks[picks.date >= dates[0]]
    have = minutes[["symbol", "date"]].drop_duplicates().assign(have=True)
    cover = picks.merge(have, how="left", on=["symbol", "date"]).have.notna()
    out = {"days": len(dates), "picks": len(picks), "picks_with_minutes": float(cover.mean()),
           "symbols_picked": int(picks.symbol.nunique())}
    periods = {"dev": (dates[0], SPLIT)}
    if a.holdout:
        periods["holdout"] = (SPLIT + pd.Timedelta(days=1), dates[-1])
    for case, kw in CASES.items():
        t = simulate(picks, minutes, **kw)
        for name, (lo, hi) in periods.items():
            d = [x for x in dates if lo <= x <= hi]
            tt = t[(t.date >= lo) & (t.date <= hi)]
            out[f"{name} / {case}"] = report(tt, d)
            if case == "base":
                r = daily_returns(tt, d)
                out[f"{name} yearly"] = {int(y): stats(g) for y, g in r.groupby(r.index.year)}
                out[f"{name} bootstrap"] = bootstrap(r)
                out[f"{name} long only"] = stats(daily_returns(tt[tt.side > 0], d))
                out[f"{name} short only"] = stats(daily_returns(tt[tt.side < 0], d))
                out[f"{name} best 10 days share"] = float(r.nlargest(10).sum() / r.sum())
                r.to_csv(a.out / f"orb_daily_{name}.csv", float_format="%.8f")
                tt.to_csv(a.out / f"orb_trades_{name}.csv", index=False, float_format="%.6f")
    f = a.out / ("orb_holdout.json" if a.holdout else "orb_dev.json")
    f.write_text(json.dumps(out, indent=1, default=float))
    print(json.dumps(out, indent=1, default=float))


if __name__ == "__main__":
    main()
