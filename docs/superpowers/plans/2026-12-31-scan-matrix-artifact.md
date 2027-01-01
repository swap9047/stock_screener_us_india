# Scan matrix page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. The owner approved the design and asked for the
> build straight away, so it is executed in the same session.

**Goal:** a private Claude artifact that replaces the owner's Excel scan matrix, on TheWrap data and the screener's list.

**Architecture:** four plain files served by the artifact. `rules.js` and `data.js` are pure (no DOM, no globals beyond
`SM`), so Node can test them against this repo's own Python functions and against saved answers. `app.js` draws and stores.

**Tech Stack:** HTML, CSS, plain JavaScript; the artifact's `mcp` and `db` capabilities; Node and Playwright for checks.

**Spec:** `docs/superpowers/specs/2026-12-31-scan-matrix-artifact-design.md` ("Changes after approval" wins over the body).

## Global Constraints

* No ticker, list name or scan name in this repo. The page and its fixtures live outside it.
* TheWrap: at most 40 calls in any 60 seconds, 4 at a time, 8 figures a call; stop at once on a limit message.
* Connector text is shown with `textContent` only. Links only to `https://thewrap.in/`.
* A missing input never reads as a "no" or an "Add".
* Storage: 256 KiB a document; owner-only read and write rules.

## Review Focus

1. A name TheWrap does not know makes it refuse the whole figures call: drop it, ask again, show the stock as "no data".
2. A scan list that fails: "not checked", and Changes must not report its ticks as dropped.
3. A stock TheWrap returns under a BSE code: matched by link code or company name, not lost.
4. Refreshing twice on the same data day: one snapshot, and Changes still compares with the earlier day.
5. The page closed or storage failing halfway through a save: the last good snapshot still opens.

### Task 1: Rules (`rules.js`)
**Produces:** `SM.expertTake({stage,ta,mom,dist})`, `SM.conviction({sentiment,rs,off})`, `SM.sentiment(v)`,
`SM.zones(bars)`, `SM.taRules(bars, today)`, `SM.weekStart(d)`, `SM.officialStage(...)`, `SM.SCANS`, `SM.ticks(rec)`,
`SM.counts(ids)`, `SM.diff(prev, cur)`.
- [x] Test Expert Take and Conviction against `expert_views` / `conviction` on every combination and 5,000 random rows.
- [x] Test zones and the TA reading against `stock_data.find_sr_zones` / `compute_ta_rules` on 3,000 random price paths.
- [x] Test every Sentiment line of the spec, and the edges: exactly 15 / 25 / 10 / 0, turned to profit, loss narrowed, nothing.
- [x] Test the scan rules against the 30 December sheet: every figure-based scan equal on every stock.

### Task 2: Data (`data.js`)
**Consumes:** `SM.SCANS`. **Produces:** `SM.refresh({ask, today, prior, settings, onStep}) -> snapshot`, `SM.Pacer`.
- [x] Test parsing on the real answers (table, cards, list, list page 2, nothing matched, price bars).
- [x] Test each Review Focus line, a limit message, a retry that works, a retry that does not, and the 40-a-minute pacing.
- [x] Test the call count: at most 45 for the owner's list.

### Task 3: Page (`index.html`, `app.js`)
- [x] The four views, stock details, definitions, settings, refresh progress, saved history.
- [x] Check in Chromium at 390 and 1280 px, light and dark: first visit, saved data, refreshing, each failure, hostile text.

### Task 4: Hand over
- [x] Declare `mcp` and `db`, publish to the existing link, read the stored declaration back.
- [x] Hand over with what could not be tested here: the owner's first live refresh (done the same day, 52 calls).
