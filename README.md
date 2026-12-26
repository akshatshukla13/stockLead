# stockLead

Catches Indian market news and company filings early, so they can be analysed and turned into buy calls that you approve by hand.

**Built so far: the recorder, a study of past news, the overnight list, paper trades and a dashboard.** It marks potential buys and what not to buy now, and works out on paper whether buying would have paid. It never places an order. It uses no AI, so it costs nothing to run.

[![stockLead demo: the overnight list, the live feed, the market page and what the study found](docs/demo.gif)](docs/demo.mp4)

**[Watch the full demo](docs/demo.mp4)** (52 s, with sound). The app runs only on your own PC, so there is no live site.

- **19 sources** are checked every few minutes and matched to 3,254 listed companies.
- **Rumour or fact:** each story is compared with the company's own filings.
- **Tested before trusted:** in 719 past cases, buying good news at the next open lost 0.8% on average against the Nifty 500. So the rules have to prove themselves on paper first.
- **Built with** Python, SQLite and plain JavaScript.

The companies on the Overnight list and Live feed pages of the demo are made up. The other pages show real data from 24 December 2026. The voice is computer-generated. Nothing here is investment advice.

## Start it

1. Double-click `start-recorder.cmd` and leave the window open. This collects the data.
2. Double-click `start-dashboard.cmd` to see it at http://127.0.0.1:8750. Only this PC can open that address.

The dashboard cannot change what the recorder saved, so closing it never affects recording.

**To start the recorder by itself** when you sign in to Windows, double-click `start-with-windows.cmd` once. Double-click it again to turn that off.

**Keep the PC plugged in with the lid open.** The recorder stops Windows from going to sleep while it is plugged in. It cannot do that on battery, or when the lid is closed. To let the PC sleep, set `keep_awake = false` in `config.toml`.

If the PC was off for part of the day, the next start picks up the filings it missed, because NSE's feed lists the whole day. The feed restarts at midnight, so filings made after the last check of a day are lost. The overnight list says so when that happens.

## The dashboard

| Page | What it shows |
|---|---|
| Overnight list | News and filings from the last market close to the next open, including weekends and holidays |
| Live feed | Everything as it arrives. Filter by company, Adani, AI, cybersecurity or event type |
| Paper trades | Whether you would have gained or lost by buying on the news |
| My shares | Shares you own. Bad news about one says "You own this: check it now" |
| Market | The Nifty 500 over the last year with its panic days, and how each sector moved. Information only |
| Recorder | Which sources work, and how late their news arrives |
| History | Older versions of these pages, except Paper trades |

### New update and History

The recorder checks its sources by itself, every 1 to 10 minutes, and the pages refresh every 30 seconds. Click **New update** at the top when you do not want to wait. It does three things:

1. Saves what all five pages show now as a version in History.
2. Has the recorder check every source and the market figures at once. This takes up to a minute.
3. Tells you what is new, such as a new potential buy.

In **History**, open a version to see the overnight list, live feed, shares, market and recorder pages as they were then. The 8:30 list of each trading day is there too, without a click. An old version says so at the top, because its actions are out of date.

- The button can be used once a minute, so the sources are not asked too often. A source that refused the last check is left alone until its own waiting time is over. Google News searches are not repeated within 2 minutes, because Google refuses them if they come too fast.
- If nothing changed since the last version, no second copy is saved.
- The newest 300 versions are kept. Both limits are under `[dashboard]` in `config.toml`.
- The live feed in a version holds that day's items, without the routine ones.

### Paper trades

Every share the rules pick is bought on paper with real prices, ₹10,000 each. Nothing is picked by hand. There are two tests:

| Test | Bought | Sold |
|---|---|---|
| **Buy when the market opens** | 9:15 am, from the saved 8:30 am list | The same day's close |
| **Buy right after the news** | The first full minute after we have read the filing | The same day's close |

- Each result is shown after 0.4% costs, next to what the same money did in the Nifty 500.
- Buying 15 and 60 minutes later, and selling on day 3 and day 5, is worked out too.
- A share is skipped if it is already up more than 4%, and left out if it trades under ₹5 crore a day. The page still says what it would have earned.
- Prices update every 5 minutes while the market is open, or when you click New update.
- **Do not judge it before 100 trades on 20 different days.** Fewer can look good or bad by luck. The full rules are in the [paper trading plan](docs/paper-trading-plan.md). Do not change them once results come in.

### Overnight list

It fills up from the close at 3:30 pm and is saved at 8:30 am on every trading day, so you can look back in History at what was known before the open. Routine filings are left out and repeats are merged.

Each row says what to do:

