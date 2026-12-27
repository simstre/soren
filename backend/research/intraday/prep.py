"""Turn downloaded quote bars into the input that ``run.py`` reads.

    python -m research.intraday.prep --quotes duka_1m --yahoo yahoo --out DIR SPY QQQ

Quotes: <SYMBOL>.parquet with bid_/ask_ open, high, low, close, volume.
Yahoo: <SYMBOL>_daily.parquet, used only for dividends and splits.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd


def mid_bars(q: pd.DataFrame) -> pd.DataFrame:
    """Mid-price bars. Padded minutes (no quotes on a side) are dropped."""
    q = q[(q.bid_volume > 0) & (q.ask_volume > 0)]
    out = pd.DataFrame({c: (q[f"bid_{c}"] + q[f"ask_{c}"]) / 2
                        for c in ("open", "high", "low", "close")})
    out["volume"] = q.bid_volume + q.ask_volume
    out["spread_bp"] = (q.ask_close - q.bid_close) / out.close * 1e4
    return out.dropna()


def back_adjust(bars: pd.DataFrame, splits: pd.Series) -> pd.DataFrame:
    """Divide prices before each split by its ratio, if the quotes jump there."""
    day = pd.DatetimeIndex(bars.index.tz_localize(None).normalize())
    for date, ratio in splits.items():
        before, after = bars.close[day < date], bars.open[day >= date]
        if before.empty or after.empty:
            continue
        jump = before.iloc[-1] / after.iloc[0]
        if abs(jump / ratio - 1) < 0.25:
            bars.loc[day < date, ["open", "high", "low", "close"]] /= ratio
    return bars


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quotes", type=Path, required=True)
    ap.add_argument("--yahoo", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("symbols", nargs="+")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    for s in a.symbols:
        bars = mid_bars(pd.read_parquet(a.quotes / f"{s}.parquet"))
        daily = pd.read_parquet(a.yahoo / f"{s}_daily.parquet")
        daily.columns = [str(c).lower().replace(" ", "_") for c in daily.columns]
        daily.index = pd.DatetimeIndex(pd.to_datetime(daily.index)).tz_localize(None).normalize()
        splits = daily["stock_splits"]
        bars = back_adjust(bars, splits[splits > 0])
        bars.to_parquet(a.out / f"{s}_1m.parquet")
        div = daily["dividends"]
        div[div > 0].rename("dividend").to_csv(a.out / f"{s}_div.csv")
        jumps = bars.close.pct_change().abs()
        print(s, len(bars), bars.index[0], bars.index[-1], "dividends", int((div > 0).sum()),
              "largest 1-bar move %.3f at %s" % (jumps.max(), jumps.idxmax()))


if __name__ == "__main__":
    main()
