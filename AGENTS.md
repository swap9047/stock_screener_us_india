# AGENTS.md — working in this codebase

> Canonical guide for any coding agent (Antigravity, Cursor, Codex, …). `CLAUDE.md`
> imports this file rather than copying it, so there is one source of truth — edit here.

A self-hosted Streamlit stock screener: technical indicators + AI verdicts over several
watchlists, with GitHub Actions cron jobs for the background work and Discord alerts.

Read this before changing anything. It is deliberately a **contract plus traps**, not a
tour — most bugs this repo has hit were registration or ordering mistakes that the
sections below would have prevented.

---

## Running it

```bash
streamlit run app.py
```

There is a login gate (`get_auth_credentials`, `app.py`). It's skipped entirely when no
credentials are configured, and in headless tests you bypass it by seeding
`session_state["authenticated"] = True` (see **Verifying a change**).

Secrets come from Streamlit secrets first, then env vars: `DATA_REPO_TOKEN`,
`GEMINI_API_KEY`, `GITHUB_TOKEN`, `GITHUB_REPO`, `GITHUB_BRANCH`, `DISCORD_WEBHOOK_URL`,
`AUTH_USERNAME`, `AUTH_PASSWORD`. See `DEPLOYMENT.md`. Locally, `llm_util` and `app.py`
also load `.env`.

