# Scan matrix page: replaces the Excel scan matrix, on TheWrap data alone

Owner request, 2026-12-30/31. This repo is public, so stocks, list names and scan names are left out here; the scan
rules and groups are in a private companion file (see "Where the private parts live").

## Why

The owner tracks ~160 Indian and US stocks in an Excel sheet built by hand from TheWrap, with Expert Take, Conviction
and Sentiment copied in from the screener. The sheet mixes two dates (this week's scans beside last week's Stage), counts
warnings as positives in its Total, has no history, and has to be rebuilt every time. The page replaces it and is meant
for two daily questions: what is worth adding, and which holdings need a look.

## Changes after approval (owner, 2026-12-31)

The owner approved this design and added: take the stocks from the screener, and use anything else there that saves
TheWrap calls. So, in one set of screener answers (its calls do not count against TheWrap's allowance):

* **Stock list, list names and thesis notes** come from the screener's own tabs, not TheWrap's watchlists.
* **TA reading** comes from the screener by default. Working it out from TheWrap's weekly bars, as approved below, stays
  as a switch in Settings, and fills in any stock the screener has no reading for when that switch is on.
* **Every Stage is TheWrap's** (owner, later the same day: "stage needs to be fetched directly from wrap mcp"). For a few
  hours the Stage as of the last weekly close was taken from the screener's upload; now a stock whose Stage began after
  that close is looked up in TheWrap's own Stage history (`company_technicals`, one call a stock), and the answer is kept
  for the week. A refresh made since that close already knows it, so regular refreshes ask for none. If the history does
  not load, this week's Stage is used, marked as new, and the page says so.
* **Surveillance** is read from TheWrap's surveillance figures (is it on a list now?) instead of its "put on a list
  lately" scan.
* **A Sheet view** (owner, later the same day: "can we view sheet view in this artifact?"): one market at a time, a row per
  stock and every column side by side, as in the workbook: the labels, distance from the averages, Stage, the five counts,
  every scan (those with no match hidden unless asked for), guidance, lists, and a totals row. The scans come before the
  guidance so ticks are in view sooner. It adds the workbook's guidance columns from TheWrap's figures, about 3 more calls
  a refresh: guided sales growth, promises kept (75% or more of those due is Reliable, 50% or more Mixed, less Unreliable,
  fewer than three due Too early, which is how the workbook worded them), margin guidance and the last call's date. They are
  shown, never scored, and a refresh goes on without them if they fail. The workbook's wording of a margin guide (a range
  and a year) would need a call a stock, so only its change is shown.
* One extra warning: a credit rating cut in the last 90 days (India), as TheWrap tags it.
* **Review of the whole page** (owner, later the same day): the first live refresh, recomputed with this repo's own Python,
  gave the same Expert Take and Conviction on all 157 stocks with figures, and all 4,747 India scan ticks matched the
  workbook of the same close. Changed after it: a missing TA reading, or one more than 4 days old, is named at the top of the
  page and in the stock's reason; a stock with no figures shows a dash under each scan instead of a blank; and only the
  figures the page shows are saved, so the India part takes about 100 KB instead of 175 KB of the 256 KB a document may hold
  (it would have been full at about 140 Indian stocks).
