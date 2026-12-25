# Paper trading plan

Written and built on 24 December 2026, before the first paper trade. The rules are fixed now so that they cannot be adjusted later to fit the results. Results are on the **Paper trades** page of the dashboard.

## The question

If we collect good news after the market closes and buy at the next open, do we beat the Nifty 500 after costs?

**What to expect:** the evidence so far says no. In the study of past news, buying after good news and selling the same day lost 0.8% on average against the Nifty 500 after costs (719 cases). Only 31 of every 100 trades beat it. That study had no exact news times, so the share had often traded for hours on the news before the test bought it. This test is fairer, because it buys at the first open after the news.

## The rules

| Rule | Setting |
|---|---|
| What we buy | Every share marked "Potential buy at market open" in the saved 8:30 list. That means good news confirmed by a company filing, from an order of ₹100 crore or more or a Nifty 500 company, with no price move reported yet. No picking by hand |
| Never bought | Any company with bad news on the same list, whatever the good news is |
| Also left out | Shares outside the normal EQ series, and shares with under ₹5 crore of trading a day (average of the 20 trading days before). They are shown on the page with what they would have earned, but never counted |
| **Main test** | **Buy at 9:15 am, sell at the same day's close** |
| Also measured | Buying at 9:30 am and at 10:15 am, and selling at the close of the 3rd and 5th trading day |
| Skip rule | At each buying time, skip the share if it is already more than 4% above the previous close. This also covers shares stuck at an upper limit of 5% or more |
| Prices | Buying: the first minute with real trades, at most 5 minutes after the buying time. Otherwise the share counts as not bought. Selling: the last price of the day |
| Size | The same amount in every trade |
| Costs | 0.4% for buying and selling together, as in the study. Results before costs are shown too |
| Compared with | The Nifty 500 over exactly the same minutes |

**Why one main test:** with three buying times and three selling times there are nine results. The best of nine often looks good by luck. Only the main test decides. The others are for information, and a better one would need its own fresh 100 trades.

**Why sell the same day:** single trades vary a lot. In the study, the luck left in an average of 100 trades was about 0.3% for same-day selling, and about 0.65% when holding for 5 days. Same-day selling gives a clearer answer.

**Comparing the three buying times fairly:** a share skipped at 9:30 am may have been bought at 9:15 am. So the times are also compared using only the shares bought at all three.

## Second test: buy right after the news

Added on 24 December 2026, also before any trade. It asks the project's first question: does reacting quickly to news earn a small profit?

| Rule | Setting |
|---|---|
| What we buy | Every share marked "Potential buy now": the same good news, filed between 8:30 am and 3:00 pm on a trading day. News after 8:30 am but before the open is bought just after the open |
| When | The first full minute after our own system has read the filing and chosen it, so our real delay is included |
| Also measured | 15 and 60 minutes later, and selling at the close of the 3rd and 5th trading day |
| Everything else | As in the main test: same amount, costs, 4% rule, ₹5 crore rule and comparison |

It has its own 100 trades and does not count towards the main test. **Only the main test decides whether the project ends.**

**First look, not counted:** four filings from the market hours of 24 December were worked out afterwards. Three were already up more than 4% three minutes after the filing, so the rules skipped them. One of those three, Bondada Engineering, was up 13.7% before its filing appeared. The fourth, Capacit'e, was bought on paper and lost 2.0% after costs.

## The stop rule

After 100 main-test trades on at least 20 different trading days:

| Result, after costs | What we do |
|---|---|
| Average is not better than the Nifty 500 | **End the project** |
| Better, but it could be luck | Run another 100 trades. No real money |
| Better by more than twice the luck margin, and still better without the 5 best trades | Discuss a very small real-money trial. That is a separate decision |

- **The 20-day minimum** matters because shares bought on the same day rise and fall together. 100 trades in one week would mostly measure that week.
- **100 trades is not proof.** An idea with no value at all would still come out slightly ahead about half the time. That is why "slightly better" does not lead to real money.
- Trades are not removed afterwards. If a data mistake is found, both results are shown, with and without the trade.

## Panic days: a separate test

Buying after a panic across the market or a sector does not count towards the 100 trades.

There were only about 15 market-wide panic days (Nifty 500 down 1.5% or more) and 27 days with only a sector panic (a sector down 3% or more) in the last 13 months. Paper trading would take years to give an answer, so the order is:

1. **Test on past prices first.** Daily prices for the sector indexes go back years and are free. Buy the sector index at the next open after a 3% fall and compare it with the Nifty 500 after 1, 3 and 5 days. Each day counts once, however many sectors fell.
2. **Paper trade only if that looks good.**

The study already tested buying single shares after a market-wide crash. Counting each day once, it did not beat the Nifty 500. Sector panics have not been tested.

## "Buy later": also a separate test

The dashboard says "Don't buy now, buy later" after bad news, with a date 20 trading days on. In the study, buying then roughly matched the Nifty 500, so there is no known gain. These trades are recorded on paper, bought at 9:15 am on that date and sold at the close 20 trading days on, counting the buying day as the first. They do not count towards the 100.

## Prices: no token needed

Checked on 24 December 2026. Upstox gives 1-minute prices without a token or an account, for single shares and for the Nifty 500, back to January 2022. Upstox could change this at any time. The fallback is its free read-only token.

Prices can be fetched after the market closes, so nothing has to run at 9:15 am except the recorder. If a day's prices are missed, they can be fetched later. The list itself cannot be recreated fairly, which is why it is saved every trading morning before the open.

## What is built

1. The recorder takes the trades from the saved 8:30 am list and from news during market hours. It writes each one down before its price exists, then fetches prices every 5 minutes while the market is open.
2. The "Paper trades" page: the result so far, how many of the 100 trades are done, the three buying times side by side, and every trade with its news.
3. Tests, including one that checks no trade uses news that arrived after the list was saved.

**Not built yet:** the panic-day test on past prices.

Lists saved from 28 December can count towards the 100, because these rules were written first.

## Agreed

On 24 December 2026 the user agreed to the main test and to buying only news that a company filing confirms.

**This can take months.** Many order wins come from small companies that trade less than ₹5 crore a day. On 24 December both potential buys for the next open fell under that rule.