**Gemini keys are discovered by name prefix:** every secret or env var starting with
`GEMINI_API_KEY` joins the rotation (`llm_util.gemini_api_keys`), and
`RotatingGeminiClient` picks one per call to divide the ~250-call nightly load. **One secret can hold them all** (owner, 2026-11-26): `GEMINI_API_KEYS` = `key1,key2,...` (commas or line breaks; the same value works in Streamlit's secrets as a top-level line, where the dashboard's Re-analyze reads it). The five workflows name it like any other key (one line, no `toJSON`), and a value with commas under ANY `GEMINI_API_KEY*` name is split (`llm_util.split_key_list`), each key named `GEMINI_API_KEYS[n]` by its place in the list, a key also listed on its own counted once. The runner masks only a secret's WHOLE value and this repo's logs are public, so `log_redact.py` (every AI step pipes through it) masks each key of the list on its own (`key_patterns`). GitHub secrets cannot be read back, so adding a key means pasting the whole list again; with this secret a new key needs no workflow line at all, whatever its number. Separate secrets keep working. **A new key as its own secret needs a secret AND a line in five workflows,
unless it takes a spare name** (2026-11-26): Actions only exposes a secret to a step that names it, so the four AI
workflows (news, Sentiment, Expert Take, market read) and `gemini-keys-check.yml` each list the keys in the env of the
step that runs the AI script -- `GEMINI_API_KEY`, `_BACKUP`, `_BACKUP_B` and `_B2` through `_B9`; a secret that is not set comes
through blank and `llm_util` ignores it, so a key added under the next free name needs only its secret.
`checks/test_gemini_keys_workflows.py` keeps the five lists identical. **Do NOT find the keys by prefix from
`${{ toJSON(secrets) }}`** (tried in PR 64, reverted the same night): GitHub HOLDS BACK any workflow that serialises the
whole secrets context -- the run is parked as `action_required` with no jobs until someone approves it, so the by-hand
check never started and the 9 PM jobs would have been held (probed on a throwaway branch: the same trivial workflow ran
with a plain step and was held with `toJSON(secrets)`; the check fails if it comes back). **Gemini keys: run "Check Gemini
keys"** (`gemini-keys-check.yml`, by hand) after adding one: it lists the keys the job found (each key of a joined secret by its place, `GEMINI_API_KEYS[2]`) and tries each once on 3.5
Flash Lite. Every AI run logs `[key rotation] N key(s): ...`; if that number is lower than expected, a secret is missing
or misnamed (the name must start with `GEMINI_API_KEY`). A key that hits a per-minute limit sits out 120 s for THAT model only (the pause is per (key, model) since 2026-11-23: a key-wide pause let one model's 429s bench the key for every other model); one that spends its DAILY quota
for a model (Google's `...PerDay...` quota id) is retired for that model for the rest of the
run, and once every key is out the ladder steps to its fallback model at once. Before
2026-10-23 a daily-exhausted key rejoined every 120 s and failed again.

**Calls per key, one table for both apps and every job** (owner, 2026-11-26; `kg_key_usage` in the research library's database,
created by the transcription app's store). `RotatingGeminiClient._pick` counts every request under Google's quota day (Pacific,
`llm_util.quota_day`), the key's fingerprint (`key_fingerprint`: 8 hex digits of its SHA-256; no key is ever stored or shown) and the
model; `flush_key_usage` adds the counts to the shared table, which also holds the transcription app's: by the database when
`MARKET_DB_URL` is set (the four AI workflows install `psycopg` and pass it to the AI step; `market_lookup.MarketDB.add_key_usage`
INCREMENTS the stored count, as `market_writer`, which `kg.MARKET_TABLES` lets write it), else POSTed to the Vercel function
(`api/market.py`: `POST /api/market {"key_usage": [[day, key_id, model, calls], ...]}` and `GET /api/market?usage=today`, both
token-checked and validated row by row, on the existing route so no third function is bundled) when `MARKET_API_URL` and
`MARKET_API_TOKEN` are set (the dashboard: **add both to the screener app's Streamlit secrets**, the values the transcription app
uses), else dropped. A job flushes at exit (`atexit`, registered by its first count), the dashboard at most every 5 minutes. Sends go in chunks of 200 (`KEY_USAGE_CHUNK`; the function takes 500 a request); the stored counts are INCREMENTED, so a read timeout or a 504 is never resent (it may have counted), a connection failure, 5xx, 401/403 or 429 is kept for the next flush, any other 4xx dropped (2026-11-29 review). The panel reads the table at most once a minute while ticked. The log line
has a count only. The sidebar line under Settings · Models says how many Gemini keys the DASHBOARD itself holds (`render_key_count`, "🔑 8 Gemini keys in rotation", a warning when it holds none; 2026-11-30): the table below can list keys this app does not hold, since its rows come from the shared table. The dashboard's **Settings · Models → 🔑 Calls per key today** shows the table (`llm_util.key_usage_table`, the
same as the transcription app's). `checks/test_key_usage_112626.py` and P9 of `checks/test_model_settings_render.py`.

**There is no test framework, but there are checks.** `python3 checks/run_all.py` runs 4200
offline regression checks in ~1.5 min on 4 cores (no secrets, no network, no data files; the suites run in parallel,
`CHECKS_JOBS` workers, default the CPU count, `CHECKS_JOBS=1` serial, output in sorted order), and
`.github/workflows/checks.yml` runs them on every push. Anything needing real prices, the
private data repo or a live API is run by hand — see `checks/README.md`. Changes are also
verified by rendering the app headlessly; recipe at the bottom.

---

## Module map

~32.3k lines total (the app itself; checks/ adds ~26.1k). The weighting matters: `app.py` is over a quarter of it.

| File | Lines | What it owns |
|---|---:|---|
| `app.py` | 8274 | The entire UI: tabs, tables, sidebar, filters, sort, editors, AI control bars, News + Alert Rules tabs |
| `stock_data.py` | 3525 | yfinance fetching, all indicator maths (TradingView-exact RSI/ATR/ADX/VStop, held to bar-by-bar Pine ports by `checks/test_tv_parity.py`), watchlist/markets registry IO, `get_filterable_metrics` **Prices and flags** (owner's review, 2026-11-22): the indicator download is `auto_adjust=False` (split-adjusted, dividends not back-adjusted, as TradingView and the breadth / perf jobs; with dividend adjustment the table's 52W high and averages sat below TradingView's); every `below_*` / `crossed_*` flag and the 52W / 5Y distances compare UNROUNDED values, and price levels are stored with `round_price` (at least 2 decimals and 4 significant figures): at 1 decimal a 5.02 close under a 5.04 200-day SMA read 5.0 vs 5.0, not below, so cross alerts on low-priced stocks were missed. The app shows 2 decimals under 100 (`_price_fmt`). |
| `alerts.py` | 1171 | Alert rule evaluation + Discord message building; every Discord post goes through `send_discord_batch`, which appends the disclaimer |
| `news_summary.py` | 1491 | The news digest (Sunday and Wednesday 6 PM ET, the last 7 days -- `NEWS_WINDOW_DAYS`; owner, 2026-11-26: it was 6 AM ET daily with a 24-hour window): search and filter (3 stocks at a time, `NEWS_CONCURRENT_TICKERS`), then edit. Dated by its slot (`news_slot_date`, `NEWS_SLOT_HOUR_ET`; an Indian ticker's window ends on the IST date at the slot, which at 6 PM ET is already the next day; the US session has closed and the hourly perf run at 5 PM ET stored its close, so that day's big moves are in the same digest), funds skipped (`is_fund`), the code sets each company header and drops filler lines, the filter drops repeats of the previous digest and items about another company, and a failed editor falls back to code-formatted bullets. Owner, 2026-11-01: the code adds two lines per watchlist after the editor -- **Results due** (the filter writes `RESULTS: YYYY-MM-DD` instead of a bullet, `split_results_tag`; each date shown once) and **Big moves (5%+)** (`session_moves`: from `dashboard_perf.json`'s stored closes, each settled session in the window once, never a live close; the filter keeps a move only with a company-specific reason). A failed run is saved `run_failed` (`news_check.py`, before posting), and the slot's retry searches only the stocks that failed (`reusable_outcomes`); the earlier slot's notes, results dates and checked sessions ride along as `prior_slot` (`earlier_slot_info`) so the retry's repeat checks still see them. **Leftovers** (owner, 2026-11-15): a run with fewer than half failed still posts, but is saved `retry_pending` + `posted` and exits 1, so the Worker's next hourly dispatch for the slot runs again: it searches only the stocks still unsearched and posts a short follow-up for those with news (`build_followup_messages`), never a second digest -- Google's search model returned 500 for most calls on 2026-11-10 (16 of 38 stocks never searched that day) and 11-13 (9). The search step (`N1`) tries 6 times per stock since then (saved in Settings · Models; each 500 comes back in ~2 s). The Discord digest says how many stocks could not be searched; the News tab adds each bullet's source links (`summary_with_source_links`; not Discord: the redirect URLs are ~250 characters and expire) **A failed filter is a leftover, never posted** (owner's review, 2026-11-22): when N2 fails on every model the stock is recorded failed (`failed_stage: "filter"`, its `search_text` kept), so its raw search text never reaches the editor, the digest or a follow-up (it used to go out unfiltered: old items, other companies, filler); it counts toward `retry_pending`, and the slot's retry runs only the filter on the kept text (`reusable_searches`). Counts gain `filter_failed`; Discord and the News tab say "could not be checked". Follow-ups post material notes only. |
| `fundamentals_eval.py` | 1500 | Sentiment ("fundamental view") generation + validation. **The column's label** (owner, 2026-11-29) is `sentiment_for_row`, attached live by `stock_data.apply_view_fields_to_rows` after the Stage fields (and recomputed by `publish_market.screener_records` with the upload): for a stock the Stage export rates, Curr Result (Excellent +2 .. Poor -2, Pending 0) + Curr Mgmt (Bullish +2, Optimistic and Neutral 0, Cautious -1, Bearish/Poor -2; Optimistic was +1 until the owner's change of 2026-12-27: 40% of those stocks beat the median over two results seasons, against 60% of Bullish; the trend still ranks it above Neutral, `SENTIMENT_MGMT_RANK`) + the AI rule's signals at small weights, never counting one thing twice (owner, 2026-11-29) -- a broker's upgrade/downgrade +/-1, once confirmed (`news_confirm.py`; everything reads it through `counted_analyst`); ONLY when Curr Mgmt has no word, guidance raised/lowered +/-2 and guidance above/below consensus +/-1 (capped together at +/-2, one guidance event) and the quoted outlook +/-1 (what management says and guides is what Curr Mgmt rates); ONLY when Curr Result has none (blank, Pending, unrecognised; "Neutral" is a word), a beat/miss +/-1; a scan in the owner's `flow_buy` group +1 and one in the `bearish` group -1, each at most once, and one in the `growth` group +1 only when Curr Result has no word (a gap-filler, like the beat/miss) (`_scan_signals`, groups from Settings; see `conviction.py`); and a material news event Expert Take's news step recorded, +/-1 each while under 14 days old, once confirmed (`countable_news`, `_news_events`; what was found but not counted, and why, is `not_counted`, shown in the hover and published as `sentiment_not_counted`: `news_upside` / `news_risk`, owner 2026-11-29: the surprise neither export column rates); a negative one only when it is a big shock (`SENTIMENT_NEWS_RISK_CATEGORIES`: plant disruption, accident or fire, fraud, default or downgrade, lost major contract) -- the first live run counted every flagged risk and docked 43 of 106 stocks, 16 for promoter pledging and 15 for regulatory notices; those stay the Expert Take flag only. The outlook and beat/miss agreed with the export on 24 of 47 and 41 of 62 stocks, so counting both scored one fact twice (`_ai_signals`, tagged by kind and read as `score_sentiment` reads them; none from a view the guard set aside; the profit change is never counted, Curr Result rates the quarter); +/-2 is the cut-off (`SENTIMENT_CUTOFF`). **Credit rating scans** (owner, 2026-12-27; `_rating_signals`, the `rating_up` / `rating_down` scan groups, read from the StockScans and both Wrap lists): an upgrade in the last 90 days +1, a downgrade -1 -- nothing while the news step counts the same change (a confirmed one), and an upgrade scan is ignored while the news holds a downgrade from the last 90 days (the export can get the direction wrong): `expert_views.carry_news_risk` remembers it under the view's `rating_downgrade` (`rating_downgrade_known`), which counts nothing by itself. The AI rule alone let one cautious quote (-6) or one downgrade (-3) outvote a quarter worth at most +2: on 2026-11-29, 11 of its 20 Negatives were Strong/Excellent quarters with Optimistic/Bullish management, 6 on one cautious quote; now a clash lands on Neutral. Prev Result / Prev Mgmt are a trend in the hover, never counted. A stock with no export word keeps the AI rule below unchanged (`basis: "ai"`). The row also carries `sentiment_detail` (label, basis, drivers, trend, points, flag, `ai_label`) for the cell; the publish sends `sentiment_drivers` / `sentiment_basis` / `sentiment_trend`. **The stored `reasoning` is the AI rule's own case** (2026-11-29): on the export basis it can argue for another label (46 of 106 stocks on the first day, 11 the opposite way), so the hover, the AI notes and the publish mark it with `reasoning_note` (and `ai_rule_sentiment`) whenever the write-up's own call differs; Claude chat had reported such a stock as a contradiction. `checks/test_sentiment_hybrid_112926.py`. The AI rule: The model only extracts facts; `score_sentiment` decides the label, weighted toward forward signals (guidance ±15, quoted outlook ±6, guidance vs consensus ±3, named-firm action ±3; the quarter's profit >15% YoY or a beat/miss ±1 only breaks ties; with no forward signal, profit >+25% / <-20% YoY decides alone). The search window is anchored to each company's last results (`search_window_for`) A view written after both searches failed (`⚪ No Source`) never replaces a fresh prior, whatever its label (2026-11-22: a Neutral with no facts used to; `_search_failed_unknown`). |
| `github_sync.py` | 928 | Atomic config push, the end-of-run push of edited config (`unpushed_config_files`), merged with a newer copy in the data repo rather than pushed over it (`_merge_with_remote`, owner 2026-11-09) + `workflow_dispatch` trigger. Sync-state updates go through `_update_sync_state` under a lock, and every temp file is unique (`mkstemp`): two browser sessions on one container used to share a fixed `.tmp` path (2026-11-22) |
| `json_merge.py` | 128 | The three-way merge behind that (owner, 2026-11-09): dicts key by key, lists of plain values (a watchlist's tickers) keeping both sides' additions and removals, lists of dicts with an `id` (alert rules, custom columns) item by item; the same item changed on both sides keeps the app's value and is named. Key and item order follow the app unless the data repo reordered them. Order-sensitive equality (`_same`): Python's `==` calls two dicts equal in any key order, so a tab reorder read as no change. Stdlib only |
| `expert_views.py` | 1178 | Expert Take. The verdict is decided in code, live (`decide_expert_verdict`, `expert_take_for_row`), from Stage Analysis and the TA Rules flowchart since 2026-11-01 (owner: "stage and ta should suffice"), first match wins: no Stage is Pending (no stand-in: a late upload is flagged instead, `stage_analysis.late_upload_notice`); S1 on a Bullish Signal is `Accumulate · Add`; S1 with Stage Mom Accelerating/Recovering (`_MOM_UP`) is a base turning, `Hold · Wait for breakout` whatever TA says; TA Exit or Be Cautious is Caution; S4 is Caution, also with TA turning up; the rest of S1 is `Hold · Wait for breakout` and S3 `Hold · Don't add`; every other S2 stock is Accumulate (`_s2_call`; owner, 2026-12-28), and its LIVE close against the 10W EMA (`distance_to_10w`) alone picks the label: `· Add` from 1% below the line (`EXPERT_10W_ADD_LOW`) to `EXPERT_10W_ADD_PCT` (4%) above it (owner, 2027-01-01; it was the line to 5% above), `· Wait for retracement` further above, `· Wait for strength` further below; a row with no 10W EMA or no TA reading is never an Add. **The label** (owner, 2026-12-28) is a field of its own, `expert_action` (`EXPERT_ACTIONS`, best first; the same list in `filters.CATEGORICAL_METRICS`): `expert_take` stays the first word alone, because saved rules, alerts and the wrap-up compare with it. `attach_expert_take` sets the two together and is the only code that does (app rows, publish, live lookup, library job). The Expert Take cell shows the label, a sort on Expert Take orders by it (`apply_sort_levels`), and the Expert Action column repeats it, so it starts hidden: it is there to filter on. **No strength test**: for two days (2026-12-27/28) an S2 stock also needed weekly RS above 10 and to be within 15% of its 52-week high, or it was a Hold; the owner dropped it knowing the numbers (six years of weekly closes of the watchlist stocks, 13 weeks forward: all S2 stocks TA does not warn on beat the typical stock 54% of the time, strong ones 57%, the others 52%; S1 47, S3 45, S4 44; today's list, so it leans to past winners; Stage estimated from prices; the comment above the constants has the details). Both numbers stay in the reasons as context. The S1 Hold and the S4 Caution are the owner's of 2026-12-27. Inside a Stage, TA Rules' other readings told nothing further, and Sentiment and Conviction stay out (owner's choice after the test: read them beside it). Sentiment, Trend, Tech Uptrend, CE, PEAD, the export's Stage 2 run and its RS rank are shown in the reasons as context, never counted; the export's warnings (a guidance cut, a distribution warning, ...) are an `FYI, not counted:` line (owner, 2026-12-19). News is FYI only (owner, 2026-11-01; from 2026-10-04 it lowered the verdict one step): an active news risk is attached (`news_noted`, `news_risk`, the ⚑ badge) and never changes the verdict; `news_lowered` is always False. Since 2026-11-29 the news step also records a material POSITIVE event (`news_upside`, `NEWS_UPSIDE_CATEGORIES`: very large order, capacity / new plant, key approval, transformative deal, credit upgrade or major debt reduction; dated and quoted like the risk, carried over by `carry_news_risk`, never in the verdict), and the risk list names accidents, fires and safety incidents; Sentiment counts both, +/-1 while active and confirmed by the second question (`news_confirm.py`, 2026-12-27), which also puts the first announcement's date on the event (an old story loses the badge with it; one that is not what it was called keeps it: the badge is FYI, and the news behind it is often real). The Stage fields must be on the row BEFORE the verdict (`apply_view_fields_to_rows` attaches them first; `publish_market.screener_records` and `market_lookup.lookup` recompute it with the stored Stage). The nightly model writes the explanation and trade plan and reports the news risk. Its prompt also gets Sentiment's checked facts for the quarter (section 4) |
| `filters.py` | 657 | The boolean condition engine — shared by UI filters **and** background alerts Typed values (owner's review, 2026-11-22): `parse_number_text` reads separators (Western or Indian grouping), a trailing % (the number as typed: % metrics are stored as percent figures), K/M/B, L/lakh, Cr/crore and a $ / ₹; a numeric metric against text that is not a number fails closed -- "1,000,000" used to be compared as a string, so 250,000 passed "> 1,000,000". **Composite chain items** (owner, 2026-12-04): besides a metric comparison and `{"type": "rule"}`, a chain takes `{"type": "any", "conditions": [...]}` (true if ANY inner item is: an OR group, so `(A OR B) AND (C OR D)` is two items, which a left-to-right chain cannot write) and `{"type": "stage", "values": ["S2"]}` (the current Stage as S1-S4 via `stage_code`; the stored value is a label like "S2 Advancing", so a plain `in` could say it, but the item keeps to the code and does not depend on the label's wording). `_passes_item` evaluates every kind and fails closed on a malformed one; `describe_*` parenthesise a group; `flatten_conditions` / `leaf_metrics` are how anything that lists a rule's metrics or rule references (`alerts._metrics_used_in_conditions`, `_rule_references`, `rules_using_prior_verdict`, `dead_rule_legs`, the weekly wrap-up, the app's rule-in-use hint and rule search) reads a chain, so an inner item is never missed; `alerts._is_current_condition` accepts both types or a scan whose first item is one would load as the disabled "old rule format" stub. A rule with neither type behaves as before. The Alert Rules / Advanced filters list shows a composite item and can move or remove it, not edit it (remove and re-save from the Filters panel). `checks/test_filter_groups_120426.py` |
| `breadth_charts.py` | 375 | Plotly building blocks for the News tab's breadth / highs-lows / drawdown / return panels (both views; the drawdown row, 2026-10-30, is four lines, % of stocks 10 / 20 / 30 / 40%+ below their 52-week high), and the phone behaviour (`is_mobile`: stacked panels, no zoom or drag) |
| `breadth_math.py` | 251 | Breadth maths (% above the 200-day and 50-day SMAs, 52-week highs/lows, % of stocks at least `DRAWDOWN_LEVELS` 10 / 20 / 30 / 40% below their 52-week high of closes -- `drawdown` / `drawdown_history`, owner 2026-10-30, 40% replacing 50% the same day -- per-day denominators), each over a stock's OWN sessions, so a mixed India + US group counts right — shared by the index-breadth job **and** the app's per-watchlist breadth view; `assemble_closes` builds a watchlist's panel from `dashboard_perf.json` **Mixed India + US lists** (owner's review, 2026-11-22): a stock whose whole exchange has no close on a row (India's forming bar before the US prints, ~10 h a day; an exchange-only holiday) counts at its own latest session for up to `CARRY_ROWS` (3) rows, so All Invested no longer reads India-only (5/6 instead of 5/10); a row nobody traded is still dropped and a stock silent while its exchange traded (a suspension) still left out. Single-exchange panels, every index included, are unchanged. |
| `llm_util.py` | 1257 | Shared Gemini-call plumbing (timeout wrapper, retry/model-ladder logic, `FailureFuse`, key rotation) for the three AI pipelines. **Searches that did not search** (owner, 2026-11-15): Gemma 26b often answers a grounded search with an empty reply or a "No news found." line and no search in its grounding metadata (4 of 10 stocks on 2026-11-13 that another model found news for), yet it never records a search for a stock that really is quiet either (7 of 7 over a weekend), so a missing search cannot mean failure on its own. `SearchReplyCheck` (the N1 loop, E1, F1, F2) gives such a reply ONE more try on another key and then takes it as quiet (`RecheckReply`: `run_model_ladder` returns the held reply when no later rung answers); leftover tool-call text (`{"action": "google_search", ...}`) is always a failed, retryable try (`UnusableSearchReply`). `generate_with_timeout(..., key_sink=)` reports the key that served a reply, so a rejected reply is retried on another key. `leftover_warning` / `kept_previous` (owner, 2026-11-16) build the one `::warning::` line the two nightly jobs end with when stocks kept the previous night's view (below) **Dead models and keys** (owner's review, 2026-11-22): a model that cannot answer for the rest of a ladder -- a 404, a 403 on every key, or every key out of its daily quota (`ModelExhausted`, raised by the rotating client without another call) -- has its remaining rungs skipped with no wait (`is_dead_model`, `next_wait`), in `run_model_ladder` and the news N1 loop; a retired id in an x6 chain used to cost 6 calls and ~60 s of waits a stock. A 403 retires only that (key, model) pair (`is_permission_denied`, `_forbidden`); only a 401, an invalid or expired key or a disabled API kill a key on every model (`is_key_invalid`): a preview model refusing a key used to take it out of the Gemma search too. After a 500 that came back in under `FAST_500_SECONDS` (10) the next try waits only the base. |
| `weekly_wrapup.py` | 379 | Weekly Discord digest. `advance_state` is the only writer of "weeks in the list"; a watchlist stock with no row on a Sunday keeps its entry (`unjudged`, owner 2026-11-16), as the daily alerts keep theirs (`prune_state`) |
| `custom_columns.py` | 293 | User-defined formula columns |
| `ticker_notes.py` | 156 | Per-ticker notes, manual flags and the **Thesis** (owner, 2026-12-20: the investment case, blank until written; written in the sidebar's Ticker Notes panel or the **📝 Edit theses** grid, a `st.dialog` with a row per stock of the watchlist picked, nothing saved until Save, `thesis_changes` / `apply_theses`: only cells that changed, note and flag kept; `set_ticker_note(..., thesis=None)` keeps the stored one, and the panel's Clear keeps it too). The Thesis column follows Notes, shown by default (`thesis_122026_added` places it once in a saved layout -- not `thesis_added`, which a reverted change of 2026-12-19 left set in the owner's layout without the column; `column_layout.RECOMMENDED_LABELS` has it after Notes), filterable as text. **The one hand-written field that is published** (owner's choice): `market_api`'s `thesis` group, brought along with `trend` and `stage` (`COMPANION_GROUPS`); `publish_market.py screener` takes it from `ticker_notes.json` (a blank one is None), the publish's refill (`keep_previous`) never brings a cleared one back, a live recompute keeps the stored one; named in `api/mcp.py` (a connector that cached the old description needs a reconnect). A thesis reaches Claude chat with the next data refresh. Notes and flags stay private. `checks/test_thesis_122026.py`. (`signal` was retired on 2026-10-04; the ticker dot is Expert Take's colour) |
| `stage_analysis.py` | 964 | Stage Analysis, uploaded not computed. **Since 2027-01-01 the weekly upload is the TradingView + StockScans export** (owner: "only this will provide as upload"; `checks/test_stockscans_export_010127.py`): `Ticker` and a `Stage` cell `S3 - S2 (Established 10P)` (the stage before, the stage now, the weeks in it: `stage_prev`, `stage`, **Stage Weeks** `weeks_in_stage`, shown in the Stage cell for EVERY stage, a hidden column to filter on; the confidence word only restates the weeks and is not kept; `S? - S?` is "Unknown", so Pending), MOM (Strong = Accelerating, Weakening = Losing momentum, Weak = Declining, `MOM_ALIASES`), AvgVol (the word only), CE, PEAD ("Mod" = Moderate, "No" = blank, no direction), and the scans, results, management and target columns below. **It has no TheWrap column, and importing it CLEARS what TheWrap filled** (owner's choice; `merge_upload(clear_wrap=)`, `WRAP_FIELDS`), for stocks not in the file too, and the Wrap scan names with their filters: last month's buying scans and credit upgrades would otherwise have counted in Sentiment for good. Sector, Industry and Board stay (`KEPT_FIELDS`). **A column only one export fills and no stored stock has a value for is not offered** (`unused_columns`: the table, the picker, the sort, the Filters menu), while the saved layout keeps its place (`column_layout.with_parked`), so it comes back with an upload that fills it. `weeks_in_stage` is a field of its own, never `stage_weeks` (TheWrap's Stage 2 run count), because the research library prints that one as "Stage 2 run N weeks". **The TradingView + TheWrap export** (the only upload from 2026-12-19 to 2027-01-01; `checks/test_thewrap_export_121926.py`) is still read, told apart by its `wrap_stage` column; the rest of this entry describes it. Every value is the latest FULL CLOSED week, so upload weekly. The header -> field map is in the module docstring; in short: **Stage** from `wrap_stage` (1-4, or "Stage 2"; anything else is counted as `bad_stage`, the row kept without a Stage; the cell reads `S2 Advancing · 14w` for a Stage 2 run, `stage_label`), **S2 Weeks** (`stage_weeks`) from `wrap_weeks_stage2`, **Stage Mom** from `wrap_mom_phase` (Accelerating / Recovering / Losing momentum / Declining), **CE** from `wrap_cheat`, **PEAD** from `wrap_pead_drift` (signed words best-first; the export also writes unsigned Weak / Moderate / Strong, kept as written; "None" is blank, `parse_pead`), **Stage Vol** from `wrap_vol_trend` (Explosive / Rising / Stable / Declining / Drying Up, `STAGE_VOL_COLORS`; the indicator's reading, separate from the computed Vol Trend). **The other TheWrap columns** (owner, 2026-12-19; shown and ordered by `column_layout.py` since 2026-12-20, only the four columns another column already shows hidden by default, `DEFAULT_HIDDEN_LABELS`): Wrap Scans / Wrap Match Count, Wrap Extra Scans / Count, Wrap Warnings / Count (each list + count, `_LIST_COLUMNS`; a list shown like Scans), S2 Status (`S2_STATUS_VALUES`; "none" / a dash is blank), S2 Start, S2 Return %, Wrap RS Rank / Band / Trend (the export's own; Conviction keeps the screener's RS), Sector, Industry, Results Date (`parse_result_date`: "4 Nov" has no year, so it is the date between `RESULT_DAYS_BACK` (275) days before the upload and `RESULT_DAYS_AHEAD` (90) after; "Nov 12, 2026" and ISO read as written), and the India-only Delivery %, ASM/ESM/GSM, Days Flagged and Board (`BOARD_VALUES`; blank on a US row, never 0). Word fields are `CATEGORICAL_FIELDS` (dropdowns, best-first, coloured in `app.py`: `STAGE_MOM_COLORS`, `PEAD_COLORS`, `S2_STATUS_COLORS`, `RS_BAND_COLORS`, `RS_TREND_COLORS`), free text `TEXT_FIELDS` (text filters), the rest numeric. A word outside its list is kept as typed, shown uncoloured and named in the upload preview (`bad_values`, by header); a number that will not read is dropped and named. **A column the file lacks or carries empty** is named in the upload preview before the import (`column_notice`, from the readers' own tables, `EXPECTED_HEADERS`; owner, 2026-12-26: the signal counts arrived empty in two uploads and blanked a shown column silently); a scan nobody matched, an empty list whose count is there, the India-only columns of a US-only file and the Stage 2 run's of a file with no Stage 2 stock are not. Wrap Bullish / Bearish / Net are gone for that reason (`checks/test_upload_columns_122626.py`). **Not imported** on purpose: `Watchlists`, `Fast`, `Med`, `Slow`, `Beta`, `wrap_mom_rank`, `wrap_mktcap` (no unit), `wrap_avg_wkly_value` (the screener computes its own). **Scans / Scan Count** come from `stockscans_scans` / `stockscans_scan_count` (owner, 2026-11-29; the cell shows the first two names + `+N`, every name on hover; display-only, sorts by the count; Scan Count numeric, coloured by band; a US row has none and stays blank, never 0, while an India row that passed no scan is 0), **Curr Result / Prev Result** (`RESULT_VALUES`) and **Curr Mgmt / Prev Mgmt** (`MGMT_VALUES`) from the export's `Curr Results` / `Curr Mgmt Sentiment` / ..., default-visible right after Stage Vol (`checks/test_stage_export_columns_112926.py`). **Six analyst-target columns** (owner, 2026-12-09), right after Prev Mgmt, default-visible, numeric: Target Avg / Median / Min / Max (prices in the stock's own currency; separators and currency signs read), Analysts and Target Upside %. **Target Upside % is worked out live, not taken from the export** (`live_target_upside`, owner: "recompute live"): the mean target over the row's own `last_close`, attached by `apply_stage_to_rows` and redone by `market_lookup` after it copies the stored targets; the export's figure stands in only for a row with no close (`checks/test_analyst_targets_120926.py`). **The owner's Wrap scans**: one tick column per scan, `Wrap Match Count` and `wrap_combined_scans`. **No scan name is in the code** (public repo): a scan column is any header outside `KNOWN_HEADERS` whose cells are only ticks or blank (`wrap_scan_headers`; an all-blank one between two ticked ones is a scan nobody matched this week); the combined list is read first and the ticks fill in. **A scan name may hold a comma**, the list's own separator: `parse_scans(text, known=)` puts neighbouring parts back together when they spell a tick column's header (2026-12-26: three such names had each been stored as two scans that do not exist, on 61 of 165 stocks, with a filter apiece; a file uploaded before the fix is cleared by uploading it again). The names in order are kept in `stage_analysis.json`'s meta (`wrap_scan_names`, kept by an upload without them), and the **Filters panel offers each scan as its own Yes / No filter** (`Wrap scan: <name>`, right after Wrap Match Count; `quick_filters` kind `wrap`), saved as a `{"type": "wrap_scan", "name", "matched"}` chain item (`filters.wrap_scan_matches`: Yes = the list names it, case and spacing ignored; No = checked and not matched; no Wrap data fails both), so a saved scan or alert rule takes it too (Advanced filters shows it, not edits it) (`checks/test_wrap_scans_121926.py`). Every field is published in `market_api`'s `stage` group (Claude chat's `get_market_metrics` / `get_watchlist`, Supabase's `kg_api.market_metrics` and the research library's Q&A; `kg_market_catalog` is rewritten on each publish, so new fields reach Supabase with the next data refresh or Stage upload) and named in `api/mcp.py`'s tool text (a connector that cached the old description needs a reconnect); `market_lookup.STAGE_FIELDS` follows the group. The export has bare symbols, so rows are matched to the tickers the watchlists hold through its Exchange column (NSE <-> `.NS`, BSE <-> `.BO`, else no suffix); the preview names what matched nothing, and a stock the file lists under both Indian exchanges while you hold one is worded apart (`listing_notices`, 2026-12-27: "on none of your watchlists" was shown although its held listing had been read): a caption when the held listing has its own row, a warning that it was not updated when only the other listing is in the file. An upload MERGES (tickers in the file are replaced, the rest kept, each dated). Once its push to the data repo succeeds, the upload starts the full `data-refresh.yml` (`github_sync.start_refresh_after_stage_upload`, owner 2026-11-07), whose publish step sends the new Stage and the Expert Take worked out with it to the research library at once: an upload on a Friday evening or a weekend, outside the Worker's window, used to reach the library only at Sunday 22:00 ET. Stdlib-only (`json_store`): `filters.py` imports its value lists, so the alert gate must be able to import it. `COLUMN_DEFS` is the one list `build_column_defs` and `get_filterable_metrics` both read. Shared with the research library and Claude chat as `market_api`'s `stage` group (every `COLUMN_DEFS` field plus `stage_uploaded`): `publish_market.py screener` takes them from `stage_analysis.json`, not the snapshot (an upload lands between refreshes), and a live recompute keeps the stored values (`market_lookup.STAGE_FIELDS`). A late upload -- more than `STAGE_STALE_DAYS` (10) old for a stock the watchlists hold (`upload_status`) -- puts a red banner at the top of the app (above the tabs) and is posted to Discord by `alert_check.py` (`post_late_stage_notice`); `daily-alerts.yml`'s gate counts it as due, so the post goes out once per 9 PM ET slot even with no rule due. It is posted AFTER the rule check, and only when that did not fail (owner, 2026-11-16: posted first, it went out again on every hourly retry of a run that failed its data check) |
| `market_read.py` | 725 | The News tab's **market read** (owner, 2026-10-31): for Nifty 500 and the S&P 500 only (`READ_INDEX_KEYS`; owner, 2026-10-31: the other four `index_registry` indexes get none, and their column shows a line saying so), a few sentences on its four charts -- % above the 200/50-day SMA, 52-week highs vs lows, % of stocks 10-40% below their 52-week high, your invested list vs the index -- shown in a box above the index charts, one per column, open when the tab loads (owner, 2026-10-31) with an (i) button that folds it away; an open box pushes the charts down. Code computes the FACTS (`build_facts`: where each reading sits in its own history, changes over 1/5/20 sessions, last cross of 50, "lowest since", streaks, the equal-weight curve's windows -- the same maths as `calculate_portfolio_returns`), the model only words them: 3.8-flash x1, then Gemini 4 Hydrogen x1 (owner, 2026-11-15; one try each since 2026-11-27, x2 before), then 3.6-flash x2, one call after another, each retry on another key after an exponential wait (two tries each: owner, 2026-11-01), at 4096 thinking (`generate_read`) -- the code's defaults (`model_settings.STEPS`, no flash-lite: owner, 2026-10-31); the chain the jobs run is the one SAVED in Settings · Models, which since the owner's change adds 3.5-flash-lite x2 last and thinks at 8192 (R1, R2 and the news collation N3 alike; confirmed 2026-12-18), given the last 3 earlier reads so it can say what changed. `validate_read` refuses a reply quoting a number the facts lack, advice words, a chart with no facts, or an empty read (the ladder moves on); a chart with nothing to say is null and not shown. `market_read.json` (class 2, private data repo) keeps 10 reads per index (and per invested list, `list_read.py`), one per session, stamped `generated_at`. The list-vs-index text describes holdings, so nothing prints a ticker or a read's text (public logs). Written by `refresh_market_read.py` / `market-read.yml` **Dates and signs** (owner's review, 2026-11-22): a date's digits are no longer known numbers (every day 1-31 passed whenever any fact held a date with that day); a date written in the read must be one the facts hold; a rise ("+N", "up / rose N") against only-negative facts, or a written minus against only-positive ones, is refused. `list_read` uses the same check. |
| `list_read.py` | 322 | The News tab's **invested-list reads** (owner, 2026-10-31): for the Watchlist Breadth panels' default lists, India Invested and US Invested (`market_read.LIST_READ_KEYS`, each against its home index), what ALL the panel's charts say for the owner of the list -- its own breadth (`breadth_math` over its closes, the index's share beside it), 52-week highs vs lows, stocks 10-40% below their high, the equal-weight return against the index, the quarterly results medians (`quarterly_results.summarize`, with the index's median for the newest quarter) -- set in the market (the index's own read for that session is part of the prompt) and ending with 3-5 **key takeaways** for the investor. May name up to three holdings per point (leaders and laggards over a month and a quarter, what is below its 200-day average, what is within 5% of a 52-week low, the trend mix: `stock_callouts` from `data_snapshot.json`; today's figures only, so none on a backfilled session). Same discipline as `market_read.py` (facts in code, model words them, `validate_list_read` refuses an unknown number, advice words, a part with no facts, fewer than two takeaways) and the same hedged tone. Written by `refresh_market_read.py` right after the index reads, step `R2` in Settings · Models (by default 3.8-flash x1, then Gemini 4 Hydrogen x1 (owner, 2026-11-15; one try each since 2026-11-27, x2 before), then 3.6-flash x2, each try on another key; owner, 2026-10-31, two tries each since 2026-11-01; the saved chain adds 3.5-flash-lite x2 last at 8192 thinking, as R1's); stored under `market_read.json`'s `lists` and shown behind an (i) button per panel under the Watchlist Breadth pickers. The text names holdings, so it lives only in the private data repo, the research library behind the token-protected connector, and the app; nothing prints a name or a read's text |
| `model_settings.py` | 445 | Which models every AI step calls, how many times each, and at what thinking budget (owner, 2026-10-31): the sidebar's **Settings · Models** edits them, the scheduled jobs and the re-analyze buttons read them. `STEPS` names every place the codebase calls a model -- `N1` news search, `N2` news filter, `N3` news collation, `E1` / `E2` Expert Take search / write-up, `F1` / `F2` / `F3` Sentiment's two searches / reasoning, `R1` / `R2` market read of the indexes / of the invested lists -- each a chain of `{model, attempts, timeout}` (each model is tried `attempts` times, each retry on another key, before the next -- every call SEQUENTIAL, owner 2026-11-01: 3.8-flash, 3.6-flash and 3.5-flash-lite twice each wherever they sit in a chain, a model finished before the next starts (collation's alternating "pairs" shape and its second pass are gone), the wait before each retry exponential over the whole ladder, 2, 4, 8, 16, 30, 30... s (`llm_util.retry_wait`; `sequential_tiers` builds the rungs) -- and a call not answered within its `timeout` -- 200 s by default and at most, 10-200, owner 2026-11-01 -- is given up on and the ladder moves on: `llm_util.run_model_ladder` takes a rung's own timeout as a third field, and `generate_with_timeout` gives the SDK request the same timeout (`_with_request_timeout`), because the wrapper alone only abandoned a slow call and its request kept running until the client-wide backstop while the next try had started). `tiers(step, settings)` turns a chain into the rungs `llm_util.run_model_ladder` walks; with nothing saved they are exactly the ladders the pipelines built before (`checks/test_model_settings.py` S1 compares them with `llm_util`'s own builders), and the settings the old pickers wrote (`news_reasoning_model`, `expert_thinking_budget`, ...) still decide a step until it is saved. **Gemini 4 Hydrogen** (`HYDROGEN`, owner 2026-11-15) runs right after 3.8 Flash, twice, in every chain that has 3.8 (the defaults R1 / R2; the saved N3 chain too), at the step's own thinking budget, and is in the default repository. **Skip these models** (owner, 2026-11-07 as a 3.8 Flash checkbox; 2026-11-15 a pick-list of any models in the repository), the panel's first control: `tiers()` runs every chain without the models on the list (`effective_chain`; a chain made only of skipped models is kept), so a job makes no call to them and the waits start from the next model; the steps list names what each step skips; the saved chains are not edited, so taking a model off the list brings it back. It is stored INSIDE `ai_models` (`skip_models`, a list of full ids, not a step id; the old `skip_flash_38` switch is still read as 3.8 on the list and folded in on the next save), not as a settings key: a new key would mean editing `stock_data.DEFAULT_SETTINGS`, whose code fingerprint marks the stored snapshot out of date. A saved chain lives in `settings.json` under `ai_models` (and the model list under `ai_model_repository`), declared in `DEFAULT_SETTINGS` and not calculation settings (the `ai_` prefix). The News tab's and AI Analysis Controls' model pickers are gone: one panel, so no copy of a setting can save its stale value over another. A change applies from each job's next run. The Vercel functions import the pipelines, so it is in `scripts/vercel-ignore.sh`'s `WATCHED` **Search backups** (owner's review, 2026-11-22): a Gemini model in a search chain (N1, E1, F1, F2) gets the google_search tool plus a thinking budget (`search_config`; `search_budget` is a hand-saved step `budget`, else `SEARCH_THINKING_BUDGET` 512), Gemma the tool only, and its source label is its short name. **No backup is saved today** (2026-11-23): Gemma x3, `gemini-3.5-flash-lite` x1, Gemma x2 was tried for one night and the flash-lite search answered `429 RESOURCE_EXHAUSTED` (no quota id) on all 123 calls -- grounded search on flash-lite has no allowance on these keys -- so N1 / E1 / F1 are back to Gemma x6. A backup needs a model the keys may search with; test one with Settings · Models' Test before saving it. The defaults stay Gemma x3 (S1). A budget of 0 is sent as `thinking_budget=0` everywhere (it used to mean "model default" in the market reads and the panel's Test). |
| `market_api.py` | 461 | What the screener shares with other apps (the research library's Q&A, Claude chat): the metric catalog by group, the public part of a row (a whitelist: never notes, flags, Interested or custom columns; which tabs hold a ticker is published separately, by `publish_market.py watchlists`) and `compute_rows`, a live `fetch_snapshot` for any ticker. A request for the `trend` group always gets `stage` too (`COMPANION_GROUPS`: Claude chat asked for "technical data" and left Stage Analysis out). The `valuation` group carries `market_cap` (unit `money`: shares outstanding x the screener's own close, not Yahoo's `marketCap` at its live quote, which disagrees with Last Close) and `shares_outstanding`, stored on the row by `fetch_snapshot` and kept by `market_lookup.keep_previous` (the count, with the cap worked out again at today's close) -- the research library's Q&A works out upside and IRR at today's price from them. Not dashboard columns. Served live on Vercel through `market_lookup.py` **The Expert Take write-up's verdict is published as `write_up_verdict`, never `verdict`** (owner, 2026-12-18), with `verdict_note` when the live Expert Take differs (`market_api.expert_write_up`; a live lookup that refills the stored write-up recomputes the note): it is the verdict when the nightly job wrote it, and 8 of 146 published write-ups no longer matched the column. A pending placeholder publishes only its headline and date. (`vercel.json`, its own slim `api/requirements.txt`). **Vercel deploys only `main`, and only when a file the two functions need changed** (`vercel.json`'s `ignoreCommand`, which runs `scripts/vercel-ignore.sh`: another branch, or a push that touched only the dashboard, the jobs, docs or checks, is skipped): its Git integration used to deploy every commit on every branch -- 27 PRs in 11 days -- and each deployment keeps its own copy of the pandas/numpy/yfinance bundle, which took the free team to 75% of its 10 GB Function Storage (past 10 GB Vercel deletes unprotected old deployments by itself). The live data never goes through Vercel (it is committed to the data repo and written to the research library's database), so a skipped deployment holds nothing back. A module the functions newly import must be added to that script's `WATCHED` list: `checks/test_vercel_deploys.py` computes the import closure and fails when one is missing |
| `market_lists.py` | 392 | The screener's lists for Claude chat's connector (`api/mcp.py`'s `list_watchlists`, `get_watchlist`, `get_market_breadth`, `get_quarterly_results`, `get_market_read`, `get_price_history`), read from what `publish_market.py watchlists` stores: a tab as a table (a row per stock with the groups asked for, sortable, a summary of each return over the whole list), an index's or a tab's breadth day by day, an index's or a tab's quarterly results (the News tab's medians, YoY or QoQ; owner, 2026-10-30: medians only, not each company's figures), daily closes (a ticker not stored is fetched from Yahoo, its still-trading bar dropped), and the News tab's AI market reads (`get_market_read`, owner 2026-10-31: Nifty 500 and the S&P 500's latest read or the last few, the same text as the (i) boxes). Loose names (`find_watchlist`: "my India holdings"; an ambiguous one answers with the choices); a big reply is thinned to every Nth session |
| `market_lookup.py` | 687 | One lookup for every live caller: a company name or ticker -> a ticker (**a listing a watchlist holds wins** (owner, 2026-12-20; `_prefer_held`, `MarketDB.held_tickers` over `kg_watchlist_members`): a bare symbol, a name or a library decision that lands on SYMBOL.NS moves to SYMBOL.BO when only that is held -- the connector used to compute the NSE listing live with no Stage and Expert Take Pending while the BSE holding had both; a suffix typed is kept as typed; a suffix as typed, a bare six-digit BSE code, a known symbol, the research library's name decisions and listings by its `match_key`, the clearly closest listing, then Yahoo's symbol search) -> the stored row while fresh, else computed with the screener's saved settings and stored. **Yahoo prices BSE stocks as `SYMBOL.BO`, never the `<scrip code>.BO` the library's BSE listings carry**: `compute_priced` prices those under the symbol Yahoo's search gives for the ISIN (remembered in `kg_market_meta.yahoo_symbols`) and keeps the code as the row's key, and tries an NSE listing too new for the indicators on BSE. A stored row is recomputed after `STALE_HOURS` (20), or after an hour when its prices end before its exchange's last completed session (`last_completed_session`, `BEHIND_RECHECK_MINUTES`). A ticker whose Yahoo company details failed (named by its bare symbol) is computed once more after 5 s; what is still blank is filled from the stored row (`keep_previous`: the name and info fields only when the details failed, statement figures whenever blank, Stage fields whenever blank -- except in the screener publish for a ticker `stage_analysis.json` covers, where the upload is the source, blanks included: `keep_stage=False`, `stage_covered`; 2026-12-20, after the TheWrap export's first upload left the library an old S4 beside a Pending Expert Take, an "S2 Weeks" on 97 stocks outside Stage 2 and the old PEAD word "No"; `checks/test_stage_publish_122026.py`), in the live lookup and both publish modes. The library job uses it too. All database access goes through `MarketDB`, which checks replace with a fake |
| `market_http.py` | 65 | What the two Vercel functions share: the token check (bearer, `?token=`, or the `/mcp/<token>` path a Claude connector URL carries; fails closed -- no `MARKET_API_TOKEN`, no access), `api/mcp.py`'s batch cap (`MAX_BATCH`) and capturing Yahoo's printed and logged messages. `api/market.py` is REST for the transcription app; `api/mcp.py` is a stateless MCP server (JSON-RPC over POST) for Claude chat and Gemini's custom apps (Gemini checks a server with HEAD first, so HEAD answers 200; OPTIONS answers a CORS preflight) |
| `page_copy.py` | 171 | **The Scan matrix view** (owner, 2027-01-01): the copy of the owner's private claude.ai page that this app shows, for a computer that can't open Claude. After each refresh the page calls `api/mcp.py`'s `save_page_copy` (the connector's ONE write; every other tool is read-only) with its own source and its saved documents, gzipped; `save` keeps the newest copy in `kg_market_meta`'s `page_copy` row, replaced only by one that opens; `GET /api/market?page_copy=latest` hands it to the dashboard (`fetch`, with `MARKET_API_URL` / `MARKET_API_TOKEN`). In `app.py` the switch under the login (`view`, bound to `?view=`) draws it and `st.stop()`s BEFORE any data file is loaded; `main_tabs` is re-assigned there so the open tab survives. **The copy is code from the network**: `frame_html` nests it in a sandboxed frame without `allow-same-origin` (Streamlit's own iframe shares the app's origin, where the sign-in token is stored) under a policy that allows no connection, and a stand-in gives it its saved data in place of claude.ai's. A `#tab` link inside a srcdoc frame points at the APP's address, so the stand-in sets the hash itself. Nothing about the page (scans, labels, lists) is in this repo. Design: `docs/superpowers/specs/2026-12-31-scan-matrix-artifact-design.md`. `checks/test_page_copy_010127.py` |
| `glossary.py` | 599 | The glossary (`column_definitions`, each column's header tooltip) and the per-signal "why" text (`trend_tooltip`, `tech_uptrend_tooltip`, `ta_rules_tooltip`, `vol_trend_tooltip`). Pure functions, no Streamlit: `app.py` imports them, and `market_api` publishes the same words as metric definitions and its `explain` group, so the screen and the research library never explain a number differently |
| `refresh_schedule.py` | 58 | When the data is refreshed (the Cloudflare Worker's window, as one rule): the sidebar's stale-data warning counts only scheduled hours (`refresh_hours_since`). `checks/test_refresh_schedule.py` holds it to the breadth gate's real decisions |
| `quarterly_results.py` | 270 | The News tab's quarterly results rows: per calendar quarter (a period goes to its nearest quarter end, so an Indian Q2 FY27 is Sep '26), the MEDIAN company's revenue growth %, profit growth % (reported PAT), EPS growth % and OPM % (Operating Income / revenue, after depreciation), YoY by default or QoQ (`summarize`; owner, 2026-10-28: the median of the companies' own figures, all four shown, each hideable in the News tab's field picker). A loss or zero base is left out of that growth figure; a figure from fewer than `MIN_COMPANIES` (5) companies or under `MIN_SHARE` (30%) of those that reported the quarter is left out (a small list's medians came from 1-6 companies; one company's +435% stretched the axis to 400%), except that a company whose stored history spans the base quarter but lacks it -- a hole in Yahoo's data, most Indian companies' Sep '25 -- is left out of that 30% (owner, 2026-10-30: show the bar, marked; the row's `gap` counts them, and the bar is drawn light with the count in its hover); a diluted share count that moved more than `SHARE_JUMP` (1.5x) drops that EPS growth -- Yahoo leaves older EPS unadjusted for bonus issues and splits, so a 1:1 bonus read as EPS halving. `quarterly_results.json` (class 2, generated by `refresh_quarterly_results.py` / `quarterly-results.yml`) keeps three years of the quarters a fetch has returned (`merge`, `MAX_QUARTERS` 12; owner, 2026-10-29: Yahoo stored from now on, no SEC backfill) and keeps a company that leaves every index and watchlist (no longer fetched): Yahoo serves ~5 per company, so YoY fills in one quarter per results season up to two years of bars, the News tab's default "Quarters shown" (4/6/8). `is_due` decides who the daily job fetches. Stdlib only |
| `index_registry.py` | 67 | The indexes breadth is tracked for (Nifty 500, Nifty 50, Nifty Midcap 150, Nifty Smallcap 250, S&P 500, Nasdaq 100), in ONE list: each one's `market_breadth.json` key, label, Yahoo price ticker, exchange clock, aliases and NSE member list. The breadth job's legs, the performance job's benchmark series, the breadth workflow's verify step, the News tab's two index pickers, the research library's breadth series and Claude chat's index names all read it -- before 2026-10-28 that list was copied into six places. The keys `INDIA` and `US` predate it and mean Nifty 500 and S&P 500: never rename them (stored history and published series are keyed by them). The breadth job runs Nifty 500 before the three Nifty indexes inside it, and the S&P 500 before Nasdaq 100, and a later leg reuses closes already downloaded in that run (`_RUN_CACHE`), so the Nifty legs download nothing new. Stdlib only (the Vercel functions import it) |
| `price_gaps.py` | 297 | Back-adjusts an NSE/BSE stock's prices across a corporate-action gap Yahoo left unadjusted (owner, 2026-11-09): a one-day close move beyond 40% (`GAP_LOW` / `GAP_HIGH`; the exchanges' price bands cap a day at 20%) scales every earlier price by the gap's ratio, as TradingView does for a spin-off; a bad tick that reverses within `REVERSAL_BARS` sessions is left alone, and a US ticker always is (a biotech halves on a readout). Applied in `fetch_snapshot` (OHLC, Volume kept), `refresh_dashboard_perf.py`'s stored closes, `refresh_market_breadth.py`'s closes and `market_lists.yahoo_closes`. **Listed corrections** (owner, 2026-11-22): `price_adjustments.json` in the data repo -- `{"TICKER": [{"before": "YYYY-MM-DD", "factor": 0.714..., "note": ...}]}` -- scales every bar before a date for a break the 40% rule cannot see (a bonus is x5/7 for 2:5) and Yahoo left on two price scales; it applies only while the break is still in the data (the step across the date within 15% of `factor`), so it never applies twice and switches itself off once Yahoo repairs the history. **Suspects:** a one-session move beyond -25% / +34% in the last 60 sessions that nothing adjusted is counted and `refresh_data.py` prints the count as a `::warning::` (no names: public log). pandas only; the Vercel functions import it (they have no data files, so no listed corrections there) **Review fixes** (owner, 2026-11-22): a listed correction applies only while the step is within 15% of `factor` AND at least twice as far from 1 as from it (a factor near 1, a 1:10 bonus, kept applying after Yahoo repaired the history and faked a 9% step), and a factor within 15% of 1 is warned about (count only) at load; a listed correction scales the older Volume by 1/`factor` (old share units), an automatic gap leaves Volume alone; a bad tick's return bar is never paired again, so a real demerger right after one is still found. A gap on the last bar is adjusted at once, by design (comment in `gaps`). |
| `watchlist_moves.py` | 105 | The sidebar's **Move stocks between watchlists** grid (owner, 2026-11-20), the plan behind it: `plan_changes` turns the ticks (a row per stock, a column per REGISTERED watchlist -- never the combined tabs) into the lists to save, the stocks that move, the **orphans** (an existing stock ticked nowhere, which leaves the app: the dialog asks first) and the new stocks ticked nowhere (not added). A list keeps its order and a newly ticked stock goes to its end; a list nothing changed in, and any key outside the registry, passes through untouched. `row_order`: stocks added this session first, then India (`.NS`/`.BO`), then US, alphabetical. `clean_ticker` (the editor, the file upload and this grid) removes every space, line break and zero-width character INSIDE a ticker too (2026-12-18: a pasted cell saved one with a line break before `.NS`; Yahoo still priced it, but the Stage upload never matched it and the research library held the stock twice). Stdlib only, and its own module for the reason `watchlist_labels.py` is: an edit in `stock_data.py` marks the data snapshot stale |
| `market_scope.py` | 78 | The AI workflows' `markets` input as watchlist POSITIONS (owner's review, 2026-11-22): GitHub prints a step's env in this public repo's log before `log_redact.py` sees any output, so the app sends 1-based positions in `markets.json` order (`encode`, `"2,5"`), never names; `refresh_data`, `refresh_expert_views`, `refresh_fundamentals` and `news_check` map them back (`only_markets`) and still accept key names (an older app, a run by hand). Junk or out-of-range entries are ignored with a count-only warning; a scope that matched nothing stays a scope (`NO_MATCH`), never every watchlist. Stdlib only |
| `news_confirm.py` | 244 | **The second question** (owner, 2026-12-27), asked about one news item at a time before it counts in Sentiment. The searches ask for a window's news with exact dates, and the small search model fits an older story to the window (an August order dated last week; one plan stored under three dates in six weeks), calls a raised price target an upgrade and a website author a broker: 8 of 163 labels were wrong for one that day. `check_events` (news, the `E1` chain): when was this FIRST announced, and is it what it is called? The first date replaces the given one (kept as `said_date`; never a later date), so an old story ends by the ordinary 14-day rule. `check_analyst` (brokers, the `F2` chain): did that firm change its OWN rating, when, and is it a broker? The newest real change among the firms the coverage names counts, inside the view's own search window, else none. The question never shows the date the item was given (`without_dates`) nor the window: with either, the model fits the answer again. Outcome on the item: `check` / `analyst_check` = `confirmed` (counts), `wrong`, `unclear` (do not); absent = nobody answered yet, not counted. A reply with no recorded search is the model's memory and a failed try. Asked inside `generate_expert_view` / `generate_fundamental_view` (so Re-analyze asks too) and again for anything still open by `sweep`, the last step of both jobs: up to three passes (`SWEEP_PASSES`; on a day Google's search model turned down 97% of the calls one pass got 5 of 18 answers), on the run's own `FailureFuse`. The write-up's text was written before the answer and may still tell an old story as new, which is why the hover and Claude chat get `not_counted`. To ask again about stored items only, dispatch either AI workflow with a `missed_since` before every stored `as_of`: no stock is analysed, only the closing pass runs. `checks/test_news_confirm_122726.py` |
| `conviction.py` | 209 | **Conviction** (owner, 2026-11-29): High / Medium / Low beside Expert Take, never changing its verdict (Expert Take says when, Conviction how much: an Accumulate with High Conviction is a Stage 2 stock the business and the scans back too, "Accumulate · Wait for retracement" with High a leader stretched above its 10W EMA). Sentiment Positive +1 / Negative -1; for a stock the Stage export scanned, the owner's **strength** scans 3-5 +1, 6+ +2; for one with no scans (the US), or before any strength scan is chosen, weekly RS > 0 within 10% of the 52-week high +1, RS > 10 within 5% +2; and for every stock a **weak price** -1 (weekly RS below -10 and more than 25% under the 52-week high; owner, 2026-12-26 -- weak price could never subtract, so a stock 45% under its high read High on its scans; a Positive one comes to Medium on purpose, Expert Take handles the timing) (`conviction_for_row`; on 2026-11-29 India stocks with 6+ scans had a median weekly RS of +14 and sat 8.5% under the high, 94% in S2, none on Caution). +2 High, -1 Low. The **scan groups** (`strength`, `flow_buy`, `bearish`, `growth`, and since 2026-12-27 `rating_up` / `rating_down`) are the owner's, in `settings.json` `scan_groups`, set in Settings' Scan groups panel (`normalize_groups`: one group per scan, case-insensitive); **no scan name is in the code** (public repo; the names come from the export), so every group starts empty. `flow_buy` (+1) and `bearish` (-1) count in Sentiment (`fundamentals_eval._scan_signals`), not here; the owner uses them only for scans about who owns or trades the shares (institutional or FII/DII buying and insider buying +1, insider selling -1; shown as "Ownership buying / selling"), with price-and-volume screens in Strength. **The two ownership groups, and the two credit-rating ones, also read the export's Wrap scans and further screens** (`WRAP_GROUPS`, `scans_in_group`; owner, 2026-12-26: funds and promoters buying), whichever column a scan sits in, still one point at most; Strength and growth read the StockScans list only (the 3 and 6 were set for it, and the Wrap scans hold warnings). `group_options` is what Settings offers each group; a saved name is always offered spelled as saved, because Streamlit raises on a default that is not an option and Settings would not open (2026-12-27: a change of capitals in the export's Wrap scan list could do it). The hover ends with the export's warnings and the surveillance list, `FYI, not counted`. **Strength Scans** (`strength_scans`, `stage_analysis.DERIVED_KEYS`: in `COLUMN_DEFS` right after Scan Count, not in `ROW_FIELDS`) is the count Conviction uses -- `strength_scan_count`, blank when not scanned or no strength group is set -- and carries the colour bands that were Scan Count's (Scan Count is the export's plain total since); the Scans hover lists names by group (`grouped_scans`), "Not counted" last; a saved layout gets the column once after Scan Count (`strength_scans_added`). Attached by `stock_data.apply_view_fields_to_rows` after Sentiment (`conviction`, `conviction_detail`), recomputed by `publish_market.screener_records`, published in `market_api`'s `trend` group; a saved layout gets the column once after Expert Take (`conviction_added`). Conviction and the current Stage (S1-S4) are columns in the Filters panel's menu (`quick_filters.py`, below). Its hover (`conviction_hover`) lists each part with its points and, under the Sentiment line, Sentiment's own drivers and total; Expert Take's hover names Conviction in its "Context, not counted" line (after Sentiment), never in the verdict. Stdlib only, its own module because an edit in `stock_data.py` marks the snapshot stale. `checks/test_conviction_112926.py` |
| `quick_filters.py` | 253 | **The Filters panel** (owner, 2026-12-04): nothing is listed up front -- pick ONE column, then its value. A column with a fixed value set (Trend, Expert Take, Conviction, Sentiment...) takes several values (any of); a number column an operator (`>`, `>=`, `<`, `<=`, `==`) and one number (`5%`, `1,000,000`, `10L`, `2Cr` are read, `filters.parse_number_text`); the six moving averages are offered as "Price vs ..." Above / Below (Above = close at or over it); Stage is offered as S1-S4 (`stage_analysis.stage_code`; a stock with no Stage, or Unknown, never matches). An added filter is a small spec (kind, metric, label, value, a stable `id`, and a `join`) kept in `session_state["qf_specs_<market>"]` per tab (not saved: a reload clears them). **Joins** (owner, 2026-12-04): a spec after the first is ANDed to the one above by default or switched to OR; a run of ORs is a group, groups are ANDed (`groups`, `passes_all`; `normalize_joins` after every add / remove so the first spec always reads AND): `Stage is S2 AND (RSI-D > 60 OR RS-W > 10)`. **The box stays open**: the expander's title is constant "Filters" -- a changing title ("Filters (2 active)") made Streamlit rebuild the expander and collapse it on every add -- and the count and `describe_all` summary sit in a caption BELOW it (above would move the expander). One line each: a listed row is join | text | remove, the add row column | operator | value | Add with collapsed labels; rows are keyed by the spec `id`, never the position. Add and Save as scan are `on_click` callbacks (`_qf_add_click`, `_qf_save_scan_click`) so the picker / name box are reset before they are drawn again (popping a widget's key after it was drawn left the browser showing the old value). **Save as scan**: `scan_rule` turns the specs into an Alert Rule set to Scan only (`schedule.type == "none"`, never sends), scope = the tab (ALL on a combined tab), conditions from `to_conditions` (an OR run is one `{"type": "any"}` item, Stage a `{"type": "stage"}` item), so `filters.passes_filter_chain` on the saved rule selects exactly what the panel did; a blank or already-used name is refused. Evaluation goes through `filters.passes_filter` / `_passes_item`, so a panel filter and a custom filter or alert rule on the same column cannot disagree; a missing value fails. The old always-visible EMA / RSI / RS / Trend / Vol Trend / Expert Take / Tech Uptrend controls are gone (each is a column in the menu); the saved custom-filter builder stays under "Advanced filters" (metric vs metric, AND/OR) and the saved-scans multiselect below it. Stdlib only. `checks/test_filter_picker_120426.py`, `checks/test_filter_groups_120426.py` |
| `column_layout.py` | 77 | **The owner's column layout** (2026-12-20): `RECOMMENDED_LABELS` is the agreed order -- the verdict (Expert Take, Conviction, Sentiment, TA Rules), Stage Analysis (Stage, Stage Mom, S2 Status, CE, PEAD, Stage Vol, Wrap RS Band), the price today, results and management, scans, analyst targets, technicals, performance, fundamentals, the rest of TheWrap, reference columns last; `REPEAT_HIDDEN_LABELS` (= `stage_analysis.DEFAULT_HIDDEN_LABELS`) the five hidden because another column shows them (the two list counts: the list cell shows `+N`; Stage Weeks / S2 Weeks / S2 Start: the Stage cell and its hover). `reorder` is applied ONCE to the saved layout, last of the one-time placements (`layout_121926_applied` in `column_prefs.json`), so a column moved or hidden afterwards stays put; a fresh layout gets it on its first render. Labels, not keys (two are custom columns with per-install ids); a label the install lacks is skipped, every other column the layout showed is kept after the agreed ones. `checks/test_column_layout_122026.py` |
| `watchlist_labels.py` | 46 | Tab labels a watchlist may not take. Kept out of `stock_data.py`, whose code fingerprint (comments and docstrings excluded) marks the snapshot stale on any code edit |

