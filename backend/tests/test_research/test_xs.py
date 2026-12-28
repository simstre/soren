import numpy as np
import pandas as pd
import pytest

from research.intraday import xs
from research.intraday.discover import labels, net_t

T = len(xs.TIMES5)


def day_bars(days=40, seed=0, sd=2e-3):
    rng = np.random.default_rng(seed)
    c = 50 * np.exp(np.cumsum(rng.normal(0, sd, (days, xs.B)), 1) + rng.normal(0, 0.01, (days, 1)).cumsum(0))
    o = np.column_stack([c[:, 0] * (1 + rng.normal(0, sd, days)), c[:, :-1]])
    v = rng.integers(1000, 9000, (days, xs.B)).astype(float)
    return {"seen": np.ones((days, xs.B), bool), "open_next": o.copy(), "open": o, "close": c, "high": np.maximum(o, c) * 1.0005, "low": np.minimum(o, c) * 0.9995,
            "volume": v, "trade_count": np.ceil(v / rng.integers(50, 200, (days, xs.B))), "vwap": (o + c) / 2}


def daily_of(b):
    return b["open"][:, 0], b["close"][:, -1], b["close"][:, -1] * b["volume"].sum(1)


def measures(open_, close, dollars):
    m = xs.daily_measures(*(pd.DataFrame({"X": v}) for v in (open_, close, dollars)))
    return {k: v["X"].to_numpy() for k, v in m.items()}


def test_features_use_only_bars_before_the_decision():
    a = day_bars(days=60)
    day, j = 50, 5
    b = {k: v.copy() for k, v in a.items()}
    for k in xs.FIELDS + ["open_next"]:
        b[k][day, xs.TIMES5[j]:] *= 1.3
        b[k][day + 1:] *= 1.3
    b["seen"][day, xs.TIMES5[j] + 1:] = False
    fa, _ = xs.stock_features(a, measures(*daily_of(a)))
    da = daily_of(b)
    op = da[0].copy(); op[day] = a["open"][day, 0]
    fb, _ = xs.stock_features(b, measures(op, da[1], da[2]))
    assert all(np.isfinite(v[day, :j + 1]).all() for v in fa.values())
    for name in fa:
        np.testing.assert_allclose(fa[name][:day], fb[name][:day], err_msg=name)
        np.testing.assert_allclose(fa[name][day, :j + 1], fb[name][day, :j + 1], err_msg=name)


def test_targets():
    b = day_bars(days=20)
    _, y = xs.stock_features(b, measures(*daily_of(b)))
    np.testing.assert_allclose(y[0][:, 1], b["open"][:, 12] / b["open"][:, 6] - 1)
    np.testing.assert_allclose(y[0][:, -1], b["close"][:, -1] / b["open"][:, 72] - 1)
    np.testing.assert_allclose(y[1][:, 0], b["close"][:, -1] / b["open"][:, 1] - 1)
    np.testing.assert_allclose(y[2][:, 1], b["open"][:, 13] / b["open"][:, 7] - 1)
    np.testing.assert_allclose(y[3][:, -1], b["close"][:, -1] / b["open"][:, 73] - 1)


def raw_of(b):
    return {k: b[k].copy() for k in xs.FIELDS}


def test_fill_pads_gaps_and_finds_next_real_open():
    b = day_bars(days=3)
    raw = raw_of(b)
    for k in raw:
        raw[k][0, 10:13] = np.nan
        raw[k][1, 70:] = np.nan
    f = xs.fill(raw)
    assert f["open"][0, 10] == f["close"][0, 9] == f["close"][0, 12] and f["volume"][0, 11] == 0
    assert not f["seen"][0, 10:13].any() and f["seen"][0, 13]
    assert f["open_next"][0, 10] == b["open"][0, 13] and f["open_next"][0, 9] == b["open"][0, 9]
    assert f["open_next"][1, 75] == b["close"][1, 69]


def test_halts_are_not_traded_and_do_not_reach_back():
    b = day_bars(days=40)
    raw = raw_of(b)
    for k in raw:
        raw[k][35, 30:40] = np.nan                  # halted 12:00 to 12:50
    for k in ("open", "high", "low", "close", "vwap"):
        raw[k][35, 40:] *= 1.10                     # reopens 10% higher
    halted = xs.fill(raw)
    d = measures(*daily_of(b))
    f0, y0 = xs.stock_features(b, d)
    f1, y1 = xs.stock_features(halted, d)
    j = list(xs.TIMES5)
    for name in f0:                                 # decisions before the halt are untouched
        np.testing.assert_allclose(f0[name][35, :j.index(30)], f1[name][35, :j.index(30)], err_msg=name)
    assert np.isfinite(f1["gap"][35, :j.index(30)]).all()
    for t in (30, 36):                              # no real bar at the entry: no trade
        assert np.isnan(f1["gap"][35, j.index(t)]) and np.isnan(y1[:, 35, j.index(t)]).all()
    held = j.index(24)                              # entered 11:30, exit due 12:00 falls in the halt
    assert y1[0, 35, held] == pytest.approx(halted["open"][35, 40] / b["open"][35, 24] - 1)
    assert np.isfinite(f1["rel_volume"][36:]).all() # the gap does not blank later days


def test_cuts_match_numpy():
    rng = np.random.default_rng(0)
    x = rng.normal(size=(6, 3, 50))
    x[rng.random(x.shape) < 0.3] = np.nan
    x[0, 0] = np.nan
    got = xs.cuts(x, [0.1, 1 / 3, 0.9])
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        want = np.nanquantile(x, [0.1, 1 / 3, 0.9], axis=-1, keepdims=True)
    for g, w in zip(got, want):
        np.testing.assert_allclose(g, w)


