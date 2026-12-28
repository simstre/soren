# Opening range breakout on the day's most active stocks: rules fixed before any data

Written before any price data for this study was fetched. Changes after the
first run are listed at the bottom.

## Rule (Zarattini, Barbon, Aziz 2024, 5-minute version, no tuning)
Each day, among US-listed common stocks and ADRs:
1. Keep stocks with an open above $5, a 14-day average volume of at least
   1,000,000 shares and a 14-day ATR above $0.50. All three use only earlier
   days, except the open. Stocks with a split in the window are skipped.
2. Relative volume = volume in 9:30 to 9:35 divided by the average of the same
   five minutes over the previous 14 days. Keep those at 1.0 or more whose
   first five minutes did not close where they opened, and take the top 20.
3. If the first five minutes closed up, place a buy stop at their high. If
   down, a sell stop at their low. Orders work from 9:35.
4. Protective stop at 10% of the 14-day ATR from the entry price. Otherwise
   exit at the 16:00 close.
5. Size each trade to lose 1% of equity at the stop, capped at 20% of equity
   per position (4x leverage across 20 positions).

## Execution and costs
A stop order fills at the worse of its price and the minute's open. Base case:
$0.0035 a share commission plus $0.01 a share slippage on every fill. If the
entry minute also touches the protective stop, the trade is counted as stopped
(the order within a minute is unknown). Also reported: the paper's own
assumptions (commission only, same-minute stops ignored), and $0.02 slippage.

## Split
Development: 2016 to 2023, the paper's own sample. It only shows whether the
paper's result reproduces and survives costs here. Holdout: 2024-01-01 onward,
which the paper never saw. It is computed once, after the development run has
been checked, and the code does not load it before then.

## Pass mark, on the holdout at base costs
1. Net Sharpe at least 1.0.
2. Still profitable at $0.02 slippage.
3. Block-bootstrap chance of no profit below 5%.
If development fails to make money at base costs, the holdout is still run
once and reported, and the strategy is recorded as failed.

## Known limits
Minute bars cannot show the real fill of a stop order in a fast market, short
borrow fees and availability are ignored, and the data vendor's symbol history
for delisted stocks is checked but not guaranteed complete.

## Changes after the first run
None.