`refresh_*.py` and `*_check.py` are thin entry points that exist only to be run by GitHub
Actions. They contain no logic worth duplicating — they call into the modules above.

`filters.py` being shared is load-bearing: a rule must evaluate identically in the UI
preview and in the nightly Discord job. Don't fork that logic.

`llm_util.py` being shared is load-bearing too: `news_summary.py`, `expert_views.py` and
`fundamentals_eval.py` each used to carry their own copy of the timeout wrapper and retry
logic, and the copies drifted (only one pipeline ever gained a same-model retry before
falling back). Add a new AI pipeline stage on top of `run_model_ladder`/`standard_tiers`,
not a fourth copy.

---

## JSON files are the database

There is no DB. Everything is JSON, and **none of it is committed to this repo**. This code
repo is public (free Actions minutes), so the data lives in the private repo
`github_sync.DATA_REPO_DEFAULT`. The code repo ignores root `*.json`.
- At runtime the files still sit in the app folder, so every `*_FILE` path is unchanged.
- A running app re-pulls data files every 5 minutes (`pull_generated_files`). Generated
  files never go backwards in time. User config is only overwritten while the local copy
  is still byte-identical to the last pull or push. Data commits don't redeploy the app,
  so without this a running container would keep stale config and push it back.
- The app downloads missing files at startup with `bootstrap_data_files`, and reads and
  writes through `get_data_repo_config` (`DATA_REPO_TOKEN`). `get_github_config`
  (`GITHUB_TOKEN`) is only for dispatching workflows. Never use it for data: that would
  push holdings back into the public repo.
