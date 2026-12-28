# Pattern search across liquid US stocks: procedure fixed before any data

Written before any stock data was downloaded. Same idea as the ETF search
(PREREGISTRATION_DISCOVERY.md), applied to a few hundred stocks at once, which
gives far more observations per day.

## Universe
Rebuilt on the first trading day of each month from earlier data only: the 300
US common stocks and ADRs with the highest median daily dollar volume over the
previous 60 trading days, priced at $10 or more. ETFs, funds, preferreds,
warrants and units are excluded. Stocks that were later delisted are included
where the data vendor has them, and coverage of these is reported.

## Data
5-minute bars with volume, trade count and volume-weighted price, 2016 on, and
daily bars adjusted for splits and dividends.

## What is searched
Decision times: 9:35, then every 30 minutes from 10:00 to 15:30. At each one,
rank the universe on a measure, buy the top tenth and short the bottom tenth in
equal dollar amounts, and exit 30 minutes later or at the close. The portfolio
is market neutral. Direction (with or against the measure) is whichever made
money in the search period.

18 measures, all known at the decision time: overnight gap; move since the
open, over 30 minutes and over 5 minutes; place in the day's range; distance
from the day's VWAP; today's volatility, volume, average trade size and
latest-bar volume against the stock's own 14-day norm for that time; trend
efficiency; time since the day's high and low; previous day, previous 5 days
and previous day's last 30 minutes; volatility level; dollar volume.
Each is tested on the whole universe, inside each third of three stock states
(relative volume, size of gap, volatility level), and on days in each third of
two market states (the universe's average move since the open, and its
average volatility against normal). Each at every time of day and pooled.

## Three periods
1. Search, 2016 to 2019. Rank rules by the t-statistic of daily profit after
   costs. The luck benchmark is the best rule in 500 block-bootstrap resamples
   of the days with every rule's average profit set to zero (White's reality
   check). Keep the top 20, skipping near-duplicates (correlation above 0.7).
2. Confirm, 2020 to 2022: same direction and a net t-statistic of at least 2.8.
3. Final test, 2023 onward: confirmed rules, equally weighted, run once. No
   strategy has ever been run on this period for these stocks, and the code
   cuts it off before computing anything until the final run.

Costs: 2 bp of traded value on every buy and sell, so 4 bp per round trip.
Entries use the open of the 5-minute bar that starts at the decision time.

## Pass mark on the final test
Net Sharpe at least 0.7, profitable at double costs, bootstrap chance of no
profit below 5%. Confirmed rules are also rerun with entry delayed by one bar
and reported. If nothing is confirmed, that is the result.

## Known limits
Bars cannot show the bid-ask spread actually paid, shorting is assumed always
possible at no fee within the day, and trading 60 stocks at once every
30 minutes is assumed to move no prices.

## Changes before the first run
A review before any real data was loaded led to these fixes:
- Early-close days are left out by the calendar, not by counting a stock's bars
  after the fact.
- A stock is traded at a decision only if it has real bars at 9:30, just before
  the decision and at the entry. An exit during a halt uses the next real price.
- Volume measures use dollar volume, so splits do not look like volume spikes.
- 14-day norms need 10 of the 14 days, so one missing day does not blank weeks.
- Daily measures (gap, previous-day moves, volatility) are computed on the full
  calendar before early closes are dropped.
- The one-bar-later result is reported for all 20 kept rules.
- The data vendor's free history starts in 2016, so the universe starts in the
  first month with 60 days of history.

## Changes after the first run
None.
