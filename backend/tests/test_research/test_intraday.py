import numpy as np
import pandas as pd
import pytest

from research.intraday import strategies as S
from research.intraday.engine import BARS, build_panel, cost_rate, run_positions
from research.intraday.run import run_orb


def make_bars(days=40, seed=0, sd=4e-4):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2021-01-04", periods=days)
    idx = pd.DatetimeIndex([d + pd.Timedelta(minutes=570 + m) for d in dates for m in range(BARS)])
    close = 400 * np.exp(np.cumsum(rng.normal(0, sd, len(idx))))
    open_ = np.r_[400, close[:-1]]
    wig = np.abs(rng.normal(0, sd / 2, (2, len(idx))))
    return pd.DataFrame({"open": open_, "close": close,
                         "high": np.maximum(open_, close) * (1 + wig[0]),
                         "low": np.minimum(open_, close) * (1 - wig[1]),
                         "volume": rng.integers(100, 5000, len(idx))},
                        index=idx.tz_localize("America/New_York"))


def test_always_long_equals_open_to_close_less_two_costs():
    p = build_panel("SPY", make_bars())
    r = run_positions(p, np.ones_like(p.close))
    o, c = p.open[:, 0], p.close[:, -1]
    want = c / o - 1 - cost_rate(o) - c / o * cost_rate(c)
    np.testing.assert_allclose(r.daily, want, atol=1e-12)
    np.testing.assert_allclose(r.trades.net, want, atol=1e-12)


@pytest.mark.parametrize("fn", [S.noise_area, S.last_half_hour, S.vwap_revert])
def test_positions_ignore_the_future(fn):
    bars = make_bars(sd=8e-4)
    cut = 25 * BARS + 200
    changed = bars.copy()
    changed.iloc[cut:, :4] *= 1.07
    a, b = fn(build_panel("SPY", bars)).ravel(), fn(build_panel("SPY", changed)).ravel()
    assert np.abs(a).sum() > 0
    np.testing.assert_array_equal(a[:cut + 1], b[:cut + 1])


def test_trade_log_sums_to_daily_returns():
    p = build_panel("SPY", make_bars(sd=8e-4))
    r = run_positions(p, S.noise_area(p))
    by_day = r.trades.groupby("date").net.sum().reindex(p.dates).fillna(0)
    np.testing.assert_allclose(by_day, r.daily, atol=1e-12)


def test_orb_stop_fills_at_stop_and_gap_fills_at_open():
    bars = make_bars(days=16)
    day = slice(0, BARS)
    flat = np.full(BARS, 100.0)
    o, h, l, c = flat.copy(), flat.copy(), flat.copy(), flat.copy()
    c[4], h[4] = 101, 101
    l[0] = 99
    o[5:], h[5:], l[5:], c[5:] = 101, 101, 101, 101
    l[50] = 98.5
    for k, v in zip(("open", "high", "low", "close"), (o, h, l, c)):
        bars.iloc[day, bars.columns.get_loc(k)] = v
    t = S.orb5_trades(build_panel("SPY", bars)).iloc[0]
    assert (t.side, t.exit, t.exit_px) == (1, 50, 99)
    bars.iloc[50, bars.columns.get_loc("open")] = 98.7
    assert S.orb5_trades(build_panel("SPY", bars)).iloc[0].exit_px == 98.7


def test_short_days_are_skipped_but_set_previous_close():
    bars = make_bars(days=20)
    half = bars.drop(bars.index[5 * BARS + 210:6 * BARS])
    p = build_panel("SPY", half)
    assert len(p.dates) == 19
    assert p.prev_close[5] == bars.close.iloc[5 * BARS + 209]


def test_no_edge_on_random_walk():
    p = build_panel("SPY", make_bars(days=600, seed=3))
    for r in (run_positions(p, S.noise_area(p)), run_positions(p, S.last_half_hour(p)), run_orb(p)):
        t = r.gross.mean() / r.gross.std() * np.sqrt(len(r.gross))
        assert abs(t) < 3
        assert r.daily.sum() < r.gross.sum()


def test_prep_drops_padding_and_undoes_splits():
    from research.intraday.prep import back_adjust, mid_bars
    b = make_bars(days=4)
    q = pd.DataFrame({f"{s}_{c}": b[c] + (d if c != "volume" else 0)
                      for s, d in (("bid", -0.01), ("ask", 0.01)) for c in b})
    q.iloc[7, q.columns.get_loc("bid_volume")] = 0
    m = mid_bars(q)
    assert len(m) == len(b) - 1
    np.testing.assert_allclose(m.close.iloc[-1], b.close.iloc[-1])
    day3 = pd.Timestamp("2021-01-06")
    raw = m.copy()
    raw.loc[raw.index.tz_localize(None) < day3, ["open", "high", "low", "close"]] *= 4
    fixed = back_adjust(raw, pd.Series({day3: 4.0}))
    np.testing.assert_allclose(fixed.close, m.close)
