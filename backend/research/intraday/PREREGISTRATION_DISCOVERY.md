# Pattern search on the price data: procedure fixed before it ran

Written before the search touched any data. The aim is a pattern found in the
data itself, not taken from a paper. A search over thousands of rules always
finds "patterns" by luck, so the procedure below decides in advance what counts.

## Data
1-minute bid and ask quotes for the ETFs on hand (SPY, QQQ, and IWM and DIA if
downloaded), February 2017 on. Metrics beyond price: the quoted spread and the
vendor's tick volume, both only relative to their own recent average.

## What is searched
Decision times: 9:35, then every 30 minutes from 10:00 to 15:30. A trade enters
at the next minute's open and exits 30 minutes later or at the close.
Each of 19 measures known at the decision time (gap, moves since the open and
over the last 5 and 30 minutes, place in the day's range, distance from the
day's average price, volatility, tick volume and spread against their 14-day
norms for that time, trend efficiency, time since the day's high and low,
previous-day moves, strength against the other ETFs, volatility regime, weekday)
gives a rule: trade one way in its top fifth and the other way in its bottom
fifth. Rules are also tested inside each third of five market states, at each
time of day and pooled. That is about 7,000 rules. Direction is whichever made
money in the search period.

## Three periods
1. Search, to 2019-12-31. Rank rules by the t-statistic of daily profit after
   costs. Report how many beat the best rule from 200 shuffles of the days
   (the luck benchmark). Keep the top 20, skipping near-duplicates
   (correlation above 0.7).
2. Confirm, 2020 to 2022. A kept rule is confirmed if it has the same direction
   and a net t-statistic of at least 2.8 (5% across 20 tries).
3. Final test, 2023 onward. The confirmed rules, equally weighted, are run once.
   The code does not load this period before then. It was already used once for
   the four published strategies, but none of these rules has seen it.

Costs: the larger of $0.01 a share and 0.5 bp on each side.

## Pass mark on the final test
Net Sharpe at least 0.7, profitable at double costs, bootstrap chance of no
profit below 5%. If nothing is confirmed, that is the result.

## Changes before the first run
A review before any result was seen found that one measure (strength against
the other ETFs) was scaled by an average over all loaded days, including later
ones. It now uses the previous 14 days. The final test also refuses to run if
its confirmed rules differ from those saved by the search. The rule count is
7,101.

## Changes after the first run
None.