| Action | When it is shown |
|---|---|
| **Potential buy at market open** | Good news that a company filing confirms, from an order of ₹100 crore or more or from a Nifty 500 company, with no price move reported yet |
| **Potential buy now** | The same, in the first hour it can be traded. After that it says "Too late to buy now" |
| **Don't buy now, buy later** | Bad news: raids, SEBI or RBI action, top exits, cyberattacks, fires, stake sales, US FDA action, fraud claims and similar. It gives a date to look again, 20 trading days on |
| **You own this: check it now** | The same bad news, about a share on your list |
| **Wait** | Good news with no company filing yet, or an order whose value was not found |
| **Skip** | Good news that is small, already in the price, a broker's opinion, or paperwork for old news |

Bad news always wins: a company with any bad news in the last few days is never a potential buy, whatever the good news is.

**These actions are not proven to make money.** The Paper trades page is testing them. "Little trading" on a row means the share trades under ₹5 crore a day, so it can be hard to buy or sell at the price shown.

- Buying good news at the next open lost 0.8% on average against the Nifty 500 by the close (719 past cases).
- Buying the morning after bad news lost 3.0% in 20 trading days (288 past days). Waiting 20 trading days first roughly matched the Nifty 500 by day 60, so waiting avoided the loss but did not make a gain.
- The page has no live prices. Check the price yourself, and skip a share that is already up more than 4%.

The limits are under `[actions]` and `[important]` in `config.toml`. Two more parts of the list show filings that came **ahead of the news**, and **everything else**, including tax demands under ₹100 crore, which the market mostly ignored in the study.

### Rumour or confirmed

| Label | Meaning |
|---|---|
| Confirmed | The company has filed about it with NSE |
| Denied | The company says it is not true |
| Rumour | We have not seen a company filing. **It may still be true**, as with a SEBI order the company has not filed yet |
| No matching filing | A story that is not one of the known event types, so we could not check it |

### Alerts

The recorder sends an alert when an important filing is not in any of our news feeds yet: bad news about a company, an order of ₹100 crore or more, or a deal by a Nifty 500 company. Each alert starts with the action. It also sends a short summary when the overnight list is ready. Alerts go to Telegram if you set it up, otherwise only to the log. The limits are under `[important]` in `config.toml`.

"Ahead of the news" means ahead of the feeds we follow. Traders with paid services may already have it.

## Commands

Set this once per PowerShell window, so the Python environment stays outside OneDrive:

```powershell
$env:UV_PROJECT_ENVIRONMENT = "$env:LOCALAPPDATA\stockLead\venv"
```

| Command | What it does |
|---|---|
| `uv run stocklead run` | Record continuously |
| `uv run stocklead dashboard` | Open the dashboard (`--port 8800` uses another address, `--no-browser` does not open a browser) |
| `uv run stocklead leads` | Today's filings that could move a price (`--all` adds vaguely titled ones, `--day 2026-12-24` picks a day) |
| `uv run stocklead news` | Today's news tied to a company, group or theme. `--bad` shows only bad news and price falls. `--about Adani`, `--about INFY`, `--about cybersecurity` or `--about raid` narrows it |
| `uv run stocklead status` | Counts, delay per source, and current problems |
| `uv run stocklead once` | Poll every source once. Use this to test whether a new server is accepted |
| `uv run stocklead setup-telegram` | Connect your own Telegram bot, or give it a new token |
| `uv run stocklead test-alert` | Send a test Telegram message |
| `uv run pytest` | Run the tests |

## Telegram alerts on your phone (optional)

Double-click `setup-telegram.cmd` and follow the three steps. It takes about two minutes, and nothing needs a restart.

You then get a message for each alert, one when the 8:30 am list is ready, one when a source stops working and one when it recovers. From 10 pm to 7 am messages arrive without a sound.

### Ask the bot

You can also send the bot a message. Tap **Menu** in the chat, or type one of these:

| Message | Answer |
|---|---|
| `/update` | Checks every source now, like **New update** on the dashboard, and says what came in |
| `/list` | Potential buys at the next market open, and what not to buy now |
| `/ai` | A PDF of the potential buys with all the reasons, to give to an AI yourself. See below |
| `/news` | The latest important news. `/news TCS` shows the last 7 days for one company |
| `/shares` | News about the shares you added on the dashboard |
| `/paper` | Paper trades: gain or loss so far |
| `/market` | Nifty 500 and the strongest and weakest sectors |
| `/status` | Whether the recorder and all sources are working |

A name on its own works too, such as `TCS`, `Adani`, `raid` or `IPO`. The bot answers only your own chat, and only while the recorder is running. It cannot place an order or change a setting. Messages you send while the recorder is off are answered when it starts again, if that is within 24 hours.

**The PDF from `/ai`** has a part for each potential buy: why the rules picked it, reasons to be careful, prices of the last 20 trading days, every report, and the words of the company's own filing. It also lists good news that is not confirmed yet, and shares not to buy now. The message below the file holds a question you can tap to copy. Open your AI, attach the PDF and paste the question.

No AI is used to make the file, so it costs nothing. An AI can be wrong too, so check its sources. Its answer does not change the paper trades, which keep following the rules.