- Workflows use `.github/actions/load-data` (checks the data repo out into `data/` and
  copies its JSON in) and `.github/actions/commit-data` (copies named outputs back and
  pushes them).

The files fall into **three classes that must not be conflated**:

**1. User config** — edited in the UI, pushed to the data repo by `github_sync.push_all_config`.
**Every edit is pushed automatically** at the end of the run that made it: the last block
of `app.py` pushes whatever `github_sync.unpushed_config_files()` reports (local bytes no
longer match the blob this container last pulled or pushed) as one commit, and retries a
failed push on the next run. A file with no pull/push record is never auto-pushed -- a
stale copy must not overwrite the repo. The "Push to GitHub" button is the manual fallback.
**A push never overwrites a newer copy** (owner, 2026-11-09): when the data repo's copy of a config
file moved since this container last pulled or pushed it (a commit made by hand, another app instance),
`push_all_config` merges three ways (`json_merge.merge`: the last-synced copy, the app's, the data
repo's) instead of pushing the local copy whole, which used to undo that commit silently. Different
items keep both sides' edits; the same item changed on both sides keeps the app's (owner's choice); the
merged file is written back locally and the sidebar says so for 10 minutes (`recent_merge_note`). An
older copy it cannot read blocks the push (retried next run). A commit landing mid-push is retried on
the new tip, up to 3 times.
The authoritative list is `SYNCABLE_FILES` in `github_sync.py`:
`watchlist.json`, `markets.json`, `interested.json`, `custom_filters.json`,
`settings.json`, `alerts_config.json`, `column_prefs.json`, `custom_columns.json`,
`ticker_notes.json`, `stage_analysis.json`, `expert_views.json`, `fundamentals.json`,
`ticker_index.json`, `data_snapshot.json`, `watchlist_groups.json`.

Three of those are also class 2 (`WORKFLOW_GENERATED_FILES`), and the app must never push
them wholesale from its own disk. The container's copy can be older than a workflow
commit, and a whole-file push reverts it. Instead:
- The "Push to GitHub" button skips them. It includes `data_snapshot.json` only when the
  local `generated_at` is newer than GitHub's.
- Dashboard AI actions push only the tickers they changed, via
  `push_json_entry_changes` (it reads the file from `main` and edits only those keys).

**2. Generated data** — written by workflows and committed to the data repo, not by hand:
`data_snapshot.json` (prices + indicators), `expert_views.json`, `fundamentals.json`,
`news_summary.json`, `market_breadth.json`, `dashboard_perf.json`, `quarterly_results.json`, `market_read.json`, and the two alert state
files `alert_state.json` (daily edge-trigger dedup) and `weekly_wrapup_state.json`. Both
state files are committed rather than cached: losing `alert_state.json` used to re-fire every
currently-true alert at once. `alert_check.py` now seeds a missing file without sending.

**3. Local only** — gitignored, never pushed: `auth_config.json`, `discord_config.json`.

Why it's built this way: on Streamlit Community Cloud the filesystem is ephemeral, so a
config edited in the UI only survives if it's committed to the data repo. Hence
`push_all_config`, which writes **one atomic commit**. That used to be about racing the
auto-redeploy a code-repo commit triggers; data commits no longer redeploy anything, but a
multi-file change still must not be half-applied.

---

## Execution model

`app.py` is one long script, re-executed top to bottom on every interaction. Module-level
spine, in order:

1. Auth gate.
2. **Data load** — `data_snapshot.json` if fresh, else a live `fetch_all_markets`.
   Produces `per_market = {market_key: [row dicts]}`.
3. **Enrichment loop** over `per_market` — custom columns, notes/flags, then
   `interested`, `sentiment`, `expert_take` / `expert_action` attached to every row.
4. **`st.tabs(...)`** with `key="main_tabs"`.
5. **Sidebar** — column picker, sort control, category order, glossary, custom columns,
   ticker notes.
6. **Tab bodies** — combined tabs, then market tabs, then News, then Alert Rules.
   Note this is *execution* order and deliberately does **not** match display order
   (watchlists first, roll-ups after). Content lands in whichever container `with <tab>:`
   names, so the two are independent — the tab strip's order is set solely by the list
   passed to `st.tabs`.

Two things you cannot guess and will get wrong:

- **Every tab body executes on every run**, not just the visible one -- except News, which
  is gated on `tab_news.open` because nothing else reads it. Anything expensive
  in a tab body costs you 11× (7 watchlists + 2 combined tabs + News + Alert Rules —
  recount against `markets.json` and the `st.tabs(...)` call in `app.py` if that drifts).
  **A tab not on screen** (phone and, since 2026-11-22, desktop: `tab.open` from the keyed
  `st.tabs(..., on_change="rerun")`) skips its table, AI-review box and Expert Views cards
  (`render_market_tab(..., hidden=True)`), and the Expert Views expander builds its cards
  only while open. On a phone that took the first load from ~5.4 MB to ~0.4 MB of HTML;
  on desktop a click went from 5.5 MB / 1.7 s to 0.45 MB / 0.6 s (7 x 40 synthetic
  tickers; tab switching checked in a real browser). The tab's widgets still run, and the
  keys of the skipped ones are re-assigned so they survive. `checks/test_phone_render.py`
  renders both. **AppTest does not send the tab strip's selection back**: a check must
  set `session_state["main_tabs"]` on every run that needs a tab other than the first.
- **Each tab body, the dashboard controls and each sidebar panel run inside `_Contained`**
  (owner's review, 2026-11-22): a raise shows an error with its traceback in place, and the
  later tabs, Alert Rules and the end-of-run config push still run -- one row missing a field
  used to stop every tab and the push. Only `Exception` is caught (`st.rerun` / `st.stop` are
  BaseException). Wrap a new tab body or panel the same way.
- **`st.tabs` is instantiated early on purpose.** A keyed widget's `session_state` only
  survives a rerun if the widget was re-instantiated on the run before it — so any widget
  that calls `st.rerun()` *before* `st.tabs` would orphan the tab selection and bounce you
  back to the first tab. Don't move it down.

Tabs are registry-driven (`markets.json`), currently 7 watchlists shown in that file's key
order — reorder the tabs by reordering the JSON, not by hardcoding a list — followed by two
**combined tabs** (`all_invested`, `all_watchlist`) whose membership lives in
`watchlist_groups.json`.
Combined tabs use synthetic market keys for widget namespacing and reuse their members'
row dicts.

---

## The row-dict contract

**Most bugs in this repo have come from getting this wrong.** A "row" is a plain dict per
ticker, and *when* a field lands on it decides what you can do with it.

| Stage | Fields | Usable for |
|---|---|---|
| From the snapshot | prices, all indicators, `index_name`, `company_name`, `data_end`, `reported_qtr`, valuation metrics (`trailing_pe`, `roce`, …), `trend`, `volume_trend`, `tech_uptrend`, `flag`, `note` | filter, sort, display |
| Attached in the enrichment loop (module level, before tabs **and** before the sidebar) | custom columns, notes/flags, `interested`, `sentiment`, `expert_take` / `expert_action` (live, from the columns), the Stage Analysis fields (`stage`, `stage_mom`, `cheat_entry`, `pead`, ...; from `stage_analysis.json`) | filter, sort, display |
| Built inside `render_market_tab`, **after** filtering | `matched_alerts`, the `fundamentals` display cell, `tech_uptrend_label` | display only |

**The rule: if you want a field filterable or sortable, attach it in the enrichment loop.**
Not in the render path.

(`flag` and `note` appear in both of the first two rows on purpose: they get persisted
into the snapshot, but are also re-applied live every run so a note or flag you just saved
shows up immediately instead of waiting for the next refresh.)

Both `Sentiment` and `Tech Uptrend` were once display-only for exactly this reason. The fix
in each case was to attach the raw value up front and keep the fancy HTML cell separate —
note that the sortable field (`sentiment`, `tech_uptrend`) and the column key
(`fundamentals`, `tech_uptrend_label`) are deliberately different, bridged by
`_sort_label_to_field`.

---

## If you add a column, touch all of these

Skipping any of these is silent — the column renders fine and simply isn't available
somewhere. 14 columns were unfilterable for months this way.
The reverse gap is now caught: `checks/test_review_091926.py` (T5) fails when a
filterable metric has no `build_column_defs` entry. Two alertable metrics, one of
them driving a live nightly rule, had no column until 2026-09-22.

1. **`build_column_defs`** (`app.py`) — registers the column and its label.
2. **`get_filterable_metrics`** (`stock_data.py`) — makes it usable in custom filters and
   alert rules. Labels must match `build_column_defs` **character for character**; the
   glossary and condition-builder captions resolve through them.
3. **`CATEGORICAL_METRICS`** (`filters.py`) — only if it has a fixed value set. This also
   makes it rank-sortable (below) and gives it a dropdown instead of a typed value.
   **`TEXT_METRICS`** (same file) — if its value is a string. That keeps it out of the
   Metric B picker. If you miss it the column is still offered as Metric B but never
   matches; the engine fails closed, it doesn't crash.
4. **`_sort_label_to_field`** (`app.py`) — only when the sortable field differs from the
   column key.
5. **`column_definitions`** (`glossary.py`) — the glossary entry and header tooltip. It is also the definition the research library's Q&A and Claude chat get for the metric (`market_api.catalog`); a column they should see needs a `market_api.METRIC_GROUPS` entry too.
6. **`SYNCABLE_FILES`** (`github_sync.py`) — only if it introduces a new JSON file, and see
   the atomic-push trap below.

Deliberately *not* filterable: `matched_alerts`, which is derived from rules evaluated
against already-filtered rows, so filtering on it would be circular.

---

## Sorting

Per-watchlist, up to 6 levels, stored in `column_prefs.json` as
`sort_by_<market>_<n>` / `sort_dir_<market>_<n>`. Direction is **always** stored as the
canonical `↑`/`↓`; the friendlier labels (`A-Z`, `Old→New`, `Top→Bottom`) are display-only
via `format_func`, so saved prefs never need migrating.

Categorical columns sort by a **rank order**, not alphabetically — alphabetical is
meaningless for these (Trend would run Downtrend, Strong Downtrend, Strong Uptrend,
Uptrend). Defaults come from `CATEGORICAL_METRICS`' declaration order, overridden by
`CATEGORY_ORDER_DEFAULTS` where that order isn't quality-ranked, and by the user's dragged
order in the sidebar. Every categorical is declared **best-first**, so `Top→Bottom` means
the same thing on every column — preserve that when adding one.

---

## Traps

Each of these has actually bitten this codebase.

- **A name used but never imported crashes only when that line runs.** `app.py` used
  `save_fundamentals` without importing it, so every re-analyze button raised NameError
  after the model calls finished, and no check noticed because none clicks a button that
  calls Gemini. `checks/test_review_091926.py` (T0) now runs pyflakes over every module
  and fails on any undefined name.
- **A deploy can leave an OLD module in memory under a NEW `app.py`.** Streamlit re-reads the
  script every run but keeps imported modules in `sys.modules`: after the 2026-10-28 deploy
  the app ran the new `app.py` with the old `breadth_charts` (no `style_results`) and the
  News tab raised AttributeError until a reboot. `_drop_stale_local_modules` (top of
  `app.py`, before any local import) drops EVERY module of this folder once any of their
  files changed on disk, so the imports reload them all in order (`checks/test_results_render.py`
  R9). Keep local imports below it.
- **Every data-load path must set `as_of`, `per_market` and `using_snapshot`.** The no-snapshot branch left
  `as_of` unset, so the sidebar caption raised NameError right after the "No data snapshot found" warning and
  every tab was lost (fixed 2026-11-29: `as_of = None`, caption "no data yet"; `checks/test_no_snapshot_112926.py`).
- **Nothing in `app.py` may load a data file before the `bootstrap_data_files` block.**
  The loaders create an empty default for a missing file. On a fresh container, the next
  save would then push those blanks over the real data. The block stops the app instead.
- **This repo and its Actions logs are public.**
  - A new workflow step that runs Python must use `shell: bash` and pipe through
    `2>&1 | python -u log_redact.py`, which masks tickers, company names and watchlist
    names.
  - A script that lists members of a *public* index prints counts, not symbols. Masking
    only the held symbols among them would reveal which are held.
  - Don't put real tickers in comments, docs or commit messages; use neutral examples.

- **Yahoo publishes some days' daily bars hours late.** On 2026-10-22 most NSE/BSE
  stocks' 22 Oct row held only Volume until the next morning, while the quote and the
  5-minute bars had the session; every consumer drops a row without a close, so the
  dashboard, the alerts and the research library all read 21 Oct.
  `fill_unpublished_daily_bars` (in `fetch_snapshot`, after `drop_forming_daily_bars`)
  rebuilds such a trailing bar from the 5-minute bars once its session has settled, and
  `official_close` takes its close from the quote (NSE/BSE's official close is a half-hour
  average, not the last trade). Anything else -- no bars, a failed download, a blank older
  than `UNPUBLISHED_BAR_MAX_DAYS` -- leaves the row as it was.
- **Yahoo's quarterly statements have holes.** On 2026-11-09 most Indian companies had no Sep '25
  quarter, and Qtr EPS Growth % took "a year ago" as the 5th column Yahoo returned -- Jun '25, so 35 of
  118 rows showed a 15-month change as a year's. `stock_data.quarterly_eps_growth` finds the year-ago
  quarter by date (`quarterly_results.quarter_end` / `shift`, the quarterly charts' rule); without a
  comparable one (missing, or a share count that moved more than 1.5x: an unadjusted bonus) Qtr Profit
  Growth % stands in, marked `qtr_eps_growth_basis: "profit"` (owner's choice), published to the research
  library and Claude chat. `eps_history_loaded` on the row stops `market_lookup.keep_previous` refilling an
  honest blank from the stored row. Never index a statement by position.
- **Yahoo can leave a bonus or split half-adjusted.** On 2026-11-22 a watchlist stock's 2:5 bonus (record date 2026-11-02) left every bar before 2026-10-21 on the old price scale and the later ones on the new: its 52-week high read -38% (really about -13%), its 52-week low +59% (about +122%), its weekly averages sat above the price, and Trend / TA Rules / Expert Take read Downtrend / Exit / Caution. A x5/7 step is far inside `price_gaps`' 40% rule, so it is listed by hand in the data repo's `price_adjustments.json` (see the module map); the daily refresh warns when a one-session move of that size shows up. An older-scale high, low or average is the symptom to look for.
- **Yahoo does not adjust an Indian stock's history for a demerger.** On a scheme's record date
  (2026-10-08) a watchlist stock's close went from 454.55 to 41.4 overnight -- the value moved to
  the new company -- and the unadjusted history kept its 40-week EMA at 242.5 against a price near
  70: Trend Downtrend, TA Rules Exit, Expert Take Caution, while the uploaded Stage (from
  adjusted charts) read S2 Strong. `price_gaps.py` now back-adjusts any NSE/BSE gap beyond 40% wherever
  prices are downloaded; splits and bonuses Yahoo already adjusts, so they never reach it.
- **A corrupt user-data file is loud, not empty.** `stock_data.read_json_strict` raises
  `DataFileError` for `watchlist.json`, `markets.json`, `settings.json`, `interested.json`,
  `watchlist_groups.json`, `ticker_index.json`, `alerts_config.json`, `custom_filters.json`,
  `custom_columns.json`, `ticker_notes.json`, `stage_analysis.json` -- an empty default is indistinguishable from
  real emptiness, and the next save (or "Push to GitHub") would write it over the data repo.
  `app.py` reads them all once in a preflight block and stops with the filename. Regenerable
  state (`alert_state.json`, `weekly_wrapup_state.json`) is the opposite: it falls back to
  empty on purpose. **Every writer must go through `atomic_write_json`** -- a torn file is
  what a crash mid-write leaves behind.
- **`passes_filter` fails closed, it never raises.** A numeric metric against a typed value that is not a number
  is False (2026-11-22; it used to compare strings). A condition missing `metric_a` /
  `operator` / `compare_type`, or carrying an operator this engine does not implement,
  returns False. There is no `try` above it (`passes_filter_chain`, `compute_rule_truth`,
  `evaluate_and_fire`), so a raise there takes down every tab AND the nightly job. Note
  `"in"` is implemented inline and is NOT a key in `OPERATORS` -- check against
  `VALID_OPERATORS`, or you silently reject every categorical condition.
- **A job that JUDGES prices needs the whole universe.** `fetch_all_markets` drops a
  benchmark group whose fetch raised (it reports them via `skipped_groups=`) and any ticker
  that came back empty. `refresh_data.py` absorbs that with `reject_stale_rows` /
  `fill_snapshot_gaps`; `alert_check.py` and `weekly_wrapup_check.py` cannot, so they fail
  the run (`MAX_MISSING_FRACTION`) and let the slot gate retry the slot. A handful of
  individual misses only warns -- failing on those would let one delisted ticker block
  alerts every slot forever.
- **A changing expander title rebuilds the expander and collapses it.** The Filters box was titled "Filters (N active)"; every add or remove changed the title, Streamlit treated it as a new element and the box closed (owner, 2026-12-04). Keep a title constant and put a changing count in a caption BELOW it. The same goes for a widget whose state you reset: do it in an `on_click` callback (set the value, as `_qf_save_scan_click` sets the name box to ""), because popping the key after the widget was drawn leaves the browser showing the old value (AppTest does not show this; check in a real browser).
- **Streamlit strips `<style>` and `<script>` from markdown**, even with
  `unsafe_allow_html=True`. Inline `style="..."` *attributes* survive. That's why all
  sticky-table CSS is regex-injected onto each tag in `sticky_header_html` (`app.py`).
  A `<style>` block will silently do nothing.
- **`push_all_config` is atomic and fails the entire push if any `SYNCABLE_FILES` entry is
  missing on disk.** A new config file must be created eagerly on first render, never
  lazily on first write.
- **`load_*()` helpers are uncached file reads.** `load_expert_views()` was once called
  once per row inside the filter loop — an 89 KB parse ~760 times per render. Hoist them.
- **`session_state` is seeded only when a widget key is absent.** Any code that rewrites
  prefs behind a live widget must `pop` that widget's keys, or the widget re-renders its
  old value and writes it straight back over your change. This is why the copy-sort
  feature pops `sort_field_*`/`sort_dir_*`. **The same goes for one setting rendered by
  several widgets** -- the two "Show fundamental columns" boxes, and the AI model and
  budget pickers that were drawn on every market tab (gone 2026-10-31: the models are edited in the sidebar's
  Settings · Models): each copy saved its stale value back, so none
  of them stuck until 2026-10-03. Save such a setting the way `_set_show_fundamentals` does,
  dropping every copy's state before rerunning (Ticker Notes' Save / Clear pop theirs too).
  The sort control writes prefs only when the user changed a widget (`_seed_*`): a saved
  label that is not an option right now (its column hidden or renamed) is kept, and a first
  visit writes nothing; the News scope likewise (2026-11-22: each used to be overwritten or
  committed without a click).
- **A message shown before `st.rerun()` is lost.** Queue it (`_queue_flash`) and show it
  after the rerun (`_show_flash`), as `_mv_flash` does; never `st.success` + `time.sleep` +
  `st.rerun()` (a ticker dropped for having no price data vanished silently, 2026-11-22).
- **The app never prunes `expert_views.json`.** A render-time cleanup deleted, and pushed the
  deletion of, every view not in the container's own `watchlist.json` -- a stock added on
  another device lost its view while this copy's list was behind (removed 2026-11-22). Only
  `refresh_expert_views._prune_orphans` prunes, nightly. Delete rule asks for a confirmation
  and names the rules and filters that use the rule.
- **Widget keys must be namespaced per market** (`f"...{market}..."`), and per section
  where a control appears twice. A duplicate key raises and takes down the whole app.
- **Combined tabs must de-duplicate by ticker.** They concatenate member watchlists, and a
  ticker in two of them rendered twice — colliding on a per-ticker widget key and killing
  every tab, not just that one.
- **A `workflow_dispatch` input must be on `main` before it can be dispatched.** GitHub
  reads the input definition from the branch, so dispatching before pushing fails with
  "unexpected input".
- **Expert Take must never see its own previous verdict.** Since 2026-10-04 the columns
  decide the verdict, so this now guards the write-up and the news step. It used to, twice over: the
  prompt showed the row's flag as a "user flag" while the flag was an auto-vote that counted
  the last verdict, and it listed alert rules that fire on that flag. Now Flag is set only by
  hand, the prompt shows a flag only when `flag_reason == MANUAL_FLAG_REASON`, and
  `alerts.PRIOR_VERDICT_METRICS` keeps rules on `expert_take`/`expert_action`/`expert_news_backed` out of
  it. A new field derived from the verdict belongs in that set. The same goes for its news step's own findings (2026-11-29): Sentiment counts the stored `news_risk` / `news_upside` +/-1, so the write-up's prompt takes Sentiment WITHOUT them (`expert_views._row_sentiment`) and Conviction worked out from that label (`_row_for_write_up`).
- **Post to Discord only through `alerts.send_discord_batch`.** It appends the disclaimer
  footer (`with_disclaimer`) to every batch; a direct webhook post would skip it. Its `failed=` list
  names the messages that did not arrive: `alert_check.py` rolls back only the rules whose own message
  failed (`evaluate_and_fire(..., message_rules=)`), so a partly failed send no longer re-announces the
  alerts that did get through (owner, 2026-11-16).
- **A stored close can be on an older price scale than a fresh download.** `refresh_dashboard_perf.py`
  carries a recent stored close into a day Yahoo blanked (`keep_recent_closes`); when this run
  back-adjusted the series across a demerger gap, a close stored before the gap existed is still on the
  old scale. `rescale_carried` puts it on the new one (`GAPS_FOUND`, the gaps `_download_series` adjusted);
  with no gap it changes nothing.
- **Yahoo's growth off a near-zero base is not a reading.** Sentiment's Yahoo fallback
  (`fundamentals_eval._yahoo_results_yoy`) holds its figures to `_PROFIT_YOY_RANGE`, as `_parse_pct` holds
  the model's: three stored views carried profit growth beyond it on 2026-11-15 (one +12,825%), and with
  no forward signal that figure decides the label alone.
- **The "Move stocks" grid is a dialog on purpose, and saves once.** `move_stocks_dialog` (`app.py`, sidebar button) is a
  `st.dialog`, so a tick reruns the dialog alone -- not the eleven tabs behind it -- and nothing is written until
  **Save all changes** (`_apply_membership_changes`: one `save_watchlists`, the snapshot rows of each changed list, one push).
  The ticks live in `session_state` (`mv_ticks`); the editor's key carries a per-visit number and the filter text, so
  adding a stock or filtering rebuilds the grid from `mv_ticks` instead of losing ticks, and a new visit never inherits
  an old one's. Snapshot rows are looked up in a pool that keeps every row (a stock moved out of the first changed list
  would otherwise lose its row before the second asked for it, and be fetched from Yahoo again). AppTest cannot rerun a
  fragment, so `checks/test_move_stocks_112026.py` opens the dialog with the ticks injected as the editor's state and
  runs the save by executing `app.py` as the script; the clicks themselves were checked in a real browser.
- **Don't rename the watchlist keys.** `us_invested` / `india_invested` / `all_invested`
  are registry keys and group keys, unrelated to the `interested` flag.

---

## GitHub Actions

| Workflow | Runs | Commits (to the data repo) | Slot (ET) | Stale after |
|---|---|---|---|---|
| `data-refresh.yml` | `refresh_data.py`, then `publish_market.py screener` and (first run each hour) `publish_market.py library --min-gap 50` | `data_snapshot.json` | the Worker's dispatches every 30 min inside Sun 22:00 - Fri 17:00 ET, not 17:30-21:30 (ungated; the only trigger: GitHub's gated */15 fallback cron of 2026-10-28 was removed 2026-11-02) | n/a |
| `news-summary.yml` | `news_check.py` | `news_summary.json` | Sun + Wed 6:00 PM | 23 h |
| `fundamentals.yml` | `refresh_fundamentals.py` | `fundamentals.json` | 9:00 PM (a full run Tue + Fri, a top-up the other nights) | 22 h |
| `daily-alerts.yml` | `alert_check.py` (also posts a late Stage Analysis upload, which makes the slot due) | `alert_state.json` | 9:00 PM | 22 h |
| `expert-views.yml` | `refresh_data.py`, `refresh_expert_views.py` | `data_snapshot.json`, `expert_views.json` | 9:00 PM (a full run Wed + Sat, a top-up the other nights) | 22 h |
| `market-breadth.yml` | `refresh_market_breadth.py` (every `index_registry` index) -- a member list the source refuses is asked once more, then the last list a run got (`market_breadth.json`'s `members`, up to `MEMBER_CACHE_MAX_DAYS` 30 old) stands in with a `::warning::` (2026-12-18: NSE's archive refused all four Nifty lists on four December runs, each failing the run until the next hour), `refresh_dashboard_perf.py`, `refresh_data.py`, then `publish_market.py watchlists` | `market_breadth.json`, `dashboard_perf.json`, `data_snapshot.json` | The Worker's dispatch every hour (the :00 tick) from Sunday 10 PM ET to Friday 5 PM ET, none 17:30-21:30 ET, no Saturday (ungated, no gate job; a market with no new session is skipped; a mid-session run stores today's forming bar as "live", redone next run; a latest day Yahoo has only part-published is "partial"/"awaiting" and fails the run, so the next hour's run redoes it) | 1 h (the next hourly run takes over) |
| `weekly-wrapup.yml` | `weekly_wrapup_check.py` | `weekly_wrapup_state.json` | Sunday 9:00 PM | 22 h |
| `quarterly-results.yml` | `refresh_quarterly_results.py` (only the companies that are due; a 100-minute budget; exits 1 when Yahoo refuses most of a run) | `quarterly_results.json` | 4:00 AM | 22 h |
| `market-read.yml` | `refresh_market_read.py` (waits first for a running `market-breadth.yml` run, up to 30 min, then writes the missing reads for Nifty 500 and the S&P 500 when their latest reading is final, saving after each read, then the invested lists' reads (`list_read.py`), and last publishes `market_read.json` to the research library with `publish_market.py reads` (`continue-on-error`, `MARKET_DB_URL`) for the connector's `get_market_read`; `backfill` and `force` dispatch inputs; exits 1 while a reading is still forming or every model failed, so the gate retries) | `market_read.json` | 6:30 AM and 5:30 PM, Mon-Fri (owner, 2026-11-02: the Worker dispatches both, the morning one right after breadth's 6 AM ET refresh; gate slots 6 and 17, grace 23 h; after NSE's close and after the US close) | 12 h |
| `market-library.yml` | `publish_market.py library` (`--min-gap 50` on its schedule) | nothing (rows in the research library's database) | 7:00 AM, 5:00 PM (the fallback; data-refresh publishes the library hourly) | 9 h |

**The research library's copy.** `data-refresh.yml` ends with `publish_market.py screener` (after its commit, `continue-on-error`): the snapshot's tickers and their AI write-ups go into the transcription app's knowledge database (Supabase), where its Q&A and Claude chat read them. The companies that library discusses and no watchlist tracks are computed hourly by the same workflow's last step (and a company the library names nowhere any more -- no view, fact or relation -- loses its row once it has gone `LIBRARY_ORPHAN_GRACE_DAYS` 3 unpublished, `prune_library_rows`, 2026-12-18; never more than half the rows at once, and nothing while the role cannot read the key columns the store grants it or sees none of their rows) (`publish_market.py library --min-gap 50`: the first run in an hour publishes, every later one sees the database's own timestamp and skips), and at 7 AM / 5 PM ET by `market-library.yml`, the fallback for when the Worker is down or quiet (it skips too when the hourly step just ran; a run by hand always publishes). Both write as the `market_writer` role (`MARKET_DB_URL` secret; unset = skipped), which can touch only the `kg_market*` tables there, and print counts only: library tickers are not in `log_redact.py`'s lists, so `publish_market.py` swallows the computation's per-ticker lines. What may be published in a row is `market_api.py`'s whitelist -- never notes, flags, Interested or custom columns. **The tabs themselves** (owner, 2026-10-23: holdings included, so a chat can answer "how did my India watchlist do this week?") go in from `market-breadth.yml`, after its commit and before its verify step (`publish_market.py watchlists`, `continue-on-error`): each tab and combined group with its stocks (`kg_watchlists`, `kg_watchlist_members`, replaced whole), breadth per index and per tab (`kg_breadth_series`, `kg_breadth`; a tab's by `breadth_math`, the app's Watchlist Breadth numbers; `kg_breadth`'s drawdown columns `pct_down_10/20/30/40` are added to the table BY HAND with `docs/kg_breadth_drawdown.sql` -- `market_writer` cannot alter a table -- and until then `write_breadth` writes the other columns and logs it, while the latest reading's jsonb already carries `drawdown`; the first run after one is added rewrites every series in full, as it counts the least-filled drawdown column; the breadth job likewise redoes a block whose drawdown series lacks a level, `lacks_series`), two years of daily closes of every tab stock and benchmark (`kg_prices`), and the News tab's market reads (`reads_payload`, from `market-read.yml`'s own publish step: `market_read.json` stored whole as one JSON value under `kg_market_meta`'s `market_read` key), and the News tab's quarterly results medians for every index and tab, YoY and QoQ (`quarterly_records`: `quarterly_results.summarize` over `quarterly_results.json`, stored whole as one JSON value under `kg_market_meta`'s `quarterly_results` key -- no new table). A stored series gets only its last `REWRITE_DAYS` (10) rewritten each run, a new or short one in full; an empty set of tabs (data files not loaded) publishes nothing. `test_workflows.py` exempts `market-library.yml` (`DB_ONLY`) from commit-data and pins its secrets.

`checks.yml` is not in this table: it runs `checks/run_all.py` on every push, touches no
data and needs no secrets (so it works from a fork). Keep it that way — `test_workflows.py`
asserts it.

`keep-alive.yml` is not in the table either: every 4 hours (`17 */4 * * *`, no gate) it runs
`keepalive.py`, which opens the app in headless Chromium so Streamlit Community Cloud does not
put it to sleep after ~12 h without a visitor (a plain HTTP ping does not count; the timer
follows the websocket). It clicks the wake-up button if the app already slept, and needs one
secret, `APP_URL` (a secret because this repo and its logs are public). It loads and commits no
data and does not log in -- the login form already counts as a visit -- so `test_workflows.py`
exempts it from the load-data / commit-data rules and asserts it uses only that secret.

**The Cloudflare Worker dispatches every job and a `gate` job decides whether a dispatch does the work**
(owner, 2026-11-02: there is no GitHub `schedule:` trigger on any workflow; `checks/test_worker_schedule_110226.py` W6
fails if one comes back) -- `.github/actions/slot-gate`, inputs `slots` (ET hours), `grace-hours`,
optional `days`, `window` (unused since the breadth and data-refresh gates went, kept and tested) and `work-job`, plus
`scheduled`. It finds the most recent slot in New York time, skips it
when it is older than `grace-hours`, and otherwise asks the GitHub API whether an earlier
run of the same workflow has already done it. `data-refresh.yml` and `market-breadth.yml` have no gate: the Worker's
dispatches are the schedule, and a run by hand is just a run.

Three things about it you cannot guess:

- **"Done" means the WORK JOB succeeded**, not the run. A run whose gate said "no" also
  reports success, and counting those would skip the slot forever. Hence `work-job`, and
  hence the gate needs `actions: read`. A **partial** manual run (`markets`, `limit`,
  `pending_only` or `missed_since` given) is titled "partial run" by the workflow's `run-name` and never counts -- one tab's
  "Re-analyze All" must not stand in for the nightly full run. Runs are listed without
  `?status=completed`, a filter that lagged and let the alerts slot be worked twice.
- **A history the gate cannot read is a RED gate, never a guess.** Each API call is
  retried 3 times; then the gate exits 1 and the next wake-up asks again. It used to treat
  an unreadable run as not done -- one 502 on 2026-10-13 re-ran the alerts slot (run #254),
  re-posting every "full"-mode rule to Discord. A `workflow_dispatch` run is not gated at
  all (every work job runs on one anyway), so an API blip never blocks the Worker's runs.
- **The gate always works the LATEST slot**, so a `grace-hours` longer than the gap
  between slots never lets a run do an older one -- the window just ends when the next
  slot starts. Breadth's hourly slots therefore use a 1 h grace: a run only ever works
  the hour it lands in, and the next run refreshes every market with a new session. For
  a one-slot-a-day workflow, keep the window under 24 h (news uses 23, the rest 22).
- **`days` filters the SLOT's weekday, not the run's.** The Sunday wrap-up slot is still
  Sunday's when the run starts on Monday morning.
- **`window` (`SUN:22-FRI:17` for breadth) limits slots by their start, in ET, both ends
  inclusive.** Hourly slots plus `days` cannot say "Sunday from 22:00", which breadth
  needs. Like `days`, it judges the slot, so a run landing after Friday 17:59 ET finds a
  slot outside the window and does nothing -- Friday 17:00's work is only done by a run
  that starts inside that hour.

**Why not GitHub's own cron.** An "hourly" cron is not hourly: GitHub throttles it to 4-6 runs a day, 2-5 hours
apart (measured on `data-refresh.yml`, 2026-09-07..10), starts them hours late and drops lines outright; every
workflow used to wake hourly and lean on its gate for that reason, which is why the gates' `grace-hours` are
generous (22-23 h): a Worker retry that lands late is still the right slot's. `SNAPSHOT_STALE_WARN_HOURS = 6`
counts only hours inside the Worker's schedule (`refresh_schedule.py`), so a weekend or the evening pause does not warn.

**A Cloudflare Worker is the real clock for every scheduled job (owner, 2026-11-02; first `data-refresh.yml` and `market-breadth.yml`, 2026-10-21)**
(deployed by hand in the Cloudflare dashboard; its code is `cloudflare/worker.js` in this repo, which is
versioned and checked but never deployed from here -- paste it into the Worker's editor).
`checks/test_worker_schedule_110226.py` runs that file under node, tick by tick across both clock changes, against
an independent model. Its cron trigger (`0,30 * * * *`) fires at :00 and :30 UTC and it calls `workflow_dispatch` through a
fine-grained token scoped to THIS repo with Actions: write (never the data repo). The ungated pair
runs only inside Sunday 22:00 ET to Friday 17:00 ET, and not between 17:30 and 21:30 ET on any day:
`data-refresh.yml` every 30 minutes, `market-breadth.yml` at :00 only: the Worker enforces the window itself
(`refresh_schedule.py` holds the app's copy of it to the Worker's, `checks/test_refresh_schedule.py`). There is no
GitHub fallback cron for the pair any more (it was gated to the same window from 2026-10-28; the ungated one before it
had run through the quiet evening, 19:34 and 21:53 ET on 2026-10-21, and each run committed). Every successful
snapshot write is stamped `generated_at = now`, so every run commits to the data repo --
that is why the Worker is limited to the window and not left running around the clock.

**The gated jobs and the `scheduled` input** (owner, 2026-11-02). Every other job has a slot (New York time) in
`cloudflare/worker.js`'s `GATED_JOBS`, which must say what its gate's `slots` / `days` say (the check compares them):

| Job | Worker slot (ET) | Days |
|---|---|---|
| `news-summary.yml` | 6:00 PM | Sundays and Wednesdays (the slot's day: its retries run to 2 AM) |
| `market-read.yml` | 6:30 AM and 5:30 PM | Mon-Fri |
| `market-library.yml` | 7:00 AM and 5:00 PM | daily |
| `quarterly-results.yml` | 4:00 AM | daily |
| `expert-views.yml` | 9:00 PM | daily (a full run Wed + Sat, a top-up the other nights: below) |
| `fundamentals.yml` | 9:00 PM | daily (a full run Tue + Fri, a top-up the other nights: below) |
| `daily-alerts.yml` | 9:00 PM | daily |
| `weekly-wrapup.yml` | 9:00 PM | Sundays (the slot's day: its retries run into Monday) |
| `data-refresh.yml` | every :00 and :30 in the active period, ungated | Sun 22:00 - Fri 17:00 ET, never 17:30-21:30 |
| `market-breadth.yml` | every :00 in the same period, ungated | same |
| `keep-alive.yml` | every 4 hours, 00/04/08/12/16/20 UTC, no gate | daily |

The Worker dispatches a gated job at its slot and again every hour for 8 hours (`RETRY_HOURS`), always with
**`scheduled=true`**. That boolean `workflow_dispatch` input makes the run a scheduled one in all but name: the
slot gate reads the history and skips it when the slot's work already succeeded (so a repeat is a retry and never a
second Discord post; an unreadable history is a red gate and the next hour asks again), alerts run the normal
edge-triggered check of the rules due that day (a dispatch by hand passes `--force`, which checks EVERY scheduled rule
whatever its day or hour -- a "full" rule then posts all its matches, an incremental one still only its new ones; it
does not make every rule post again), Expert Take and Sentiment resume
(`refresh_expert_views.py` and `refresh_fundamentals.py` read `SCHEDULED_DISPATCH`), and the library keeps its `--min-gap 50`. A dispatch WITHOUT
it is a run by hand and bypasses all of that, as before. The input must be on `main` before the Worker sends it (a
dispatch with an unknown input is a 422). Cloudflare ticks only at :00 and :30, so a slot is on one of those. In
summer (EDT) NSE closes at 6:00 ET, so the 6:30 market read finds India's reading not final and its next retry
(7:30) writes it. The Worker's token (a fine-grained PAT) expiring stops every job without an alert: renew it
before its date.

The Worker is now the only trigger, so a missed tick is a missed slot until the next hourly retry: its token (above)
and its cron trigger are the two things to watch.

This replaced a cron pair per workflow (one line per DST season) plus a gate that rejected
the line belonging to the other season. It only worked while GitHub fired the right line:
on 2026-09-14 it fired only the EST line for the 9:15 PM ET alert slot, the gate rejected
it, and that day's alerts never went out. **GitHub starts scheduled runs hours late**
(observed ~4-5 h) **and drops lines outright**, so no single cron can be load-bearing.

A late evening job lands inside NSE's ~23:45-06:00 ET session and gets a forming India
bar. Jobs that judge closes pass `completed_sessions_only=True` to `fetch_all_markets`
(`alert_check.py`, `weekly_wrapup_check.py`), which drops each ticker's unfinished bar
by its own exchange. The dashboard and `refresh_data.py` leave it off to show live prices.

**The two nightly AI jobs stop early on a run of failures.** (2026-12-18) Their summaries count a first-pass timeout the retry pass never reached (the fuse tripped first) as a failure, print the retries that actually ran and the stocks not started (`llm_util.unfinished`) -- a run that stopped early used to print "Processed 15 analyses (11 of them retries)" and "Final failures: 0" -- and the leftover warning also names stocks that had no view and still have none (`llm_util.still_missing`). Expert Take's no-Stage skip ages a write-up out like the no-row skip: older than `EXPERT_STALE_DAYS`, it becomes the pending placeholder (a still-active news event kept), not counted as a failure; it used to stay stored and published however old. `refresh_fundamentals.py` and
`refresh_expert_views.py` use `llm_util.FailureFuse`: after 10 consecutive failed tickers they
skip the rest (those keep their previous views) and exit 1. A red Sentiment or Expert Take
run with `::error::Stopped early` almost always means dead keys or an exhausted quota; the
gate retries the slot, and each retry now costs minutes rather than a 2-hour grind.
Expert Views analyses 3 tickers at a time (`MAX_CONCURRENT_TICKERS`, like Sentiment and the
news digest) -- serial runs had reached 4-6 h against GitHub's 360-minute job limit -- and a
SCHEDULED full run resumes: it skips tickers with a valid view written since tonight's 9 PM
ET slot (`slot_start_utc`, `written_since`), so a retry after the fuse or the 6-hour cap does
not redo finished work. Sentiment does the same since 2026-11-22 (`refresh_fundamentals.slot_start_utc` /
`written_since`, the 9 PM ET slot; a search-failed Unknown is redone): its retry after the fuse used to redo all ~136
stocks on the quota that had just run out. Manual, scoped and limited runs redo everything.

**Sentiment and Expert Take run in full twice a week** (owner, 2026-11-26). Sentiment's full runs are Tuesday and
Friday, Expert Take's Wednesday and Saturday, both at the 9 PM ET slot (`refresh_fundamentals.FULL_RUN_WEEKDAYS`,
`refresh_expert_views.FULL_RUN_WEEKDAYS`; Expert Take ran at 1 AM ET until then), so Expert Take's write-up gets facts a day
old at most. The Worker and the gates are unchanged: both slots are still dispatched every night, and the
code decides. On any other night the job is a TOP-UP: `last_full_slot_start_utc` is the resume cut-off, so it skips every stock written
since the last full run and analyses only the ones that run missed (a failed search, a spent quota) -- a stock Google's search model
failed on is retried the next night as before, at a small fraction of the cost. For Expert Take that includes a write-up made
WITHOUT news because the search failed (`news_source` "⚪ No Source", `refresh_expert_views.news_search_failed`; owner,
2026-12-18): it counted as done, so the 15 such write-ups of Wednesday 2026-12-16's full run waited for Saturday's; now a top-up
night (or the slot's own retry) searches for them again, as Sentiment redoes a search-failed Unknown. A stock whose search keeps
failing is tried each night until the next full run (one search ladder and one write-up a night); a top-up night on which
Google's search model is down can trip the fuse and be retried, as a full night already can. With no views at all (a first run) a top-up night
works every stock. A dispatch by hand still redoes everything. The stale limits are 5 days, not 4 (`SENTIMENT_STALE_DAYS`,
`EXPERT_STALE_DAYS`): a view is ~4 days old when the next full run replaces it (Fri 21:00 -> Tue 21:00; Sat 21:00 -> Wed 21:00). The
Expert Take VERDICT is decided live from the columns and does not wait for the job; only the write-up text and the news-risk badge
do. (`checks/test_ai_schedule_112626.py`.) Both jobs and the alert check share the 21:00 slot: the Worker sends three dispatches on that
tick and the AI jobs top up the same night only on the days they are not full.

**The nightly AI files are merged per entry when committed** (owner's review, 2026-11-22): commit-data's
`entries-merge:` (`merge_keyed.py`, for `expert_views.json` in expert-views.yml and `fundamentals.json` in
fundamentals.yml) merges three ways against the copy load-data loaded (its local `data-loaded` tag): an entry the run
did not change takes the branch's, a pruned one is deleted, the same entry changed on both sides keeps the newer
`as_of`. The whole-file commit used to revert every view the app pushed during the hours-long run.

**Discord posts that partly fail** (2026-11-22): `alerts._post_discord` retries 500/502/503/504 and connection errors
twice (2 s, 5 s), never a read timeout (the message may have arrived) or a 4xx. The weekly wrap-up exits 1 when no
message arrived (state not advanced) and the alert check when every message failed, so the next hourly dispatch
retries the slot; a partial send stays green. The news digest is `posted` once any part arrived; the parts that did not
are saved as `unsent_messages` and the slot's next run sends only those (never a second digest).

**The Worker skips a gated job that is running or queued** (2026-11-22): GitHub keeps ONE pending run per concurrency
group and cancels the older pending one, so every hourly retry dispatched during a long nightly run cancelled a Re-analyze
All or Retry Pending the owner had queued. A listing that fails dispatches as before. With an optional
`DISCORD_WEBHOOK_URL` Worker secret it posts failed dispatches and, on the 00:00 UTC tick, a token with under 14 days left
(`GitHub-Authentication-Token-Expiration`). Every workflow job declares `timeout-minutes` (test_workflows asserts it).

**A green nightly run can still leave stocks stale** (owner, 2026-11-16). Below the fuse's 10 in a row, a stock whose
search or model call failed keeps its previous view and the run is green: on 2026-11-14 Google's search model failed
hundreds of calls, 12 of 136 Sentiment views and 2 Expert Take write-ups kept the night before's text, and 14 Expert Takes
were written with no news. Each job now ends with one `::warning::` annotation with those counts (`llm_util.leftover_warning`;
counted by what the store holds at the end, `kept_previous`; none on a clean run) and, since 2026-12-27, of the news items
the second question (`news_confirm.sweep`) got no answer for: those are not counted in Sentiment until a later run gets one,
and every run asks again. The three search steps `E1`, `F1`
and `F2` are saved at 6 tries in Settings · Models, as `N1` is (the default in `model_settings.STEPS` is still 3). A stale
stock is not retried until the next night: only the news job re-runs its leftovers.

`alerts.ALLOWED_HOURS` must match the alert gate's `slots`, or the app's schedule picker
would offer an hour nothing wakes up for. `daily-alerts.yml`'s gate also asks
`is_rule_due()` whether any rule is due for that slot's day before starting the heavy job.

`expert-views.yml` and `fundamentals.yml` accept a **`markets`** input (comma-separated
watchlist POSITIONS in `markets.json` order, `market_scope.py`; key names still accepted) which the app's per-tab "Re-analyze All" button uses to scope a run to one
watchlist. The scripts read it back as `REFRESH_MARKETS`; blank means all watchlists,
which is what every scheduled run gets.

For smoke tests, those two workflows plus `news-summary.yml` also accept **`limit`**
(`REFRESH_LIMIT`): analyse only the first N tickers in scope. `news-summary.yml` also takes
`markets`. A news run with either input is partial: it replaces only those watchlists'
digests and posts nothing to Discord.

Pass numbers, never ticker or watchlist names. This repo's Actions logs are public, and they print
each step's env before `log_redact.py` sees any output. `log_redact.py` takes tickers from the watchlists, Interested,
notes and the index map, and since 2026-11-22 from the stored views (`expert_views.json`, `fundamentals.json`), Stage
Analysis, the alert and wrap-up state and the snapshot rows: a stock removed from every list was printed unmasked by the
nightly prune line (which now prints a count).

**`pending_only`** (boolean, owner 2026-11-08; `REFRESH_PENDING_ONLY`, `llm_util.pending_only`)
is the app's **Retry Pending** button on those two workflows: with `markets`, it analyses only the
stocks in scope whose stored view is not valid (the same test as the button's count). The job works
the list out itself, so no ticker name is sent. The button used to run the retry in the browser
session, and Streamlit stops a session's script when its browser closes or a phone sleeps the tab,
so the finished stocks were never pushed; only "⚡ Re-analyze (N)" (named tickers) still runs there.
Expert Take's count leaves out a stock with no Stage (Pending by design; every job skips it).

**`missed_since`** (a UTC time, owner 2026-12-27; `REFRESH_MISSED_SINCE`, `llm_util.missed_since`), on the same two
workflows, redoes only what an earlier run missed. Give it the time that run started (`2026-12-27 03:56`): the job skips
every stock written since, by the rule a retried night uses (`written_since`), so a stock left with its older view, written
without news because the search failed, or holding a failure stub is redone and nothing else. Sentiment also redoes a stock
whose main search failed while the narrower follow-up worked ("No Source + targeted", partial facts), which the nightly
top-up counts as done. A full run leaves 21 to 76 of them, scattered over the list (the seven full runs of 2026-12-16 to
12-26). The nightly top-up does this for the last full
NIGHT; this is for a run by hand, whose misses no top-up sees. It can be queued while the first run is still going: the two
runs of a workflow wait for each other, and the list is worked out when the second one starts. It combines with `markets`
and `limit` (the first N missed), is titled "partial run", and an unreadable or future time fails the run before any model
call. `checks/test_missed_since_122726.py`.

**Send to Claude chat** (owner, 2026-11-11): the sidebar's dropdown + **Send now** under Refresh Data / Settings. Refresh Data only updates the app and the data repo; the research library's database (what Claude chat's connector reads) is written by `data-refresh.yml` (`publish_market.py screener`: each stock's row, Stage, Expert Take) and `market-breadth.yml` (`publish_market.py watchlists`: tab members, breadth, closes), which the Worker starts on a schedule -- so a stock added in the app took up to an hour, and a weekend, to appear. The two choices are `github_sync.MCP_PUBLISH_WORKFLOWS`; manual only; pending config edits are pushed to the data repo first (the workflows read it) and a failed save blocks the dispatch; both workflows queue behind a run in progress (`cancel-in-progress: false`), so a click is never lost.

**Sentiment first** (owner, 2026-11-08): an Expert Take run someone asked for -- Retry Pending,
Re-analyze All, a run by hand, and the in-browser Re-analyze -- writes a stock's missing Sentiment
before its Expert Take, so the write-up gets the quarter's facts. `expert-views.yml` sets
`REFRESH_SENTIMENT_FIRST` only on a dispatch that is not the Worker's scheduled one (Sentiment has
its own 9 PM job, and a night whose fuse tripped would only spend more of a dead quota). It does not
own `fundamentals.json`, so its commit step lists it under commit-data's **`entries-only`**: only the
tickers in `fundamentals.json.entries` (written by the job, `*.entries` is gitignored) take the run's
value (`merge_entries.py`), so a Sentiment run that committed meanwhile is never reverted.

---

## Verifying a change

No test framework. Render the app headlessly and assert against the output:

```python
from streamlit.testing.v1 import AppTest

at = AppTest.from_file("app.py", default_timeout=300)
at.session_state["authenticated"] = True          # bypass the login gate
at.session_state["main_tabs"] = "India Watchlist" # optional: pick the active tab
at.run()

assert not at.exception, [str(e.value) for e in at.exception]
```

Useful handles: `at.sidebar.selectbox(key=...)`, `at.button(key=...).click().run()`,
`at.multiselect(key=...).set_value([...]).run()`, and the rendered tables, which are HTML
inside `at.markdown` blocks (search for `"<table"`) since the tables are built as raw HTML,
not `st.dataframe`.

Set **`SKIP_GITHUB_PULL=1`** in the environment for local and `AppTest` runs. It skips
both the startup download and `pull_generated_files`, so the run uses the JSON already in
your folder and doesn't overwrite it with the data repo's copies, and it turns off the
end-of-run push of edited config. Other writes still reach the data repo when a token is
set -- `app.py` loads `.env`, which holds `DATA_REPO_TOKEN` -- so for a headless render that
clicks anything, also blank `DATA_REPO_TOKEN`, `GITHUB_TOKEN` and `DISCORD_WEBHOOK_URL` in
the environment (`load_dotenv` never overrides a variable that is already set), or render a
copy of the app in a scratch directory with no `.env`.

Two things that will waste your time otherwise:

- **`AppTest` runs write to `column_prefs.json`** (the sort control persists on render).
  Back it up before, restore it after, or you'll commit test state.
- **`apply_sort` lower-cases string keys.** An independently computed "expected" ordering
  that doesn't do the same will disagree with a correct implementation. When your check
  disagrees with the app, suspect the check first.

Prefer comparing against an **independently computed** expectation over asserting the code
agrees with itself.

When you add a check, put it in `checks/` if it can run offline with invented fixtures
(`ACME`, `ZED.NS`) — that is what CI can protect. Anything that reads the real snapshot or
hits the network belongs in `docs/private/checks/`, which is gitignored.

---

## Conventions

- Comments here explain **why**, often at length, and that is deliberate. When you change
  something a comment describes, update the comment. When you fix a non-obvious bug, leave
  a comment saying what the failure mode was — most of the long comments in this codebase
  are exactly that, and they're why the traps above are known.
- ASCII `--` rather than em dashes inside code comments.
- Match the surrounding style; don't reformat code you aren't changing.