* **Rating direction, frozen labels, page scroll** (owner, later the same day: "keep the columns till label frozen as we
  scroll right", "can we make it full page scrollable"):
  * TheWrap's rating figures can carry the wrong direction (one upgrade date was a cut of one notch). A refresh now makes one
    `credit_ratings` call for the Indian stocks with a rating change in the last 90 days and lets the filing's own words
    decide: filings within 14 days of the date that all point the other way turn it round. Unclear, mixed or missing filings
    leave the tag as it was, and the stock's page quotes the filing or says none was found. If the call fails the refresh goes
    on and says the changes were not checked. A stock's saved tag changes only at the next refresh.
  * The Sheet and All stocks tables have no window of their own any more: the page scrolls both ways, with the headings at the
    top and the totals row at the bottom of the screen.
  * In the Sheet, Stock and the four label columns stay put sideways from 900 px wide. Below that they would fill the screen,
    so only Stock is frozen and three of the labels (not the TA reading) are repeated under the name.
  * The first live refresh with the rating check used 41 TheWrap calls and turned the wrong tag round.
* **TradingView links** (owner, later the same day): a blue diagonal arrow beside every stock name opens its chart in a new
  tab. The address names the exchange, because a bare ticker can open another market's company: from the suffix for India,
  from TheWrap's `exchange` figure for the US (it fits a call already made). Funds and foreign listings TheWrap has no figures
  for use a short built-in list from the workbook; a new one of those opens by its bare ticker.

Everything else is still from TheWrap. A refresh is about 41 TheWrap calls instead of 50, plus about 15 on the first one
after a gap (the stocks whose Stage moved since the weekly close): about 850 to 900 a month if refreshed every trading day,
instead of 1,500. The first live refresh used 52. The tables below show the approved numbers.

Because the TA reading now comes from the screener by default, the "at least 30 stocks" check of the weekly-bars reading
(Testing, 2) was not done; it was compared with the screener on 7 real stocks and with this repo's code on 3,000 made-up
price paths, with no differences.
- **Narrower Sheet (owner, 2026-12-31):** each scan column is 34 px, headings wrap at their words, and the table is about a fifth narrower. A click on a section heading (Labels, Price and Stage, Scans matched, the five scan groups, Guidance) folds the section to a 34 px strip; a scan section's strip shows its count for each stock and, at the bottom, how many stocks match. Folded sections are saved with the other settings (`settings/main`, `folds`) and apply to both markets.
- **Short label words in the two tables (owner, 2026-12-31):** Expert Take reads Add, Wait · pullback, Wait · strength, Hold · breakout, Hold · don't add, Caution, Pending; the TA reading is one word. The full wording is in the cell's tooltip, under the table and in the stock's details, and everywhere else on the page. The stored values and the rules are unchanged.
- **Promoter pledge warning (owner, 2026-12-31: "Only the pledge warning", out of five additions offered):** an India warning when 25% or more of the promoters' shares were pledged at the last quarterly filing (`pledge_pct`). It adds no points to Expert Take, Conviction or Sentiment. The stock's details, the Sheet's tooltip and Holdings to check give the exact share and the change last quarter (`pledge_chg`), and the details also the latest pledge date (`pledge_creation_date`); a smaller pledge is listed among the details' figures without a warning. The three figures are read in one `custom_scan` call of their own, about one more call a refresh; if it fails, the refresh goes on, the warning shows as not checked and a note says so. A stock without the figure is "not checked", never "no pledge". Saved data now lists the scans it was made with (`scans` in `meta/latest` and in each `days` document), so a scan added later is not reported as a change against a day that didn't have it.
- **Short percentages in the Sheet (owner, 2026-12-31):** the three percent columns (from the 10-week and 40-week averages, guided growth) show one decimal under 10 and whole numbers from 10, without a plus sign; the % is in the heading and the exact figure on hover. The decimal under 10 stays because Expert Take's limit is 5% above the 10-week average.
- **Highlighted scan columns (owner, 2026-12-31):** the scans the owner's workbook leaves visible in its India sheet (19 of 47) have a yellow heading and a light yellow column; the rest are plain. (The starting list was widened the same day, see the next point.)
- **Choosing the highlighted scans, and seeing only those (owner, 2026-12-31):** How it works lists every scan by group with what it looks for and a tick box per market; the choice is saved in `settings/main` (`marks`: `{in, us}`, or null for the starting list). The starting list holds every scan the workbook leaves visible (owner: "all the visible scans from file needs to be part of it"), 19 for India and all 17 for the US, plus seven suggested to the owner; a button cuts it back to the workbook's visible scans alone. Unknown ids in a saved choice are ignored. The Sheet has a "Highlighted scans only" box (`quick`, saved too) that hides the other scan columns and shows every highlighted one, with a match or not, as the workbook does; nothing is yellow then, or when all of a market's scans are highlighted; the counts under Scans matched still cover every scan, and a sort by a scan it hides goes back to Expert Take. The box is disabled for a market with nothing highlighted. Where every scan is highlighted it hides nothing, and the line under the filters says so.
- **Labels no longer frozen (owner, 2026-12-31: "make labels section unfrozen"):** only the Stock column stays in view when the Sheet scrolls sideways, at every screen width. This replaces the frozen labels above. Under 900 px the labels are still repeated under the stock's name.
- **Opportunities tab and market switch (owner, 2026-12-31: "i dont need new ones. only the one in my lists. priority should be to add which are good adds within my invested sphere and then indicte which are screaming buys for ones not held. also artifact should give option to select us or india stocks at top"):** the page opens on Opportunities, which replaces Worth adding and shows only stocks on the lists. First the holdings that are good adds: Expert Take is Add, Conviction High or Medium, Sentiment not Negative, and no warning except a price above the brokers' target; holdings at Add that fail one of these are folded below with the reason. Then the stocks not held that pass everything: Add, High Conviction, Positive Sentiment, at least one Setup scan and no warning at all; the page calls them standouts, because TheWrap's terms ask for descriptions, not advice. The other Adds are folded with what is missing, and the rest by how close they are to the Add range (close is within 1.5 points, or Add once this week's Stage holds). The checks were proposed, not the owner's own figures, and have not been tested as a forecast. Order: Conviction, its points, Setup scans, relative strength. An India / US switch in the header sets every view and is saved with the settings; it replaces the market filter of All stocks and the Sheet's own switch. PE and sector are read in a call the refresh already made.
- **Narrators (owner, 2027-01-01: "use narrator view bullish or postibe stance to clear edge cases", "narrator's are hand picked so their stance are important"):** every refresh makes one read-only query to the research library (Supabase, `kg_api`) for the views of the last 184 days on the listed stocks. Opportunities has a section, "Backed by a narrator", for stocks at Add that only a label holds back: Conviction, Sentiment, a missing Setup scan or a price above the brokers' target. One narrator or more must be bullish, and none against it. Any other warning keeps a stock out. Bullish means the newest in-depth view has high or medium conviction; a brief mention never lifts a stock but can count against it, and an exit counts from the day it happened. Each row says what holds it back, the view in short, what was said before, and what has to hold. A fold under it lists holdings a narrator likes while the chart says Hold or Caution. Narrators are also shown under every stock on the tab, in Holdings to check and in a stock's details, in red when against. They add no points to any label: a forward test was too small to score them. If the library does not answer, the last views stay with their date and the rest of the refresh is unaffected. The views are saved as text in a document of their own. In the same change, a quarter's sales growth that TheWrap lacks is taken from the screener when the two agree on that quarter's profit growth within 10 points; the scans keep to TheWrap's own figures.
- **Held or All, and the order of Opportunities (owner, 2027-01-01: "a switch at top option to make only held vs all", then "Build, standouts second"):** a second switch beside the market one shows only the holdings or everything on the lists. It holds for every tab, is kept for the next visit, and replaces the two "Holdings only" boxes; a refresh still reads and saves every stock. Opportunities is six open sections: good adds among the holdings, standouts not held, close to Add, backed by a narrator, wait for strength, wait for retracement. That is the owner's order except that the standouts come second, not last, because under the rest they sat below the stocks still to wait for. With only the holdings in view the standouts are left out. Holdings come first in every section, a heading folds its section and the choice is kept, and a pledge warning there says how large the pledge is. Three smaller folds stay under their sections: holdings at Add with a serious warning, stocks at Add that are not standouts, and holdings a narrator likes while the chart says Hold or Caution, which now also shows their warnings.
- **A Stage that turns down this week (review, 2027-01-01):** Expert Take keeps the Stage of the last weekly close, so a stock at Add or Wait can already be in a later Stage this week. Opportunities showed only the two Stage numbers. Every row there now says in red what the stock becomes if this week's Stage holds, when that is no longer an Accumulate. The stock stays in its section until the week closes.
- **Slanted headings in the Sheet (owner, 2027-01-01: "Build slanted headings", chosen over level ones):** each scan has a short name of at most 19 characters, drawn at 52 degrees over its own column; the full name and what the scan looks for show on hover, and How it works lists both names. A highlighted scan has a yellow line under its heading instead of a solid yellow block. The table is as wide as before (level headings made it a third wider and showed half as many scans at once). The heading rows stick to the top as one opaque block, because a slanted name reaches over its neighbours' cells. All stocks uses the same headings for its scan group.
- **Plainer Opportunities wording (review, 2027-01-01):** Close to Add says what the stock has to do ("Needs to get back above its 10-week average (1.2% below)") instead of a distance in points from a range. A section with no stocks is one line: its name, 0 and why.
- **Changed 1 January 2027, after use (the Add range, in the page and the screener app):** the owner asked for "range of -1.5% to
  5%", so a Stage 2 stock is an Add from 1.5% below its 10-week average to 5% above it, both ends included; it started on the
  average before. Close to Add is within 1 point of that range (the owner: "make it 1% of range, instead of 1.5%"). Both apps hold
  the same rule, and the page's is tested against the screener's own code (18,913 cases).
- A stock at Add whose label would become a Hold or Caution if this week's Stage holds is never a good add, a standout or backed by
  a narrator. A holding goes under "check first", the rest under "not a standout", and Holdings to check gives the same reason.
- **TheWrap takes precedence (owner, 2027-01-01: "wrap takes precedence. dont worry on deviation between screener and wrap"):** where
  TheWrap and the screener differ on a stock, the page uses TheWrap's figure and says nothing of the difference. A stock's details no
  longer show the screener's own Expert Take and Conviction, or its other growth figures for the quarter. The screener still fills in
  what TheWrap leaves blank, and the page says where it did.
- Labels are worked out again when saved data is opened, so a changed rule shows without a refresh. Each saved day carries its
  rule's number; a day saved under the old range is read so that only the stock moving counts as a change, not the rule.
- **Stocks TheWrap doesn't cover are filled from the screener** (the owner: "fill missing from screener"). Every Stage still comes
  from TheWrap where it has one. Where it has no figures, the Stage (from the weekly upload), close, averages, relative strength and
  the quarter's growth come from the screener: one more screener call for each list that holds such a stock, none to TheWrap. The
  labels use the page's own rules, the stock is marked, its scans show as not checked, and it is never a good add or a standout,
  because nobody checked its warnings. If that call fails, the last refresh's averages stand in, and a note says so.
- **The Add range again, the same day (the owner: "make add range from -1 to 4%, close to add -1 to -2%"):** a Stage 2 stock is an
  Add from 1% below its 10-week average to 4% above it, both ends included, in the page and the screener app. Close to Add is from
  1% to 2% below it, and a stock that becomes an Add if this week's Stage holds; above the range is always Wait for retracement.
  This replaces the two ranges above. The edges are the owner's choice: in a two-year price test Stage 2 stocks 4-5% above the
  average did no worse than those inside the range. Saved days keep their rule's number (now 3), and a day saved under any earlier
  range is read so that only a stock that moved counts as a change.
- **Close to Add, the same day (the owner: "show 4-5% above under close to add"):** it now also lists Stage 2 stocks 4% to 5% above
  the 10-week average. Only the section changes: their label stays Wait for retracement, so the screener app is not affected.
- **Market breadth tab, the same day (the owner: "build the breadth tab"):** context only; it changes no label, scan or section. Top
  to bottom: TheWrap's market mood (score, its parts, a year of it); the market's main index against the holdings list with the most
  stocks there (200- and 50-day averages, 52-week highs and lows, how far below the high), from the screener; all stocks (Stage 2
  share, new highs and lows), from TheWrap; sectors by TheWrap's strength ranking with the holdings and the stocks at Add in each
  (changed below); and the screener's AI-written read, folded. One line of it opens Opportunities. The two sources are
  never mixed in one figure, because one counts every stock on exponential averages and the other an index's members on simple ones.
  - A refresh asks for it first: four TheWrap calls and five screener calls. Every part is read on its own. One that fails keeps
    its last reading, whose day is then said, and never stops the refresh; only TheWrap's call limit does.
  - A day whose session had not ended when the screener worked it out is left out, because every other figure is a close.
  - It is saved as one more document beside the others, as text, and a page opened without it says to press Refresh.
  - Charts are drawn in percentages of their box, read by pointer, touch or arrow keys, and have their figures in a table.
- **Turning up, the same day (the owner: "build turning up section and add pullback scans to close to add"):** a section after Close to
  Add for stocks leaving a base while Expert Take still says Hold or Caution. One of five early-turn scans gets a stock in, with a
  relative strength rank of 70 or more; a weaker one goes in a fold. It is a watch list: it changes no label, and the tab's number
  leaves it out. A stock another section already shows at Add or as a wait stays there, so none appears twice.
  - Order: holdings, then the stocks new to Stage 2, then by strength. Each row says which scan matched, its label now and after the
    week, who is buying, and its warnings.
  - The strength floor comes from a small price test (two years, 88 stocks, Stage estimated from prices): new Stage 2 stocks that were
    already strong beat the typical stock 70% of the time after 4 weeks, weaker ones 42%. After 13 weeks the gap was mostly gone.
  - Close to Add shows which pullback scans a stock matches and, after the holdings, lists those that match the most first.
  - Nothing new is read from either source.
- **Buying signs on Opportunities, 2027-01-02 (the owner asked whether the page follows stocks turning around from Stage 1 or 4 with
  good price and volume action, what it does with cheat entries, and whether the highlighted scans count; then approved these three):**
  - **Six signs**, each counted once: buying pressure in the market's top tenth, a rising volume trend (India only; two scans say the
    same thing), quiet accumulation, smart money convergence, smart money with a breakout, and an insider buying streak.
  - **A second way into Turning up:** Stage 1 or 4, a relative strength rank of 70 or more, a price above the 10-week average and two
    or more signs. Before this, a strong stock that was being bought but had no turn scan was in no section at all.
  - **A Buying line** in Good adds, Standouts, Close to Add and Turning up. In Turning up the order is now holdings, new Stage 2, cheat
    entries, the most signs, then strength. In the other three the order is as it was.
  - **What FIIs, DIIs and promoters did** is named apart with the quarter it is for and is not a sign: the filings can be three months
    old. In the 21 days after a quarter ends the page names the one before it "or later", because companies file on different days.
  - **A Cheat entry tag** under the stock's name wherever it appears on Opportunities.
  - **Not done on purpose:** no sign is needed for an Add (on the day it was built only 5 of 14 Indian stocks at Add had one, and quiet
    volume on a pullback is often normal), signs add no points to any label, and the scans highlighted on the Sheet do not rank
    anything here, because changing a tick would reshuffle the opportunities.
  - **Not tested as a forecast:** the saved price history has closes only. In the same two-year test early turns from prices alone beat
    the typical stock 49% of the time after 4 weeks and 35% after 13, so the section stays a watch list.
  - The volume trend is now saved with each stock. A refresh from before this has none, and Turning up then says so. No new calls.
- **Review for faults, and fewer TheWrap calls, 2027-01-01 (the owner: "take a fresh look and thorughly review artifact for failure and
  inaccuracies . see if we can make wrao mcp calls more efficient and reduce it"):** about 36 TheWrap calls a refresh instead of 47,
  and about 20 when no price has moved since the last one.
  - **Packing.** TheWrap splits an answer at about 39,000 characters, and each further page is a call. Figures are now grouped by their
    measured size as well as the limit of eight, and the page picks the plan with the fewest pages for the number of stocks.
  - **Lists worked out instead of read.** Two US lists follow exactly from figures (471 of 471 and 22 of 22 companies on the day
    checked). This also lets companies under $1B be checked for them. One India list runs from the largest company down, so its
    first page, with the last row's size and TheWrap's own score for the small ones, settles every stock; if the score and the list
    ever disagree, all of it is read.
  - **Nothing read twice.** The figures are saved as they came. The first call of a market holds its closes, averages, ranks and
    Stages. When they equal the saved ones for every stock, what comes from prices alone is taken from the save, and results,
    guidance, filings, brokers and funds are still read. Not when the save was read within four hours of the close, lacks a stock or
    a figure, or came from another version of the page. "Read everything again" under How it works skips this.
  - A credit rating change already checked against its filing is not looked up again.
  - **A figure TheWrap drops or renames** used to fail the whole refresh. It is left out, the scans that need it are "not checked",
    and a note names it. Only the eight figures the labels cannot do without stop a refresh. A call that keeps failing is asked once
    more for the label figures alone.
  - **One slow list or Stage history** no longer stops a refresh. A list still dated before the figures is named in a note.
  - **Sentiment and losses.** A US company still making a loss can score +2 for a better margin, even one whose loss grew. The review
    changed that to 0; the owner did not want it ("no dont want to keep it"), so the scoring is as it was before. The details now say
    when a company is still making a loss.
  - **Growth TheWrap lacks.** Where it cannot say how profit did, the screener's sales and profit growth are used together and said so.
    Where both have figures that would score differently, TheWrap's count and the stock's details show the screener's.
- **Sectors and Stage 2, the same day (the owner: "can we compute how many of invested universe are in stage 2" and "another column
  that highlights top opportunities not in my invested universe ... maximum to 2 max per sector"):** both come from what a refresh
  already saves, so neither adds a call.
  - The line on top of Opportunities gives the share and count of the holdings in Stage 2 beside the share of all stocks. It counts
    the Stage the labels use, of the holdings that have one.
  - The sector table has a last column, at most two stocks a sector from the owner's lists that are not held: at Add, and passing the
    checks of a good add or backed by a narrator. Standouts come first and are marked, then the ones a narrator backs (also marked), then
    the rest, each in the order of Opportunities. One with a warning, or whose Stage is turning this week, is left out.
  - The table no longer follows Held | All. The At Add column holds only holdings in both, because with All it would repeat the new one.
    A sector with no holding shows when it has such a stock.

## A copy inside the screener app (owner, 2027-01-01)

The owner's office computer can't open Claude but can open the screener app. Asked for: every refresh made on the phone
pushes the same page to the app, readable there after sign-in; refreshing from the app is not needed.

Approaches considered:

* **Through the screener's own connector into the research library's database** (chosen). The page already calls that
  connector, the app already reads that server, and the market reads are already kept in the same table
  (`kg_market_meta`), so there is no new storage, secret or service.
* Through the connector into the private data repo: a commit of the whole page per refresh, a new GitHub token on the server,
  and up to five minutes before the app pulls it.
* Rebuilding the page inside the app: TheWrap can only be read through Claude's connectors, and two versions would drift.

What was decided:

* **The page sends its own source along with its data** (built into it, packed), so the copy is always the version it came
  from and nothing about the page is written in this public repo. TheWrap's raw figures, which only a refresh needs, stay out.
* **One call a refresh** (`save_page_copy`, about 270 KB; a page's call may carry 1 MiB), after the refresh is saved and
  drawn. It uses no TheWrap call. A failed send is never repeated by itself: the page says why and shows **Send to screener
  app**, which is also under How it works.
* **Only the newest copy is kept**, replaced whole and only by one that opens.
* **In the app**: a switch at the top, Screener or Scan matrix, bound to the address so the view can be bookmarked. The
  copy fills the window (owner's choice over a tab beside News). It is drawn before the app loads anything, so it opens without
  the watchlists, and never before sign-in.
* **The copy reads only.** No Refresh, no Send, no TA setting; a switch or a fold changed there lasts until it is closed.
* **Sealed**: anything holding the connector's address could send a "page", so the app runs the copy in a frame with no
  access to the app's own page, where the stored sign-in lives, and with a policy that lets it connect to nothing.

Checked: `checks/test_page_copy_010127.py`, and by hand the whole chain in a browser (a refresh on the page, its own call through
the real connector code, the real app after sign-in): all six tabs showed the same words as the page, on a desktop and a phone.

## Goals

1. One private page (a Claude artifact) that opens on the last saved data and has a Refresh button.
2. Every figure from TheWrap. Expert Take, Conviction and Sentiment are worked out in the page.
3. Show what changed since the last refresh.
4. Every label can be opened to see exactly why it says what it says.
5. About 50 TheWrap calls a refresh, and never close to its limits.

## Non-goals

* No scheduled task: a day the page is not refreshed has no snapshot (owner's choice).
* No change to the screener. Its own Expert Take, Conviction and Sentiment stay as they are.
* No news reading and no "which scans worked" analysis in this version. Snapshots store closes, so the second can be
  added later without losing the history gathered until then.

## What would make it a failure

* A label that looks certain when an input was missing.
* Old figures shown as if they were today's.
* A refresh that trips TheWrap's per-minute limit and pauses the account.

## Constraints

* TheWrap allows 60 calls a minute, 1,500 a day and 15,000 a month; going over the per-minute limit repeatedly pauses the
  account. A figures call takes 8 figures and up to 200 stocks, and its answer runs to a second page at about 40 KB.
* TheWrap's data is descriptive. The page shows labels and reasons, never an instruction, and links to TheWrap.
* An artifact can call a connector only for the person viewing it, and stores up to 100 MB.
* Text from a connector is shown as plain text, never as page markup.

## Approaches considered

| | How it works | Trade-off |
|---|---|---|
| **A. Save when you refresh (chosen)** | Each refresh stores that day's data | Fewest parts; gaps on days without a refresh |
| B. Also save daily by a scheduled task | A Claude task fills every day | No gaps, but can fail unnoticed and uses Claude allowance |
| C. Weekly upload only | Read the scans from the screener's weekly export | Fewest calls, but scan ticks go stale within days |

For the three columns the owner chose **TheWrap alone** over keeping the screener's result and management ratings.
Compared with the screener's labels on 149 stocks (prices of 2026-12-30): Expert Take is the same on 133 (13 of the other
16 are stocks whose Stage changed since the last upload), Conviction on 110 and Sentiment on 102; no Conviction moved
between High and Low.

## The three columns

**TA reading** (input to Expert Take). The screener's own TA Rules flowchart and settings, on TheWrap's weekly bars,
judged on the last completed week. It gave the screener's reading on all 7 stocks tried, 5 of them with converging averages.
The 133 above assumes it does on the rest; the build checks that (see Testing).

**Expert Take.** The screener's rule unchanged; the first line that fits decides:

| Case | Label |
|---|---|
| No Stage | Pending |
| Stage 1, TA Bullish Signal | Accumulate · Add |
| Stage 1, momentum accelerating or recovering | Hold · Wait for breakout |
| TA Exit or Be Cautious | Caution |
| Stage 4 | Caution |
| Stage 1 otherwise | Hold · Wait for breakout |
| Stage 3 | Hold · Don't add |
| Stage 2, close 0-5% above the 10-week average | Accumulate · Add (Wait for strength if there is no TA reading) |
| Stage 2, more than 5% above it | Accumulate · Wait for retracement |
| Stage 2, below it or distance unknown | Accumulate · Wait for strength |

**Stage changes in mid-week.** TheWrap dates each Stage's start. If the Stage began before the last weekly close, it is
used as it is. If it began this week, Expert Take keeps the Stage it was using at the last refresh and shows "if this week's
Stage holds: ..." beside it. With no earlier refresh to look back on, it uses the new Stage and marks it "new this week".

**Sentiment.** How good the last quarter was, not a forecast. Growth is against the same quarter a year ago (the same half
year for a company that reports half-yearly):

| Latest quarter | Points |
|---|---|
| Sales up 15%+ and profit up 25%+ | +2 |
| Sales up and profit up 10%+ | +1 |
| Profit down | -1 |
| Sales and profit both down | -2 |
| Anything else | 0 |
| Guidance raised / cut on the last call | +1 / -1 |

+2 or more is Positive, -2 or less is Negative, else Neutral. A turn from loss to profit counts as profit up 25%+; a new or
wider loss counts as profit down; a narrower loss scores 0. When profit growth is missing the page uses operating profit
growth, then EPS growth, then whether the operating margin rose (as profit up 25%+) or fell (as profit down). Where TheWrap does
not say either whether the company makes a profit, the screener's sales and profit growth are used together instead. The details say
which was used. With neither sales nor profit growth the label is **No view**, which adds nothing to Conviction.

**Conviction.** The screener's own version for stocks that have no scan list:

| Part | Points |
|---|---|
| Sentiment Positive / Negative | +1 / -1 |
| Relative strength above 0 and within 10% of the 52-week high | +1 |
| Relative strength above 10 and within 5% of the high (instead of the line above) | +2 |
| Relative strength below -10 and more than 25% under the high | -1 |

+2 or more is High, -1 or less is Low, else Medium.

## Scans

* **Worked out in the page** where TheWrap's rule can be repeated from its figures: 37 of 47 India scans and 14 of 17 US ones.
* **Read from TheWrap's own list** for the rest. Three rarely ticked India lists were not confirmed against the sheet
  because it had no ticks to compare; reading them from the list avoids the question.
* The sheet's single Total is dropped. Each stock gets five counts: **Setup, Strength, Business, Ownership, Warnings**.
  Warnings are never added to the others.
* Scans that say the same thing count once (for example the two buying-pressure scans).
* A scan nobody matches is hidden, and comes back the day a stock matches it.
* Two warnings are added that the sheet lacks: exchange surveillance lists (India) and distribution warnings (US).
* US stocks lead with relative strength and distance from the 52-week high, since most have no scan ticks.

## The page

```
 Scan matrix            India 30 Dec · US 30 Dec      [ Refresh ]
 [Changes 14] [Worth adding 9] [Holdings to check 6] [All stocks]
 ---------------------------------------------------------------
 Changes since 24 Dec                       (holdings first)
 STOCK A  *   Stage 4 -> 2 this week        Caution (if it holds: Accumulate)
 STOCK B      Conviction Medium -> High     Sentiment Neutral -> Positive
 STOCK C  *   New warning: distribution
```

* **Changes**: Stage, the three labels and scan ticks that differ from the previous snapshot. Holdings first.
* **Worth adding**: Expert Take "Accumulate · Add", best Conviction first, then most Setup and Strength ticks. Warnings
  stay visible on the row. The two "Wait for..." groups follow, folded.
* **Holdings to check**: holdings with Caution, Don't add, Low Conviction, Negative Sentiment or any warning, most
  reasons first, each reason written out.
* **All stocks**: the matrix. Filter by market, list or label; sort by any column; open a group to see its scans.
* **A stock**: tap a row for the points behind each label, its ticks, results dates, guidance and a TheWrap link.
* It must work on a phone: the first three views are lists there, and only the matrix scrolls sideways.
* Holdings are the stocks on the lists marked as holdings in the page's settings, which start as the two invested lists.
* A results date already past is not shown as the next one.
* A stock on several lists appears once, with all its lists shown. TheWrap's lists also carry a thesis note; the page
  shows it when it is filled in.

## Refresh and calls

| Step | Calls | When no price has moved |
|---|---|---|
| Watchlists | 0 (the screener's) | 0 |
| India figures | 12 | 8 |
| US figures | 6 | 4 |
| India scan lists | 10 | 5 |
| US scan lists | 3 | 2 |
| Fear and greed, sectors | 4 | 0 |
| Credit ratings, last week's Stage of stocks that moved | as needed | as needed |
| **Each refresh** | **about 36** | **about 20** |
| Weekly bars, once a week, only when chosen in the settings | about 100 | 0 |

* At most 40 calls a minute, 4 at a time: a normal refresh stays under that, so it no longer waits out a minute.
* The weekly bars are read on the first refresh after the week closes, and for a stock that newly needs them. Only the
  result is stored (week, close, averages, zones, reading), not the bars.
* Before starting, the page says how many calls it will make. No Claude, screener or StockScans calls are made.

## When something fails

* A failed call is tried twice more after a pause. A limit message stops the refresh at once and says when to try again.
* One unknown name makes TheWrap refuse the whole figures call, so a stock it does not know, or has no figures for (such as
  a fund), is listed as "no data" and left out of the calls.
* If the figures fail, nothing is saved and the last data stays on screen with its date.
* If one scan list fails, its column shows "not checked" for that day, never "no", and Changes ignores it.
* If weekly bars fail for a stock, Expert Take uses last week's reading and says so; with none, it can never say Add.
* If TheWrap's data is still from the last saved day, the refresh updates that snapshot instead of adding one.
* If storage is not available, the page still works for that visit and says that nothing is being saved.

## Where the private parts live

The page is private to the owner and holds the list names, scan names and scan rules in its own Definitions view. During
the build they are also in `docs/private/scan-matrix-rules.md`, which git ignores. Nothing about the owner's stocks goes
into this repo.

## Testing

1. Expert Take, Conviction, the TA reading and its support/resistance zones: the page's versions against this repo's own
   functions on thousands of made-up rows, with no differences allowed.
2. The TA reading on real weekly bars for at least 30 stocks, against the screener's. Any difference is explained before
   the page is handed over.
3. Scan ticks against the owner's 30 December sheet.
4. A whole refresh on saved answers, including each failure above, on a phone-sized and a desktop screen.
5. The owner's first live refresh, with the page showing the calls it used.

## Left to the builder

Colours and type, table styling, how snapshots are split in storage, and the order of the calls. The existing test page is
updated in place, so its link stays the same.