The token is like a password for the bot. It is saved only on this PC, in `%LOCALAPPDATA%\stockLead\.env`. Never paste it into a chat. If it leaks, send `/revoke` to `@BotFather` and run the setup again.

## Where things are

- **Your data:** `%LOCALAPPDATA%\stockLead` holds the recorded data (`stocklead.db`), the versions in History (`history.db`), the log, secrets and your share list (`my_shares.json`). It is outside OneDrive on purpose, because syncing a live database can damage it. Set `STOCKLEAD_HOME` to move it.
- **Settings:** `config.toml` holds sources, polling times, topic rules and the overnight list settings. `patterns.toml` holds the event types, which of them are warnings, and their past record. Restart the recorder and the dashboard after a change.
- **Adding a source:** create a class in `src/stocklead/sources/` with the members listed in `base.py`, and add it to `build_sources` in `recorder.py`.

## How filings are sorted

| Tier | Meaning | Document downloaded |
|---|---|---|
| material | Could move the price up, such as order wins and acquisitions | Yes |
| review | Vague or unknown heading that may hide real news | Yes |
| risk | Likely bad news, such as penalties, lawsuits and resignations | Yes |
| routine | Fund NAVs, trading-window notices and similar | No |

An order value shown by `leads` is what the company typed into its XBRL form. Many leave it as 0, which is treated as unknown. The XBRL copy can also arrive hours after the PDF.

## How news is sorted

Each headline is tagged by simple word matching, without AI:

| Tag | Examples |
|---|---|
| Company | `BEL`, `CSBBANK` |
| Group | Adani, which covers nine listed companies |
| Theme | `cybersecurity`, `ai` |
| `BAD` / `good` | The event itself: raid, probe, cyberattack, order win, approval |
| `fell` / `rose` | The price had already moved when the story was written |
| Event | Raid, SEBI/RBI action, top exit, order win and ten others, only when a listed company or group is named. `news` prints the past record of each one it finds |

To follow something new, edit `config.toml` and restart the recorder. Add a search under `[news.searches]`, or copy a `[[news.tags.groups]]` or `[[news.tags.themes]]` block. Tag changes also apply to the last 7 days of saved news.

Word matching does not understand meaning. A headline can be tagged `BAD` when the news is good for the company named, such as security firms gaining from cyberattacks. Some sites also republish old stories with a new date.

## What past news did to prices

Measured on 24 December 2026 from 1,950 past news events since 2019. Returns are over the Nifty 500, after 0.4% costs, buying at the next day's open. "Ordinary falls" are falls of the same size in the same shares with no recorded news.

| After a fall of 3% or more | Cases | Back at old price within 20 trading days | Ordinary falls | Return after 5 days |
|---|---|---|---|---|
| Tax, ED or CBI raid | 32 | 46% | 64% | -1.1% |
| Chief executive, finance chief or auditor leaves | 52 | 25% | 62% | -4.3% |
| SEBI or RBI action | 55 | 43% | 63% | -4.7% |
| Large holder sells | 140 | 45% | 66% | -1.4% |
| Broker downgrade | 49 | 37% | 61% | -0.8% |

- **No event type was a proven buy.** Good news (order wins, buybacks, bonus issues, upgrades) lost money when bought the next morning, because the price had already moved on the news day.
- **Buying a raid during the fall also lost**, with orders 3%, 5% and 8% below the old price.
- **One lead is worth paper testing:** Nifty 500 shares that fell 8% within a day closed higher on average, whatever the reason. The gain was 1.5% before 2024 and 0.4% since, and a slightly worse buying price removes it.

Limits of the study:

- Companies that were delisted are missing, which makes recoveries look better than they were.
- Headlines have a date but no time, so it cannot test buying minutes after the news.
- Google shows only some old stories, and may favour cases that turned into long scandals.
- Many combinations were tested, so a single good-looking number can be luck.

To run it again (`patterns.toml` holds the event rules and the past records shown by `news`):

```powershell
uv run python research/collect.py          # past headlines, only the missing ones
uv run python research/study.py prices     # daily prices; repeat until none are left
uv run python research/study.py report     # full tables, also saved in the data folder
uv run python research/study.py shuffled   # same test on random dates, as a check
uv run python research/panic.py            # buying during the fall
uv run python research/later.py            # waiting before buying after bad news
```

## Known gaps

- The rules match words and do not understand meaning, so some entries will be wrong. Open the filing before relying on one.
- Small companies known by one word, such as Marsons, are not recognised in headlines.
- BSE refuses automated access, so companies listed only on BSE are not covered.
- NSE's website terms have not been reviewed yet. Do that before running this around the clock on a server.
- Scanned PDFs have no readable text. They are saved for 30 days and marked `no_text`. Only their heading reaches the overnight list.
- Exchange holidays come from Upstox. On 24 December 2026 its list ended at 25 December, so the 2027 holidays still have to appear there. Until they do, a 2027 holiday is treated as a trading day.
