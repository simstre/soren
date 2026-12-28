# Intraday strategy test: rules fixed before any data was seen

Written before any price data for this study was available. Changes after the
first run are listed at the bottom, never silently edited in.

## What went wrong before
Earlier results in this repo charged no spread, commission or slippage, filled
at the signal bar's own close, covered 29 to 69 days, and picked tickers and
parameters on the same days that were then reported.

## Candidates (published parameters, no tuning)
| ID | Rule | Source |
|---|---|---|
| noise | Every 30 min from 10:00: long above, short below a band around the open whose width is the 14-day mean move for that time of day, adjusted for the gap. Exit when price crosses back over max(band, VWAP) for longs, min(band, VWAP) for shorts, checked every 30 min. | Zarattini, Aziz, Barbon 2024 |
| last30 | At 15:30 take the sign of the return since yesterday's close, hold to 16:00. | Gao et al. 2018; Baltussen et al. 2021 |
| orb5 | Trade in the direction of the first 5-min candle from 9:35, stop at its far side, target 10R or the close. | Zarattini, Aziz 2023 |
| vwap_revert | The repo's current strategy with its own default parameters, forced flat by the close. | this repo |

All positions are flat by 16:00. Early-close days are skipped.

## Execution
Signals use completed bars only and fill at the next minute's open. Cost per
side is the larger of $0.01 a share and 0.5 bp for ETFs, and 2 bp for single
stocks. Stress runs use 2x and 4x that.

## Split
Development: start of data to 2022-12-31. Holdout: 2023-01-01 onward, opened
once, after the candidate is chosen. Universe: SPY and QQQ, equal weight.
IWM, DIA and single stocks are robustness checks only.

## Choice and pass mark
Choose the candidate with the highest net development Sharpe at 1x size.
It passes only if, on the holdout:
1. net Sharpe is at least 0.7,
2. it still makes money at 2x costs,
3. it beats 95% of runs that keep its trade times and sizes but randomise direction.
A block-bootstrap 90% interval and the deflated Sharpe are reported either way.
If it fails, the finding is that it failed.

## Data notes added before the first run
Quotes are Dukascopy 1-minute bid and ask bars from 2017-02. Its volume is not
market volume, so "VWAP" in the noise rule is an equal-weighted session average
price, with the vendor-volume version reported as a sensitivity check.
vwap_revert still needs volume and uses the vendor's, so its result here is
indicative. Minutes without quotes are dropped, and days missing more than 20
minutes are skipped.

## Changes after the first run
- After the development run, before the holdout was opened: added reports (no
  rule changes) for the period after the noise paper was published
  (2024-05 on, and 2025 on), later fills, looser missing-data rules, and long
  or short only. The pass mark is unchanged. The development run chose `noise`.
- The holdout is only partly unseen for `noise`: its paper's data runs into 2024.
