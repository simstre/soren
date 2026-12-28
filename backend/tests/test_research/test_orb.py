import numpy as np
import pandas as pd
import pytest

from research.intraday.orb import eligible, pick, simulate

D = pd.Timestamp("2024-03-01")


def daily_frame(days=42, seed=1):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2022-01-03", periods=days)
    rows = []
    for sym, px, vol in (("BIG", 50.0, 3e6), ("THIN", 50.0, 2e5), ("PENNY", 3.0, 5e6)):
        c = px * np.exp(np.cumsum(rng.normal(0, 0.02, days)))
        for d, x in zip(dates, c):
            rows.append((sym, d, x, x * 1.03, x * 0.97, x, vol, 1.0))
    return pd.DataFrame(rows, columns=["symbol", "date", "open", "high", "low", "close",
                                       "volume", "split_factor"])


def test_filters_and_no_lookahead():
    d = daily_frame()
    e = eligible(d)
    assert set(e.symbol) == {"BIG"} and len(e) == 42 - 15
    later = d.copy()
    cut = d.date.sort_values().unique()[30]
    later.loc[later.date > cut, ["high", "low", "close", "volume"]] *= 3
    a, b = e[e.date <= cut], eligible(later)
    pd.testing.assert_frame_equal(a.reset_index(drop=True),
                                  b[b.date <= cut].reset_index(drop=True))


def test_split_window_is_skipped():
    d = daily_frame()
    day = d.date.unique()[25]
    d.loc[(d.symbol == "BIG") & (d.date < day), "split_factor"] = 0.5
    e = eligible(d)
    assert day not in set(e.date) and d.date.unique()[24] in set(e.date)
    assert d.date.unique()[39] not in set(e.date) and d.date.unique()[40] in set(e.date)


def test_pick_ranks_by_relative_volume_using_past_days_only():
    dates = pd.bdate_range("2022-01-03", periods=16)
    rows = []
    for sym, last in (("A", 300.0), ("B", 500.0), ("C", 90.0), ("FLAT", 900.0)):
        for d in dates:
            v = last if d == dates[-1] else 100.0
            c = 10.0 if sym == "FLAT" else 10.5
            rows.append((sym, d, 10.0, 10.6, 9.9, c, v))
    or5 = pd.DataFrame(rows, columns=["symbol", "date", "open", "high", "low", "close", "volume"])
    elig = or5[["symbol", "date"]].assign(atr=1.0)
    p = pick(or5, elig, top=1)
    last = p[p.date == dates[-1]].iloc[0]
    assert (last.symbol, last.rel_vol, last.side, last.trigger) == ("B", 5.0, 1, 10.6)
    assert set(pick(or5, elig, top=5).query("date == @dates[-1]").symbol) == {"A", "B"}


def bars(path):
    return pd.DataFrame([("X", D, 5 + i, *b) for i, b in enumerate(path)],
                        columns=["symbol", "date", "minute", "open", "high", "low", "close"])


def one(side=1, trigger=100.0, atr=2.0):
    return pd.DataFrame([("X", D, side, trigger, atr, 3.0, 1.0)],
                        columns=["symbol", "date", "side", "trigger", "atr", "rel_vol", "rank"])


FREE = dict(slippage=0, commission=0)


def test_long_held_to_close_sized_by_cap():
    m = bars([(99.5, 99.9, 99.4, 99.8), (99.8, 100.3, 99.9, 100.2), (100.2, 101, 100.1, 101)])
    t = simulate(one(), m, **FREE).iloc[0]
    assert (t.entry, t.exit, t.why) == (100.0, 101.0, "close")
    assert t.ret == pytest.approx(0.20 / 100 * 1.0)
    assert t.gross_r == pytest.approx(5.0)


def test_stop_and_costs():
    m = bars([(99.8, 100.3, 99.9, 100.2), (100.2, 100.2, 99.7, 99.75), (99.7, 102, 99.7, 102)])
    t = simulate(one(), m, **FREE).iloc[0]
    assert (t.exit, t.why) == (pytest.approx(99.8), "stop")
    assert t.ret == pytest.approx(-0.2 * 0.002)
    c = simulate(one(), m, slippage=0.01, commission=0.0035).iloc[0]
    assert c.ret == pytest.approx(0.002 * (-0.2 - 0.027))


def test_gaps_fill_at_the_open():
    m = bars([(100.5, 100.6, 100.45, 100.5), (100.0, 100.1, 99.9, 100.0)])
    t = simulate(one(), m, **FREE).iloc[0]
    assert (t.entry, t.exit) == (100.5, 100.0)


def test_same_minute_stop_is_the_conservative_case():
    m = bars([(99.9, 100.3, 99.7, 100.2), (100.2, 101, 100.1, 101)])
    assert simulate(one(), m, **FREE).iloc[0].why == "stop"
    assert simulate(one(), m, same_minute_stop=False, **FREE).iloc[0].exit == 101


def test_short_mirrors_long_and_risk_sizing_applies_to_wide_stops():
    m = bars([(100.2, 100.3, 99.9, 100.0), (100.0, 100.1, 99.0, 99.0)])
    t = simulate(one(side=-1, trigger=100.0, atr=60.0), m, **FREE).iloc[0]
    assert (t.entry, t.exit) == (100.0, 99.0)
    assert t.ret == pytest.approx(0.01 / 6.0 * 1.0)
    assert simulate(one(trigger=105.0), m, **FREE).empty