def test_decile_pnl_by_hand():
    x = np.arange(40, dtype=float)[None, None, :]
    y = np.zeros((1, 1, 1, 40))
    y[..., 36:] = 0.02
    y[..., :4] = -0.01
    y[..., 4] = 0.5                                # just outside the short tenth
    g, ok = xs.decile_pnl(x, y)
    assert ok.all() and g[0, 0, 0] == pytest.approx((0.02 + 0.01) / 2)
    x[..., 15:] = np.nan
    assert not xs.decile_pnl(x, y)[1].any()


def synthetic(D=250, S=80, seed=3):
    rng = np.random.default_rng(seed)
    names = ["gap", "move_since_open", "move_30m", "vol_today", "rel_volume", "vol_level", "gap_size"]
    F = {n: rng.normal(size=(D, T, S)).astype(np.float32) for n in names}
    F["vol_today"] = np.exp(F["vol_today"])
    Y = rng.normal(0, 3e-3, (4, D, T, S))
    return F, Y, np.ones((D, S), bool)


def test_planted_pattern_is_found_and_noise_is_not():
    F, Y, member = synthetic()
    Y[[0, 2]] -= 9e-4 * F["move_30m"]              # reversal over the next 30 minutes
    names, G, K, G_late = xs.all_pnl(F, Y, member, np.ones(len(member), bool))
    t, side = net_t(G, K)
    lab = labels(names)
    pooled = len(names) * T * 2 + names.index("move_30m")
    assert t.argmax() == pooled and side[pooled] < 0 and t[pooled] > 10
    assert t[np.array(["move_30m" not in x for x in lab])].max() < 4.2
    assert net_t(G_late, K)[0][pooled] > 10
    assert np.percentile(xs.luck(G, K, n=50), 95) < 5


def test_members_only_and_cost_when_active():
    F, Y, member = synthetic(D=60)
    member[:, 40:] = False
    Y[:, :, :, 40:] = 9.0                           # would dominate if non-members traded
    names, G, K, _ = xs.all_pnl(F, Y, member, np.ones(60, bool))
    assert np.abs(G).max() < 0.05
    i = names.index("gap") * T
    assert K[i].max() == pytest.approx(xs.COST)


def test_load_cuts_the_future_and_matches_longer_load(tmp_path):
    rng = np.random.default_rng(4)
    dates = pd.bdate_range("2022-09-01", periods=110)
    syms = [f"S{i:02d}" for i in range(35)]
    bars, daily = [], []
    for i, s in enumerate(syms):
        b = day_bars(days=len(dates), seed=i)
        ts = (dates.values[:, None] + (570 + 5 * np.arange(xs.B)).astype("timedelta64[m]")[None]).ravel()
        df = pd.DataFrame({k: v.ravel() for k, v in b.items()})
        df.insert(0, "ts", pd.DatetimeIndex(ts).tz_localize("America/New_York"))
        df.insert(0, "symbol", s)
        bars.append(df.sample(frac=0.995, random_state=i))
        o, c, dv = daily_of(b)
        daily.append(pd.DataFrame({"symbol": s, "date": dates, "open": o, "close": c, "dollar_volume": dv}))
    (tmp_path / "bars5").mkdir()
    allb = pd.concat(bars)
    half_day = dates[40]
    allb = allb[~((allb.ts.dt.tz_localize(None).dt.normalize() == half_day) & (allb.ts.dt.hour >= 13))]
    for y, g in allb.groupby(allb.ts.dt.year):
        g.to_parquet(tmp_path / "bars5" / f"{y}.parquet")
    pd.concat(daily).to_parquet(tmp_path / "daily.parquet")
    months = pd.period_range("2022-09", "2023-02", freq="M").to_timestamp()
    pd.DataFrame([(m, s) for k, m in enumerate(months) for s in syms[k % 2:]],
                 columns=["month", "symbol"]).to_parquet(tmp_path / "universe.parquet")
    end = pd.Timestamp("2022-12-31")
    d1, s1, F1, Y1, m1 = xs.load(tmp_path, tmp_path / "cache", end)
    d2, s2, F2, Y2, m2 = xs.load(tmp_path, tmp_path / "cache", None)
    n = len(d1)
    assert d1[-1] <= end and len(d2) == 109 and n < 109 and list(s1) == syms
    assert half_day not in d2
    assert m1[0, 0] and m1[0, 1] and not m1[-1, 0] and m1[-1, 1]
    for name in F1:
        np.testing.assert_allclose(F1[name], F2[name][:n], err_msg=name)
    np.testing.assert_allclose(Y1, Y2[:, :n])
    assert np.isfinite(F1["rel_volume"][30:]).mean() > 0.97
    fit = np.arange(n) < 50
    a = xs.all_pnl(F1, Y1, m1, fit)
    b = xs.all_pnl(F2, Y2, m2, np.arange(109) < 50)
    np.testing.assert_allclose(a[1], b[1][:, :n], atol=1e-7)


def test_gap_after_an_early_close_uses_that_day's_close():
    close = pd.DataFrame({"X": np.r_[np.full(20, 100.0) * (1 + 0.01 * (-1) ** np.arange(20)), 105.0, 105.0]})
    open_ = close.shift(1).fillna(100.0)
    m = xs.daily_measures(open_, close, close * 1e6)
    assert m["gap"]["X"].iloc[21] == 0              # day 20 (an early close) ended at 105
    kept = m["gap"].drop(index=20)                  # dropping it afterwards leaves the gap alone
    assert kept["X"].iloc[-1] == 0
