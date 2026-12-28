import numpy as np
import pandas as pd

from research.intraday.discover import TIMES, features, net_t, rule_pnl, signals, targets
from research.intraday.engine import BARS, build_panel
from tests.test_research.test_intraday import make_bars


def panel_and_spread(bars):
    p = build_panel("SPY", bars)
    rng = np.random.default_rng(5)
    return p, 0.6 + rng.random((len(p.dates), BARS))


def test_features_use_only_bars_before_the_decision():
    bars = make_bars(days=30, sd=8e-4)
    day, j = 25, 6
    cut = day * BARS + TIMES[j]
    changed = bars.copy()
    changed.iloc[cut:, :4] *= 1.05
    changed.iloc[cut:, 4] *= 3
    (p, sp), (q, _) = panel_and_spread(bars), panel_and_spread(changed)
    sp2 = sp.copy()
    sp2[day, TIMES[j]:] *= 9
    sp2[day + 1:] *= 9
    a, b = features(p, sp), features(q, sp2)
    for name in a:
        np.testing.assert_allclose(a[name][:day], b[name][:day], err_msg=name)
        np.testing.assert_allclose(a[name][day, :j + 1], b[name][day, :j + 1], err_msg=name)
    assert any(not np.allclose(a[n][day, j + 1:], b[n][day, j + 1:], equal_nan=True) for n in a)


def test_targets_start_at_the_entry_open():
    p, _ = panel_and_spread(make_bars(days=20))
    y, cost = targets(p)
    np.testing.assert_allclose(y[0][:, 1], p.open[:, 60] / p.open[:, 30] - 1)
    np.testing.assert_allclose(y[0][:, -1], p.close[:, -1] / p.open[:, 360] - 1)
    np.testing.assert_allclose(y[1][:, 0], p.close[:, -1] / p.open[:, 5] - 1)
    assert cost.shape == (20, len(TIMES)) and (cost > 0).all()


def test_rule_pnl_matches_a_hand_calculation():
    rng = np.random.default_rng(0)
    S = rng.integers(-1, 2, (3, 6, len(TIMES), 2)).astype(np.int8)
    Y, C = rng.normal(0, 1e-3, (2, 6, len(TIMES), 2)), np.full((6, len(TIMES), 2), 1e-4)
    G, K = rule_pnl(S, Y, C)
    T = len(TIMES)
    np.testing.assert_allclose(G[1 * T + 4], (S[1, :, 4] * Y[0][:, 4]).mean(-1), rtol=1e-5)
    np.testing.assert_allclose(G[3 * T + 2 * T + 7], (S[2, :, 7] * Y[1][:, 7]).mean(-1), rtol=1e-5)
    np.testing.assert_allclose(G[6 * T + 2], (S[2] * Y[0]).mean((1, 2)), rtol=1e-5)
    np.testing.assert_allclose(K[4], np.abs(S[0, :, 4]).mean(-1) * 1e-4, rtol=1e-5)


def test_planted_pattern_is_found_and_noise_is_not():
    rng = np.random.default_rng(1)
    D, T = 500, len(TIMES)
    F = {n: rng.normal(size=(D, T, 2)) for n in
         ["gap", "move_30m", "vol_regime", "vol_today", "tick_volume", "spread"]}
    Y = rng.normal(0, 1e-3, (2, D, T, 2))
    Y[0] += 4e-4 * np.sign(F["move_30m"]) * (np.abs(F["move_30m"]) > 0.84)
    dates = pd.bdate_range("2018-01-01", periods=D)
    names, S = signals(F, dates, np.ones(D, bool))
    G, K = rule_pnl(S, Y, np.full((D, T, 2), 1e-5))
    t, side = net_t(G, K)
    pooled = len(names) * T * 2 + names.index("move_30m")
    assert t.argmax() == pooled and side[pooled] > 0 and t[pooled] > 8
    from research.intraday.discover import labels
    other = np.array(["move_30m" not in x for x in labels(names)])
    assert t[other].max() < 4


def test_earlier_days_do_not_change_when_later_data_is_loaded(tmp_path):
    from research.intraday.discover import load, signals
    rng = np.random.default_rng(2)
    for i, s in enumerate(["SPY", "QQQ", "IWM"]):
        b = make_bars(days=120, seed=i, sd=(4 + 3 * i) * 1e-4)
        b["spread_bp"] = 0.5 + rng.random(len(b))
        b.to_parquet(tmp_path / f"{s}_1m.parquet")
    end = pd.Timestamp("2021-04-30")
    d1, _, F1, Y1, C1 = load(tmp_path, end)
    d2, _, F2, Y2, C2 = load(tmp_path, None)
    n = len(d1)
    assert 60 < n < len(d2) and (d1 == d2[:n]).all()
    for name in F1:
        np.testing.assert_allclose(F1[name], F2[name][:n], err_msg=name)
    np.testing.assert_allclose(Y1, Y2[:, :n])
    fit1, fit2 = np.arange(n) < 60, np.arange(len(d2)) < 60
    np.testing.assert_array_equal(signals(F1, d1, fit1)[1], signals(F2, d2, fit2)[1][:, :n])
