"""
Shared calculation logic for the WEMA/RSI/RS watchlist tools.
Used by app.py (Streamlit dashboard) and alert_check.py (scheduled
Discord alert checker).

Watchlists are segregated by market:
  US    - NYSE/Nasdaq/S&P tickers, benchmarked against the S&P 500 (SPY)
  INDIA - NSE (.NS suffix) / BSE (.BO suffix) tickers, benchmarked against
          the Nifty 500 (^CRSLDX on Yahoo Finance) -- a broader read than
          the Nifty 50, matching the S&P 500's breadth. Both benchmarks are
          editable at runtime via the app's Settings dialog (see
          DEFAULT_SETTINGS / load_settings / save_settings below).

Metrics computed per ticker, matching the reference chart's Fast/Medium/Slow
EMA settings (Daily: 10/50/200, Weekly: 10/20/40):
  - SMA10 / SMA20 / SMA40  (weekly closes)
  - SMA10 / SMA50 / SMA200 (daily closes)
  - RSI(14) on daily, weekly, AND monthly closes
  - Mansfield Relative Strength (RSM), on daily / weekly / monthly closes,
    vs the market benchmark, matching the "Mansfield" RS Mode config:
        RSM = ((RSD_today / SMA(RSD, n)) - 1) * 100
        RSD = stock_close / benchmark_close  (Dorsey relative strength ratio)
    Lookbacks (n): daily = 63, weekly = 26, monthly = 12
    RSM > 0  => stock outperforming the benchmark trend
    RSM < 0  => stock underperforming the benchmark trend
    Source: Stan Weinstein / Mansfield RS, as documented by stageanalysis.net
    and implemented in TrendSpider's "RS Mode" indicator.
  - Weekly VStop (Volatility Stop), J. Welles Wilder's ATR-based stop-and-reverse
    system (a cousin of Parabolic SAR). Computed on weekly OHLC bars.
    Length=VSTOP_LENGTH (10; TradingView's own default is 20), ATR factor=2,
    both editable in Settings. compute_vstop_tv follows Pine's volStop order:
    ratchet the stop first, then read the trend off the new stop.
    Uptrend:   stop = max(previous stop, close - factor*ATR); flips to downtrend
               if close closes below that stop.
    Downtrend: stop = min(previous stop, close + factor*ATR); flips to uptrend
               if close closes above that stop.
    The stop only ever moves in the trend's favor (never retraces), unlike the
    Chandelier Exit. Reports current value, direction (Up/Down), and the date
    of the most recent trend flip.

Ratios and percentages are rounded to 1 decimal place. Price LEVELS (last
close, the moving averages, VStop, 52-week / 26-week / 5-year highs and lows)
go through round_price, which keeps at least 4 significant figures; every
below_* / crossed_* flag is computed from the unrounded series.
"""

import hashlib
import json
import math
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

import price_gaps
import quarterly_results

from stage_analysis import METRIC_LABELS as STAGE_METRIC_LABELS, apply_stage_to_rows

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
WATCHLIST_FILE = os.path.join(SCRIPT_DIR, "watchlist.json")
SETTINGS_FILE = os.path.join(SCRIPT_DIR, "settings.json")
DATA_SNAPSHOT_FILE = os.path.join(SCRIPT_DIR, "data_snapshot.json")
INTERESTED_FILE = os.path.join(SCRIPT_DIR, "interested.json")
MARKETS_FILE = os.path.join(SCRIPT_DIR, "markets.json")
TICKER_INDEX_FILE = os.path.join(SCRIPT_DIR, "ticker_index.json")
WATCHLIST_GROUPS_FILE = os.path.join(SCRIPT_DIR, "watchlist_groups.json")

# Default combined-tab membership -- group key -> member market keys. Group
# keys/labels are fixed in app.py's COMBINED_TAB_DEFS (not user-creatable,
# per the "reassignment only" design); only membership is user-editable via
# load_watchlist_groups()/save_watchlist_groups() below. This is the mapping
# an install had before that editor existed, so bootstrapping to it is a
# no-op for behavior already in place.
DEFAULT_WATCHLIST_GROUPS = {
    "all_invested": ["us_invested", "india_invested"],
    "all_watchlist": ["india_watchlist", "us_watchlist"],
}

# Legacy fallback list -- kept only for the one-off markets.json bootstrap
# and any old code (e.g. debug_snap.py) that still imports it directly. Live
# code should call get_market_keys() instead, since that reflects whatever
# markets have actually been added at runtime, not just these original two.
MARKETS = ["US", "INDIA"]

# Fallback/default values -- used to seed settings.json the first time, and
# as safe fallbacks if a key is ever missing. All of these are editable at
# runtime via the app's Settings dialog (see load_settings/save_settings).
BENCHMARKS = {"US": "SPY", "INDIA": "^CRSLDX"}  # S&P 500 proxy / Nifty 500

# Known indices a ticker can be assigned to (see detect_ticker_index below),
# each mapped to the benchmark ticker used to compute RS/relative-return
# metrics against it. Deliberately a small, flat table rather than derived
# from the markets registry -- an index is a property of the TICKER, not of
# whichever watchlist(s) it happens to be filed under.
INDEX_DEFINITIONS = {"S&P 500": "SPY", "Nifty 500": "^CRSLDX"}

RS_LOOKBACK_DAILY = 63
RS_LOOKBACK_WEEKLY = 26
RS_LOOKBACK_MONTHLY = 12
VSTOP_LENGTH = 10
VSTOP_FACTOR = 2
# Both VStop engines are fully recursive -- every week's stop depends on the
# entire flip history back to wherever the series starts -- so a short or
# truncated weekly window doesn't just mean "less smoothing", it can put the
# stop on a genuinely different path than a full history would (confirmed:
# an India ticker served a spurious 1317/Down stop from a run whose fetch
# evidently returned less history than a clean pull, while `>= vstop_length
# + 5` -- just 15 bars -- happily passed). Requiring roughly a year of
# weekly bars before trusting the recursion doesn't fix a bad fetch, but it
# stops the pipeline from quietly serving a VStop built on a suspiciously
# short window -- same "blank rather than misleading" fallback the length
# check already used, just a more meaningful floor.
VSTOP_MIN_HISTORY_WEEKS = 52

# Breakout Window (see the block that computes it in fetch_snapshot).
# A prior close up to 5% above today counts as a level price has already
# reached, not as overhead resistance -- so a minor overshoot part-way
# through a base no longer resets the window to that day.
BREAKOUT_TOLERANCE = 1.05
# ~5 years x 252 trading days. fetch_snapshot already requests period="5y",
# so this is a no-op on today's data; it exists so the metric stays bounded
# if that period is ever widened.
BREAKOUT_LOOKBACK = 1260
# Half-width of the swing-high test: a bar is resistance only if its close is
# the highest over the +/-10 bars around it. Without this the walk-back
# happily references a bar that price merely passed through on the way DOWN,
# which is not resistance at all -- 13 of the 18 scan-relevant windows landed
# on such a bar. It also means a brand-new high is not treated as an
# established level until 10 sessions have confirmed it.
BREAKOUT_PIVOT_WIDTH = 10
# Overhead Supply window: 252 trading days (~1 year), matching the 52-week
# framing the distance metrics already use.
OVERHEAD_LOOKBACK = 252

# Periods pinned by the external scan definitions these metrics exist to
# serve (a momentum scan: ADX 14W / VSTOP 14W 2; a leaders scan: ADX 12M / RSI 12M).
# Deliberately NOT settings-driven, unlike rsi_period or vstop_length: a rule
# written against "ADX 14W" means period 14, and letting Settings move it would
# silently redefine the screen rather than tune it.
ADX_WEEKLY_PERIOD = 14
ADX_MONTHLY_PERIOD = 12
RSI_MONTHLY_12_PERIOD = 12
VSTOP_LENGTH_14W = 14

DEFAULT_SETTINGS = {
    "ema_weekly": [10, 20, 40],   # weekly EMA fast/mid/slow periods
    "ema_daily": [10, 50, 200],   # daily SMA fast/mid/slow periods
    "rsi_period": 14,
    "rs_lookback_daily": RS_LOOKBACK_DAILY,
    "rs_lookback_weekly": RS_LOOKBACK_WEEKLY,
    "rs_lookback_monthly": RS_LOOKBACK_MONTHLY,
    "vstop_length": VSTOP_LENGTH,
    "vstop_factor": VSTOP_FACTOR,
    # VStop calculation engine. "tv" = exact port of TradingView's built-in
    # Volatility Stop (hard-coded Source=close; stop anchors to the running
    # close max/min since the last stop-and-reverse flip). "app" = legacy
    # close-anchored Wilder stop, kept as an alternative.
    "vstop_mode": "tv",
    # When True, the trailing (in-progress) weekly bar is included in the
    # VStop computation, matching TradingView's live Volatility Stop value.
    # When False, VStop only uses fully completed weekly bars (avoids false
    # stop-and-reverse flips from a partial week, but lags TradingView by one
    # week mid-week).
    "vstop_include_incomplete_week": True,
    "benchmark_us": BENCHMARKS["US"],
    "benchmark_india": BENCHMARKS["INDIA"],
    # -- Trend column (Strong Uptrend/Uptrend/Mixed/Downtrend/Strong Downtrend) --
    # Every volume ratio below compares MEDIAN days (median_volume_10d /
    # median_volume_100d), not means -- see volume_stats.
    "trend_slope_lookback": 3,   # weeks used for the slow WEMA's regression slope
    "trend_near_high_low_pct": 0.10,   # "Strong" requires price within this % of the 52w high/low
    "trend_volume_ratio": 1.0,   # "Strong" requires the 10D / 100D median volume >= this
    # Neutral bands (owner, 2026-10-04): a condition this close to its line does
    # not vote -- see compute_trend. Price vs the slow WEMA always votes.
    "trend_rs_neutral": 1.0,         # weekly RS within +- this
    "trend_ma_neutral_pct": 0.5,     # fast WEMA within this % of the slow one
    "trend_slope_neutral_pct": 0.05,  # slow WEMA slope within this % of its value per week
    # -- Vol Trend column (Exploding/In-line/Declining) -- independent of Trend/Tech Uptrend --
    "volume_explode_ratio": 1.4,   # 10D / 100D median volume >= this => "Exploding"
    "volume_decline_ratio": 0.7,   # 10D / 100D median volume <= this => "Declining"
    # -- Tech Uptrend column (boolean) -- independent of Vol Trend's ratio above --
    "tech_uptrend_min_vstop_weeks": 3,   # weeks since last VStop flip required (more than this)
    # 10D / 100D median volume must be MORE than this. 0.3 is the owner's
    # (2026-10-04): the test now asks "has volume dried up?", not "is it surging?".
    "tech_uptrend_volume_ratio": 0.3,
    # -- TA Rules column (weekly EMA flowchart, see compute_ta_rules) --
    "ta_converge_pct": 3.0,        # EMAs "converging" when (max - min) of the 3 WEMAs <= this % of the slow one
    "ta_break_pct": 3.0,           # a weekly close must be this % past an EMA / S-R zone to count as broken
    "ta_sr_lookback_weeks": 156,   # weekly bars searched for support/resistance pivots
    "ta_sr_pivot_weeks": 3,        # a pivot's wick is the extreme of +/- this many weeks
    "ta_sr_reaction_pct": 8.0,     # ...and price must then move this % away from it (rebound/retreat)
    "ta_sr_reaction_weeks": 8,     # ...within this many weeks
    "ta_sr_zone_pct": 3.0,         # pivots within this % of each other form one zone
    "ta_sr_min_touches": 2,        # a zone is a level only with at least this many pivots
    "ta_sr_recent_weeks": 13,      # a zone counts as broken only if price was on its other side this recently

    # -- News Pipeline Defaults --
    "news_search_model": "models/gemma-4-26b-a4b-it",
    "news_reasoning_model": "models/gemini-3.5-flash-lite",
    "news_reasoning_budget": 8192,
    # Stage 3 (collation) runs its own, stronger ladder -- see news_summary.
    # These MUST be listed here: load_settings drops any saved key absent from
    # DEFAULT_SETTINGS, so an override that isn't declared is silently ignored.
    "news_collation_model": "models/gemini-3.7-flash",
    "news_collation_fallback_model": "models/gemini-3.6-flash",
    "news_collation_thinking_budget": 8192,
    
    # -- Model settings (the sidebar's Settings · Models; see model_settings.py) --
    # {step: {"chain": [{"model", "attempts"}], "budget"}} for the steps saved there, and the model list
    # it offers ([] = model_settings.DEFAULT_REPOSITORY). Not calculation settings (the "ai_" prefix).
    "ai_models": {},
    "ai_model_repository": [],

    # -- Expert Pipeline Defaults --
    "expert_reasoning_model": "models/gemini-3.5-flash-lite",
    "expert_thinking_budget": 8192,

    # -- Sentiment Pipeline Defaults --
    "sentiment_reasoning_model": "models/gemini-3.5-flash-lite",
    "sentiment_thinking_budget": 8192,
    # One extra grounded search + one extra reasoning pass for a ticker whose
    # broad search found a known earnings announcement but no figures for it
    # (see fundamentals_eval.needs_targeted_retry). Set false to disable the
    # extra calls entirely. Prefixed "sentiment_" so it counts as a UI/pipeline
    # setting and does not invalidate the snapshot cache -- see calc_settings.
    "sentiment_targeted_retry": True,
    # Sentiment: the year-on-year profit change (EPS, else PAT) beyond which the
    # reported quarter counts as a small signal -- it can tip a balance between
    # forward signals but never decides alone (fundamentals_eval.score_sentiment).
    "sentiment_profit_yoy_pct": 15.0,
    # ...and when no forward signal points a direction, the quarter decides at
    # these higher bars: profit up more than / down more than (percent).
    "sentiment_profit_alone_up_pct": 25.0,
    "sentiment_profit_alone_down_pct": 20.0,

    # Which of the Stage export's scans count, and how (owner, 2026-11-29; conviction.py): "strength" scans feed
    # Conviction, "flow_buy" (+1) and "bearish" (-1) scans feed Sentiment. Lists of scan names, set in Settings --
    # empty by default because this repo is public and the names come from the uploaded export.
    "scan_groups": {"strength": [], "flow_buy": [], "bearish": [], "growth": []},

    "note_dropdown_options": "",

    # -- News scope (which watchlist keys to include in news generation) --
    # Empty list = the all_invested group, NOT every market -- see
    # news_summary.resolve_news_scope / DEFAULT_NEWS_SCOPE_GROUP. May hold market
    # keys, combined group keys ("all_invested", "all_watchlist"), or a mix; set
    # to e.g. ["us_invested"] to restrict the daily digest to one watchlist.
    "news_watchlist_scope": [],

    # -- Fundamental columns (Sentiment, Qtr Profit/Revenue Growth %, etc.) --
    "show_fundamental_columns": True,
}


def load_settings():
    """Returns the current calculation settings, merged over defaults so a
    partially-written or older settings.json never crashes the app."""
    settings = dict(DEFAULT_SETTINGS)
    saved = read_json_strict(SETTINGS_FILE)
    if isinstance(saved, dict):
        settings.update({k: v for k, v in saved.items() if k in DEFAULT_SETTINGS})
    return settings


def save_settings(settings):
    """Write `settings`, keeping the CURRENT value of every key it does not name.

    This used to fill the gaps from DEFAULT_SETTINGS. The Settings dialog saves
    only the 18 calculation keys it shows, so one click on its Save silently
    reset the other 15 -- the AI reasoning models and thinking budgets, the news
    scope and models, the fundamental-columns toggle -- to their defaults, and
    the nightly jobs then quietly ran on the default model. Merge over the file
    instead; a caller that really wants defaults passes them explicitly (the
    dialog's "Reset to defaults" does)."""
    current = load_settings()
    clean = {k: settings[k] if k in settings else current[k] for k in DEFAULT_SETTINGS}
    atomic_write_json(SETTINGS_FILE, clean)


def _slugify_market_key(label):
    """Turns a free-text watchlist label into a safe, stable internal key:
    lowercase, alphanumeric/underscore only. This key is what every JSON
    file, alert rule scope, and cached AI view's "market" field is keyed
    by forever -- the label can be freely renamed later with zero data
    migration because nothing else ever reads the label as an identifier."""
    slug = "".join(c if c.isalnum() else "_" for c in label.strip().lower())
    slug = "_".join(filter(None, slug.split("_")))  # collapse repeated underscores
    return slug or "market"


def load_markets_registry():
    """Returns {key: {"label": str, "benchmark": str}}. Bootstraps
    markets.json from the legacy benchmark_us/benchmark_india settings (so
    any customization an existing user already made is preserved) the first
    time it's called on an install that predates this registry -- written
    immediately so the file always exists after the app's first render,
    same pattern as column_prefs.json's bootstrap."""
    if not os.path.exists(MARKETS_FILE):
        settings = load_settings()
        us_benchmark = settings.get("benchmark_us", BENCHMARKS["US"])
        india_benchmark = settings.get("benchmark_india", BENCHMARKS["INDIA"])
        registry = {
            "us_invested": {"label": "US Invested", "benchmark": us_benchmark},
            "india_invested": {"label": "India Invested", "benchmark": india_benchmark},
            "india_watchlist": {"label": "India Watchlist", "benchmark": india_benchmark},
            "us_watchlist": {"label": "US Watchlist", "benchmark": us_benchmark},
        }
        save_markets_registry(registry)
        return registry
    registry = read_json_strict(MARKETS_FILE)
    if registry:
        return registry
    return {
            "us_invested": {"label": "US Invested", "benchmark": BENCHMARKS["US"]},
            "india_invested": {"label": "India Invested", "benchmark": BENCHMARKS["INDIA"]},
            "india_watchlist": {"label": "India Watchlist", "benchmark": BENCHMARKS["INDIA"]},
            "us_watchlist": {"label": "US Watchlist", "benchmark": BENCHMARKS["US"]},
        }


def save_markets_registry(registry):
    atomic_write_json(MARKETS_FILE, registry)


# The JSON file primitives live in json_store, which imports nothing but the
# standard library. They used to be defined here -- but stock_data imports
# numpy/pandas/yfinance at module scope, so alerts.load_rules() calling
# read_json_strict silently made `import alerts` require the whole analysis
# stack. daily-alerts.yml's gate installs only `requests`, so it started dying
# with "ModuleNotFoundError: No module named 'numpy'" and no alert could fire.
# Re-exported here so every existing `from stock_data import read_json_strict`
# (and atomic_write_json, and DataFileError) keeps working untouched.
from json_store import DataFileError, read_json_strict, atomic_write_json  # noqa: F401


def load_watchlist_groups():
    """Returns {group_key: [member market keys]} for the fixed combined
    tabs (see DEFAULT_WATCHLIST_GROUPS). Bootstraps the file with today's
    defaults the first time it's called on an install that predates this
    editor, same pattern as load_markets_registry(). Member keys no longer
    present in load_markets_registry() are dropped on read -- watchlist
    deletion isn't exposed in the UI, but a stale reference (e.g. a market
    key renamed outside the app) should never crash a combined tab, just
    quietly stop counting toward it."""
    if not os.path.exists(WATCHLIST_GROUPS_FILE):
        save_watchlist_groups(DEFAULT_WATCHLIST_GROUPS)
        groups = dict(DEFAULT_WATCHLIST_GROUPS)
    else:
        groups = read_json_strict(WATCHLIST_GROUPS_FILE)
        if not isinstance(groups, dict):
            groups = dict(DEFAULT_WATCHLIST_GROUPS)
    registry_keys = set(load_markets_registry().keys())
    return {gk: [m for m in members if m in registry_keys] for gk, members in groups.items()}


def save_watchlist_groups(groups):
    atomic_write_json(WATCHLIST_GROUPS_FILE, groups)


def get_market_keys():
    """Live list of every registered market's stable key, in registry order.
    Prefer this over the legacy MARKETS constant -- it reflects watchlists
    added at runtime, not just the original US/INDIA pair."""
    return list(load_markets_registry().keys())


def add_watchlist(label, benchmark):
    """Registers a new watchlist: generates a permanent unique key from
    `label` (slugified), adds it to the markets registry with an empty
    ticker list and empty custom-filter list. Returns the new key.

    Deletion is intentionally NOT exposed here or anywhere in the UI --
    removing a watchlist means manually dropping its key from markets.json,
    watchlist.json, and custom_filters.json (a deliberate, code-level-only
    action, not a clickable button)."""
    from filters import load_custom_filters, save_custom_filters

    registry = load_markets_registry()
    base_key = _slugify_market_key(label)
    # "all" is the alert-scope "every watchlist" word, and the combined tabs use
    # the DEFAULT_WATCHLIST_GROUPS keys as synthetic market keys for their own
    # widgets. Only "all" used to be reserved, so a watchlist labelled "All
    # Invested" slugged to "all_invested", both tabs then instantiated the same
    # per-market widget keys, and Streamlit's duplicate-key error took every tab
    # down -- with no way back from the UI, since deletion isn't offered.
    if base_key in {"all"} | set(DEFAULT_WATCHLIST_GROUPS):
        base_key = f"{base_key}_market"
    key = base_key
    suffix = 2
    while key in registry:
        key = f"{base_key}_{suffix}"
        suffix += 1

    registry[key] = {"label": label.strip(), "benchmark": benchmark.strip()}
    save_markets_registry(registry)

    watchlists = load_watchlists()
    watchlists[key] = []
    save_watchlists(watchlists)

    custom_filters = load_custom_filters()
    custom_filters[key] = []
    save_custom_filters(custom_filters)

    return key


def get_benchmarks(settings=None):
    """Returns {market_key: benchmark_ticker} for every registered market."""
    registry = load_markets_registry()
    return {key: info["benchmark"] for key, info in registry.items()}


def get_exchange_label(market, ticker=None):
    """Human-readable 'X-listed' phrase for LLM search/reasoning prompts.

    Resolve off the TICKER SUFFIX first, not the market key. This used to key
    off the market key alone with only "us_invested"/"india_invested"
    hardcoded, so every other watchlist fell through to a generic
    f"{registry label}-listed" -- which fed the search model literal nonsense:
    india_watchlist's 32 .NS tickers were described as "India Watchlist-listed"
    and a user-created watchlist's 22 as
    "<its label>-listed". That was 65 of 110 tickers getting a
    meaningless exchange phrase, and it silently got worse every time a
    watchlist was added, since the registry label is whatever the user typed in
    the add-watchlist form.

    The suffix is the reliable signal: .NS/.BO are Indian listings regardless of
    which watchlist the ticker happens to sit in, and everything else in this
    app is US-listed. `ticker` is optional only so the old single-argument call
    shape keeps working; pass it whenever you have it."""
    if ticker:
        if ticker.endswith(".NS") or ticker.endswith(".BO"):
            return "NSE/BSE-listed"
        return "US-listed"
    # No ticker available -- fall back to the original market-key wording so
    # the two pre-registered markets' prompts stay byte-identical.
    if market == "india_invested":
        return "NSE/BSE-listed"
    return "US-listed"


def get_benchmark_display(market):
    """Human-readable benchmark name for LLM prompts, e.g. "S&P 500 (SPY)".
    Preserves exact existing wording for us_invested/india_invested (see
    get_exchange_label); any other market falls back to just its benchmark
    ticker, since the minimal add-watchlist form doesn't collect a separate
    display name."""
    if market == "us_invested":
        return "S&P 500 (SPY)"
    if market == "india_invested":
        return "Nifty 500 (^CRSLDX)"
    return load_markets_registry().get(market, {}).get("benchmark", market)


def benchmark_display_for_row(row):
    """The benchmark a row's RS and relative returns were ACTUALLY computed
    against, for captions and the Expert Take prompt, e.g. "S&P 500 (SPY)".

    fetch_all_markets measures every ticker against its own index
    (ticker_index.json), and uses the watchlist's markets.json benchmark only
    for a ticker it could not classify. The prompt used to name the watchlist's
    benchmark regardless, so a watchlist registered with ^IXIC told the model
    its RS was vs ^IXIC while every number on it was vs SPY."""
    row = row or {}
    index_name = row.get("index_name")
    if index_name in INDEX_DEFINITIONS:
        return f"{index_name} ({INDEX_DEFINITIONS[index_name]})"
    return get_benchmark_display(row.get("market"))


def get_filterable_metrics(settings=None):
    """Metrics available for the custom filter builder (label -> field name).
    Labels for the SMA rows embed the currently configured period, so they
    stay accurate when the user edits Settings."""
    settings = settings or load_settings()
    w_fast, w_mid, w_slow = settings["ema_weekly"]
    d_fast, d_mid, d_slow = settings["ema_daily"]
    return {
        "Last Close": "last_close",
        f"{w_fast} WEMA": "ema10",
        f"{w_mid} WEMA": "ema20",
        f"{w_slow} WEMA": "ema40",
        f"{d_fast} DSMA": "ema10_daily",
        f"{d_mid} DSMA": "ema50",
        f"{d_slow} DSMA": "ema200",
        "RSI-D": "rsi14_daily",
        "RSI-W": "rsi14_weekly",
        "RSI-M": "rsi14_monthly",
        "RS-D": "rs_daily",
        "RS-W": "rs_weekly",
        "RS-M": "rs_monthly",
        "VStop-W": "vstop_weekly",
        "Trend": "trend",
        "Vol Trend": "volume_trend",
        "Net Vol 10D": "net_volume_10d_dir",
        "VStop Dir": "vstop_weekly_direction",
        "52W High": "week52_high",
        "52W Low": "week52_low",
        # Breakout family. Also registered in app.build_column_defs as optional
        # columns that default to hidden -- offered in the sidebar picker, off
        # until asked for.
        "Breakout Window": "breakout_window",
        "26WH Distance": "week26_distance",
        "52WH Distance": "week52_distance",
        "52W High Age": "week52_high_age",
        "Overhead Supply": "overhead_supply",
        "5Y High": "high_5y",
        "5Y High Distance": "high_5y_distance",
        "Vol 10D": "avg_volume_10d",
        "Vol 20D": "avg_volume_20d",
        "Vol 100D": "avg_volume_100d",
        # Scan-driven metrics: periods are pinned by the scan definitions
        # (see ADX_WEEKLY_PERIOD and friends), not by Settings.
        "ADX-W": "adx_weekly_14",
        "ADX-M": "adx_monthly_12",
        "RSI-M (12)": "rsi12_monthly",
        "VStop-W (14)": "vstop_weekly_14",
        # "vs Index" = vs each ticker's own index benchmark (see ticker_index.json)
        "1M Ret vs Index": "rel_ret_1m_index",
        "6M Ret vs Index": "rel_ret_6m_index",
        "PAT Growth TTM %": "ttm_profit_growth",
        "Revenue Growth TTM %": "ttm_revenue_growth",
        "% Chg": "pct_change_1d",
        # Trailing price returns. These were computed and stored (and shown as
        # app columns) long before they were filterable -- registering them
        # here is what lets a rule reference them. Labels must match the
        # app.build_column_defs labels exactly so the glossary and the
        # condition-builder caption resolve them.
        "Perf 1W %": "perf_1w",
        "Perf YTD %": "perf_ytd",
        "Perf 1M %": "perf_1m",
        "Perf 3M %": "perf_3m",
        "Perf 6M %": "perf_6m",
        "Perf 1Y %": "perf_1y",
        "Perf 3Y %": "perf_3y",
        "Qtr Profit Growth %": "qtr_profit_growth",
        "Qtr EPS Growth %": "qtr_eps_growth",
        "Qtr Revenue Growth %": "qtr_revenue_growth",
        "VStop Weeks Ago": "vstop_weekly_weeks_since_change",
        "10/30 W Golden Cross (weeks ago)": "gc_weeks_10_30",
        "1D Ret vs Index": "rel_ret_1d_index",
        "1W Ret vs Index": "rel_ret_1w_index",
        "Tech Uptrend": "tech_uptrend",
        "TA Rules": "ta_rules",
        "Flag": "flag",
        "Notes": "note",
        "Thesis": "thesis",
        "Expert Take": "expert_take",
        "Expert Action": "expert_action",
        "Conviction": "conviction",
        "Expert News?": "expert_news_backed",
        # Table columns that were never registered here, so they couldn't be
        # used in a custom filter or an alert rule despite being visible and
        # sitting on the row dict all along. Anything added to
        # app.build_column_defs belongs here too unless it's genuinely
        # underivable at filter time (see "Alerts" below) -- that omission is
        # what this block is fixing, so don't let the next column repeat it.
        # Labels MUST match build_column_defs character-for-character; the
        # glossary and the condition-builder caption resolve through them.
        "Interested": "interested",
        "Sentiment": "sentiment",
        # Stage Analysis (uploaded CSV, stage_analysis.py). The labels come
        # from the same list the table's column registry uses.
        **STAGE_METRIC_LABELS,
        "Index": "index_name",
        "Company Name": "company_name",
        "Data Thru": "data_end",
        "Reported Qtr": "reported_qtr",
        "P/E (TTM)": "trailing_pe",
        "P/E (Fwd)": "forward_pe",
        "P/B": "pb_ratio",
        "EV/EBITDA": "ev_ebitda",
        "P/Cashflow": "p_cashflow",
        "ROE %": "roe",
        "CFO/OP 5Y": "cfo_op_5yr",
        "ROCE %": "roce",
        # Deliberately NOT registered: "Alerts" (matched_alerts). It's produced
        # by evaluating the alert rules against rows that filtering has already
        # selected, so filtering on it would be circular.
    }


# Backwards-compatible module-level snapshot, built from whatever is in
# settings.json at import time. Prefer get_filterable_metrics(settings) in
# new code so labels always reflect live (not import-time) settings.
FILTERABLE_METRICS = get_filterable_metrics()


def load_watchlists():
    """Returns {market_key: [tickers]} for every registered market (see
    load_markets_registry()), plus any additional keys already present in
    the raw JSON file -- defensive union, not a hardcoded "US"/"INDIA"
    whitelist, so a newly added market's tickers are never silently dropped."""
    registry_keys = set(load_markets_registry().keys())
    if not os.path.exists(WATCHLIST_FILE):
        return {k: [] for k in registry_keys}
    data = read_json_strict(WATCHLIST_FILE, {})
    # Registry order first (that's the order markets.json declares and the
    # tabs render in), then any extra keys the raw file carries, sorted.
    #
    # This used to be `for k in (registry_keys | set(data.keys()))` -- iterating
    # a SET, so the order came from string hash randomization and changed every
    # process. That mattered well beyond cosmetics: the AI refresh scripts key
    # their stores by bare ticker, so for a ticker in more than one watchlist
    # (one is in three) it was last-write-wins with a nondeterministic winner,
    # and the Expert Take prompt embeds the market name and benchmark -- so
    # which analysis survived, and which benchmark the model was shown, varied
    # run to run.
    extra = sorted(set(data.keys()) - registry_keys)
    ordered = [k for k in load_markets_registry().keys()] + extra
    return {k: data.get(k, []) for k in ordered}


def save_watchlists(watchlists):
    atomic_write_json(WATCHLIST_FILE, watchlists)


def save_watchlist(market, tickers):
    all_lists = load_watchlists()
    all_lists[market] = tickers
    save_watchlists(all_lists)


def load_interested():
    """Returns the set of tickers flagged "Interested" in the watchlist editor.

    A plain list on disk, not the {ticker: weight} dict this replaced -- the
    flag is boolean, and the old dict existed only to carry a portfolio weight
    that every entry set to 1.0 (i.e. equal-weight, the same as no weights at
    all). Missing file means nothing is flagged yet.
    """
    return set(read_json_strict(INTERESTED_FILE, []) or [])


def save_interested(tickers):
    """Writes the flagged tickers as a sorted list, so the file diffs cleanly
    when it's pushed to GitHub rather than reshuffling on every save."""
    atomic_write_json(INTERESTED_FILE, sorted(tickers))


def load_ticker_index():
    """Returns {"TICKER": {"index": "S&P 500", "benchmark": "SPY"}, ...} --
    each ticker's permanently-assigned index, set once by
    assign_ticker_index_if_missing() and never overwritten automatically.
    Same flat "ticker -> small dict" shape as ticker_notes.json.

    Bootstraps an empty file on first call if missing (same pattern as
    load_markets_registry()/load_watchlist_groups()) -- not just for
    consistency: github_sync.push_all_config() refuses to push ANY file in
    its list that doesn't exist on disk, so this is what guarantees
    ticker_index.json is always there once fetch_all_markets has run at
    least once, even if every currently-registered ticker already has an
    assignment and backfill_ticker_indices() has nothing new to write."""
    if not os.path.exists(TICKER_INDEX_FILE):
        save_ticker_index({})
        return {}
    data = read_json_strict(TICKER_INDEX_FILE, {})
    return data if isinstance(data, dict) else {}


def save_ticker_index(data):
    atomic_write_json(TICKER_INDEX_FILE, data)


def tradingview_url(ticker):
    """Best-effort TradingView chart URL for a yfinance-style ticker.
    TradingView resolves a bare symbol (no exchange prefix) to its listed
    exchange automatically (e.g. symbol=IBM -> NYSE:IBM chart), so we
    just strip the .NS/.BO suffix used for Indian tickers and link straight
    to the interactive chart view (not the symbol overview page)."""
    bare = ticker
    if bare.endswith(".NS") or bare.endswith(".BO"):
        bare = bare.rsplit(".", 1)[0]
    return f"https://www.tradingview.com/chart/?symbol={bare}"


# A symbol Yahoo always has prices for, fetched only to tell "this ticker has
# no data" apart from "Yahoo is answering nothing right now".
VALIDATION_CONTROL_TICKER = "SPY"


def validate_ticker(ticker, attempts=3, base_delay=2.0, _history=None):
    """Quick check that yfinance actually has recent price data for this
    ticker (catches typos / wrong exchange suffix before saving to the
    watchlist). Returns True (has data), False (no data -- a typo or a
    delisted symbol), or None (could not tell: Yahoo is throttling or down).
    None is meant to be ACCEPTED, with a warning: a transient outage must not
    block adding a real ticker.

    An exception always failed open, but Yahoo usually throttles WITHOUT
    raising -- it hands back an empty frame, which read exactly like a typo, so
    a real ticker added during throttling was dropped as "doesn't return any
    price data" (finding N4). Now an empty answer is retried with backoff, and
    if it stays empty a control symbol is fetched the same way: empty too means
    Yahoo is answering nothing (None); data for the control means this ticker
    really has none (False).

    `_history` replaces the yfinance call, for checks."""
    fetch = _history or (lambda t: yf.Ticker(t).history(period="5d"))

    def _has_data(t):
        for attempt in range(attempts):
            try:
                hist = fetch(t)
            except Exception:
                return None
            if hist is not None and not hist.empty:
                return True
            if attempt < attempts - 1:
                time.sleep(base_delay * (attempt + 1))
        return False

    found = _has_data(ticker)
    if found is not False:
        return found
    return False if _has_data(VALIDATION_CONTROL_TICKER) else None


def wilder_smooth(raw, period):
    """Wilder's RMA smoothing (used by RSI's avg gain/loss AND ATR) with
    the original (1978) seeding convention: the first output is a plain
    mean of the first `period` raw values, then smoothed recursively from
    there (avg[t] = (avg[t-1]*(p-1) + raw[t]) / p). `raw` is expected to
    already have a leading NaN (e.g. from .diff()) at index 0. Matches
    TradingView's convention for RSI and ATR alike.

    This is NOT the same as naively running pandas' ewm(alpha=1/period,
    adjust=False) over the whole series from its first data point -- that
    effectively seeds the recursion from the very first available raw
    value instead of a clean period-length average. The two converge once
    there's ample history (the wrong seed's influence decays exponentially,
    ~1% residual after 60 bars), but for a short series -- e.g. monthly RSI
    on a stock with only ~2 years of history since its IPO, or ATR/VStop on
    a recently-listed ticker with few weekly bars -- the wrong seed never
    fully washes out and can be off by 10+ points vs TradingView. Confirmed
    on an India ticker (IPO'd Feb 2024, only 30 monthly bars): the old
    ewm-from-bar-zero code gave RSI-M 44.2, correct Wilder seeding gives
    53.6, TradingView showed 54.1.
    """
    if len(raw) <= period:
        return pd.Series([np.nan] * len(raw), index=raw.index)

    seed = raw.iloc[1:period + 1].mean()

    # Prepend the SMA seed to the remaining raw values, then let ewm's own
    # adjust=False recursion (y[0]=x[0], y[t]=alpha*x[t]+(1-alpha)*y[t-1])
    # do the Wilder smoothing from that seed onward -- vectorized, no
    # explicit per-row Python loop needed.
    tail = pd.concat([pd.Series([seed]), raw.iloc[period + 1:]], ignore_index=True)
    smoothed_tail = tail.ewm(alpha=1 / period, adjust=False).mean()

    result = pd.Series(np.nan, index=raw.index)
    result.iloc[period:] = smoothed_tail.values
    return result


def compute_rsi(series, period=14):
    """Wilder's RSI -- see wilder_smooth() for the seeding convention."""
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = wilder_smooth(gain, period)
    avg_loss = wilder_smooth(loss, period)

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def compute_adx(ohlc_df, period=14):
    """Wilder's ADX (trend STRENGTH, direction-agnostic -- 25+ is the classic
    "trending" threshold; it says nothing about which way).

    Two-stage Wilder smoothing:
      1. TR / +DM / -DM are smoothed by wilder_smooth(), whose "seed from
         bars 1..period, nothing before that" convention is exactly right
         here -- bar 0 has no prior close, so all three are undefined there.
         +DI and -DI first exist at bar `period`.
      2. ADX is a SECOND Wilder smoothing, of DX. This one cannot reuse
         wilder_smooth(): that helper seeds from raw[1:period+1], skipping
         index 0, which is correct for a .diff()-derived series but would
         drop the first genuine DX value here. Wilder seeds ADX from the mean
         of the FIRST `period` DX values, so the recursion is written out.

    First non-NaN ADX therefore lands at bar 2*period - 1 (bar 27 for the
    default 14), matching TradingView. Returns an all-NaN series when there
    isn't enough history rather than raising.
    """
    high = ohlc_df["High"].astype(float)
    low = ohlc_df["Low"].astype(float)
    close = ohlc_df["Close"].astype(float)
    n = len(ohlc_df)

    nan_series = pd.Series(np.nan, index=ohlc_df.index)
    if n < 2 * period:
        return nan_series

    up_move = high.diff()
    down_move = -low.diff()
    # Only the LARGER of the two moves counts, and only when positive --
    # an inside bar contributes no directional movement at all.
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0),
                        index=ohlc_df.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0),
                         index=ohlc_df.index)

    prev_close = close.shift(1)
    true_range = pd.concat([high - low,
                            (high - prev_close).abs(),
                            (low - prev_close).abs()], axis=1).max(axis=1)

    # np.where turned bar 0's NaN comparisons into 0.0; restore the NaN so
    # wilder_smooth's seed window is bars 1..period, not 0..period-1.
    plus_dm.iloc[0] = np.nan
    minus_dm.iloc[0] = np.nan
    true_range.iloc[0] = np.nan

    atr = wilder_smooth(true_range, period)
    # A zero ATR (a dead, gapless stretch) would make DI infinite; NaN
    # propagates through to ADX as "unknown", which is the honest answer.
    atr = atr.replace(0, np.nan)
    plus_di = 100 * wilder_smooth(plus_dm, period) / atr
    minus_di = 100 * wilder_smooth(minus_dm, period) / atr

    di_sum = (plus_di + minus_di).replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / di_sum

    dx_valid = dx.iloc[period:]
    if len(dx_valid) < period or pd.isna(dx_valid.iloc[:period]).any():
        return nan_series

    seed = dx_valid.iloc[:period].mean()
    tail = pd.concat([pd.Series([seed]), dx_valid.iloc[period:]], ignore_index=True)
    smoothed = tail.ewm(alpha=1 / period, adjust=False).mean()

    result = nan_series.copy()
    result.iloc[2 * period - 1:] = smoothed.values
    return result


def weekly_resample(daily_df):
    return daily_df.resample("W-FRI").agg({
        "Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum",
    }).dropna()


def monthly_resample(daily_df):
    return daily_df.resample("ME").agg({
        "Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum",
    }).dropna()


def mansfield_rs(stock_close, bench_close, lookback):
    """RSM = ((RSD_today / SMA(RSD, lookback)) - 1) * 100, RSD = stock/benchmark ratio.
    stock_close and bench_close must be aligned (same index) pandas Series."""
    aligned = pd.concat([stock_close, bench_close], axis=1, join="inner").dropna()
    if len(aligned) < lookback + 1:
        return None
    ratio = aligned.iloc[:, 0] / aligned.iloc[:, 1]
    sma = ratio.rolling(lookback).mean()
    if pd.isna(sma.iloc[-1]) or sma.iloc[-1] == 0:
        return None
    rsm = ((ratio.iloc[-1] / sma.iloc[-1]) - 1) * 100
    return round(float(rsm), 1)


def true_range(ohlc_df, first_bar_high_low=True):
    """True Range per bar. Bar 0 has no previous close: with
    `first_bar_high_low` it is that bar's High-Low (Pine's ta.tr(true), which
    ta.atr uses), otherwise NaN (Pine's plain ta.tr)."""
    high, low, close = ohlc_df["High"], ohlc_df["Low"], ohlc_df["Close"]
    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)   # skips NaN, so bar 0 is High-Low
    if not first_bar_high_low and len(tr):
        tr.iloc[0] = np.nan
    return tr


def compute_atr(ohlc_df, length=14):
    """TradingView's ta.atr: Wilder's RMA (alpha=1/length) of True Range, where
    bar 0's TR is its High-Low and the RMA is seeded with the plain mean of the
    first `length` TRs (bars 0..length-1), so the first ATR lands on bar
    length-1.

    Until 2026-10-23 this dropped bar 0 and seeded from bars 1..length, RSI's
    convention -- right for RSI (ta.change is na on bar 0) but not for ta.atr.
    The two converge (2% apart at 30 bars, 0.26% at 60, nothing by 120), so it
    only mattered on short histories. The weekly VStop needs 52 bars before it is
    shown at all (VSTOP_MIN_HISTORY_WEEKS), and at 60 its last flip landed on a
    different week from TradingView's in 1 of 40 synthetic series (15 of 40 at 30
    bars), through this seed and the warm-up compute_vstop_tv now also follows.
    checks/test_tv_parity.py compares bar by bar against a port of the Pine
    built-ins."""
    tr = true_range(ohlc_df)
    if len(tr) < length:
        return pd.Series(np.nan, index=ohlc_df.index)
    seed = tr.iloc[:length].mean()
    tail = pd.concat([pd.Series([seed]), tr.iloc[length:]], ignore_index=True)
    smoothed_tail = tail.ewm(alpha=1 / length, adjust=False).mean()
    result = pd.Series(np.nan, index=ohlc_df.index)
    result.iloc[length - 1:] = smoothed_tail.values
    return result


def compute_vstop(ohlc_df, length=VSTOP_LENGTH, factor=VSTOP_FACTOR):
    """J. Welles Wilder's Volatility Stop (stop-and-reverse, ATR-based),
    matching TradingView's built-in 'Volatility Stop' indicator defaults.

    Returns (vstop_series, direction_series). direction is 1 (uptrend) or
    -1 (downtrend). The first bar with a valid ATR starts in an assumed
    uptrend (matches the convention used by the stock-indicators library,
    since Wilder's original method has no way to know the 'true' prior
    trend at the very first usable bar).
    """
    atr = compute_atr(ohlc_df, length)
    close = ohlc_df["Close"]
    n = len(ohlc_df)

    vstop = pd.Series(index=ohlc_df.index, dtype=float)
    direction = pd.Series(index=ohlc_df.index, dtype=float)  # float so NaN works before start

    first_valid = atr.first_valid_index()
    if first_valid is None:
        return vstop, direction

    start_pos = ohlc_df.index.get_loc(first_valid)
    direction.iloc[start_pos] = 1
    vstop.iloc[start_pos] = close.iloc[start_pos] - factor * atr.iloc[start_pos]

    for i in range(start_pos + 1, n):
        prev_stop = vstop.iloc[i - 1]
        prev_dir = direction.iloc[i - 1]
        c = close.iloc[i]
        a = atr.iloc[i]
        if pd.isna(a):
            direction.iloc[i] = prev_dir
            vstop.iloc[i] = prev_stop
            continue

        if prev_dir == 1:
            candidate = c - factor * a
            new_stop = max(prev_stop, candidate)
            if c < new_stop:
                direction.iloc[i] = -1
                vstop.iloc[i] = c + factor * a
            else:
                direction.iloc[i] = 1
                vstop.iloc[i] = new_stop
        else:
            candidate = c + factor * a
            new_stop = min(prev_stop, candidate)
            if c > new_stop:
                direction.iloc[i] = 1
                vstop.iloc[i] = c - factor * a
            else:
                direction.iloc[i] = -1
                vstop.iloc[i] = new_stop

    return vstop, direction


def compute_vstop_tv(ohlc_df, length=VSTOP_LENGTH, factor=VSTOP_FACTOR):
    """Exact port of TradingView's built-in 'Volatility Stop' indicator
    (Pine v6 `volStop`, Source=close hard-coded, Length/Multiplier from
    settings). This is the primary engine (vstop_mode="tv"); the legacy
    compute_vstop() above remains available as vstop_mode="app".

    Differences vs the legacy engine that make it match TradingView:
      * The stop anchors to the running max/min of close SINCE the last
        stop-and-reverse flip (not the current close), so a stop keeps
        ratcheting with the trend instead of freezing at the flip price.
      * On a flip the running max/min reset to the current close, so the
        new stop starts right at close +/- factor*ATR and re-ratchets.
      * ATR is Pine's ta.atr (Wilder RMA seeded with the SMA of the first
        `length` true ranges, bar 0's being its High-Low) -- compute_atr().
      * Before the ATR exists the stop runs on the plain True Range, from bar 0,
        as Pine's nz(atr * factor, ta.tr) does.

    Returns (vstop_series, direction_series) with the same 1/-1 direction
    convention as compute_vstop(), so downstream flip/Up/Down logic is
    shared.
    """
    atr = compute_atr(ohlc_df, length) * factor
    # Pine: atrM = nz(ta.atr(len) * factor, ta.tr). Until the ATR exists the stop
    # runs on the bar's plain True Range (na on bar 0), so the state machine
    # starts on bar 0 -- not, as it did until 2026-10-23, on the first bar with
    # an ATR. On a short history (a recent listing) the flip dates then differ
    # from TradingView's; see compute_atr.
    tr_plain = true_range(ohlc_df, first_bar_high_low=False).to_numpy(dtype=float)
    close = ohlc_df["Close"].to_numpy(dtype=float)
    atr_np = atr.to_numpy(dtype=float)
    n = len(ohlc_df)

    vstop = np.full(n, np.nan)
    direction = np.full(n, np.nan)

    rmax = rmin = None
    stop = np.nan
    uptrend = True        # nz(uptrend[1], true)

    for i in range(n):
        src = close[i]
        if np.isnan(src):
            continue      # Pine: `if not na(src)`
        a = atr_np[i] if not np.isnan(atr_np[i]) else tr_plain[i]

        if rmax is None:  # `var max = src`, `var min = src` on the first bar
            rmax = rmin = src
        prev_uptrend = uptrend
        rmax = max(rmax, src)
        rmin = min(rmin, src)

        # stop := nz(uptrend ? max(stop, max - atrM) : min(stop, min + atrM), src)
        # Pine's math.max/min return na when either side is na -- on bar 0
        # (no stop yet, and ta.tr is na) the stop therefore starts at the close.
        if np.isnan(stop) or np.isnan(a):
            stop = src
        elif prev_uptrend:
            stop = max(stop, rmax - a)
        else:
            stop = min(stop, rmin + a)

        # Trend is read off the stop JUST ratcheted, as Pine's volStop does:
        #     uptrend := src - stop >= 0.0
        # This used to test `src - prev_stop` before ratcheting. Because the stop
        # only ever moves in the trend's favour, that test is more forgiving: a
        # close between the old stop and the ratcheted one stayed "Up" while
        # holding a stop ABOVE the close, a state a stop-and-reverse can't be
        # in, and the flip landed a bar late. The flip DATE feeds
        # vstop_weekly_weeks_since_change, tech_uptrend and the auto-flag, and on
        # synthetic series it was off by up to 10 weeks.
        uptrend = (src - stop) >= 0.0

        if uptrend != prev_uptrend:
            rmax = rmin = src
            stop = (rmax - a) if uptrend else (rmin + a)

        vstop[i] = stop
        direction[i] = 1 if uptrend else -1

    return pd.Series(vstop, index=ohlc_df.index), pd.Series(direction, index=ohlc_df.index)


def volume_stats(daily_volume):
    """Average and MEDIAN daily volume over the last 10, 20 and 100 sessions
    (None where there is not enough history).

    The averages are the "Vol 10D/20D/100D" columns. Every volume TEST (Trend's
    Strong, Tech Uptrend, Vol Trend) compares the medians instead: a results-day
    spike lifts a 100-day mean for five months. On 2026-10-04 one ticker's last
    10 sessions traded a normal ~30k a day against a 100-day mean of 288k and a
    median of 93k, and 15 of 31 Uptrends failed Tech Uptrend on volume alone,
    nearly all small Indian names, whose volume is the spikiest. A median also
    shrugs off today's half-finished session during market hours."""
    v = daily_volume.dropna()
    n = len(v)

    def _stat(days, how):
        if n < days:
            return None
        tail = v.tail(days)
        return round(float(tail.median() if how == "median" else tail.mean()))

    return {
        "avg_volume_10d": _stat(10, "mean"), "avg_volume_20d": _stat(20, "mean"),
        "avg_volume_100d": _stat(100, "mean"),
        "median_volume_10d": _stat(10, "median"), "median_volume_100d": _stat(100, "median"),
    }


def classify_volume_trend(volume_10d, volume_100d, explode_ratio, decline_ratio):
    """Vol Trend: "Exploding" / "In-line" / "Declining" from the 10D-vs-100D
    median volume ratio, or None without data."""
    if volume_10d is None or not volume_100d:
        return None
    ratio = volume_10d / volume_100d
    if ratio >= explode_ratio:
        return "Exploding"
    if ratio <= decline_ratio:
        return "Declining"
    return "In-line"


def round_price(v):
    """A price LEVEL as stored on the row: at least 2 decimals, and at least 4
    significant figures (5.0197 -> 5.02, 0.5123 -> 0.5123, 1234.567 -> 1234.57).

    These were rounded to 1 decimal, which on a low-priced stock hid the very
    relationships the row is read for: a close of 5.0197 under a true 200-day
    SMA of 5.0396 stored as 5.0 and 5.0, so the user rule "Last Close < 200
    DSMA" compared 5.0 < 5.0 and never fired (and below_200 / crossed_below_200,
    which compared the unrounded close with the rounded SMA, read False too).
    The flags are now computed from the unrounded series; this keeps the stored
    levels precise enough that a rule comparing two of them agrees."""
    if v is None:
        return None
    v = float(v)
    if not math.isfinite(v) or v == 0:
        return v
    return round(v, max(2, 3 - math.floor(math.log10(abs(v)))))


def compute_tech_uptrend(close, vstop, vstop_direction, weeks_since, ema_slow,
                         vol_10d, vol_100d, min_weeks, vol_ratio):
    """Tech Uptrend: (1 or 0, detail). Yes only if ALL of: the close is above
    the weekly VStop, the VStop points Up and has held for MORE than
    `min_weeks` weeks, the close is above the slow WEMA, and the 10D median
    volume is MORE than `vol_ratio` times the 100D median.

    Takes UNROUNDED prices. The row's vstop_weekly and ema40 are rounded
    (round_price; until 2026-11-22 to 0.1, which was up to 1% off on a 5-unit
    stock), and a test against a rounded level can still flip at the margin. The VStop direction is tested in its own right: "close above the
    stop" implies Up only while the stop includes the forming week
    (vstop_include_incomplete_week) -- with completed weeks only, this week's
    close can sit above last week's DOWN stop."""
    detail = {"close": close, "vstop": vstop, "vstop_direction": vstop_direction,
              "weeks_since": weeks_since, "ema_slow": ema_slow, "vol_10d": vol_10d,
              "vol_100d": vol_100d, "min_weeks": min_weeks, "vol_ratio": vol_ratio}
    if None in (close, vstop, vstop_direction, weeks_since, ema_slow, vol_10d, vol_100d):
        detail["passed"] = None
        return 0, detail
    detail["passed"] = passed = {
        "above_vstop": close > vstop,
        "vstop_up": vstop_direction == "Up",
        "held": weeks_since > min_weeks,
        "above_slow": close > ema_slow,
        "volume": vol_10d > vol_ratio * vol_100d,
    }
    return int(all(passed.values())), detail


def compute_trend(last_close, ema_slow_series, rs_weekly, week52_high, week52_low,
                   volume_10d, volume_100d, slope_lookback,
                   near_high_low_pct=0.10, volume_ratio=1.0, ema_fast=None,
                   rs_neutral=1.0, ma_neutral_pct=0.5, slope_neutral_pct=0.05):
    """Returns (trend_label, trend_rank) -- a 5-level trend read:
    "Strong Uptrend" / "Uptrend" / "Mixed" / "Downtrend" / "Strong Downtrend"
    (trend_rank: 5/4/3/2/1, for numeric sort/filter use).

    Direction is a hard AND across up to 4 conditions -- "Uptrend" requires
    ALL of the following that are evaluable (no partial credit, no majority
    vote):
      1. price above the slow WEMA
      2. the WEMA's own regression slope over `slope_lookback` weeks is
         rising (a least-squares fit, not a raw two-point diff -- see note
         below)
      3. fast WEMA above slow WEMA (e.g. 10 WEMA > 40 WEMA) -- moving-average
         alignment, required whenever `ema_fast` is supplied
      4. Mansfield RS vs the benchmark is positive, if available
    "Downtrend" is the mirror image (all 4 conditions bearish). Anything
    short of unanimous either way is "Mixed": Uptrend must still be fully
    earned, but a split is not reported as a Downtrend either. It used to be:
    on 2026-10-03, 16 of 124 tickers with 2-3 of the 4 conditions bullish read
    Downtrend -- 9 of them only because RS was negative while price sat above a
    rising 40W with 10W > 40W -- so Signal called them "Avoid" while the TA
    Rules flowchart said Maintain/Add for 10 of them. RS is the only condition
    that can be skipped (when there isn't enough history yet for the RS
    lookback) -- when skipped, only the remaining 3 need to unanimously agree.
    Mixed is never "Strong".

    Neutral bands (owner, 2026-10-04): a condition too close to call does not
    vote -- RS within +-`rs_neutral`, the fast WEMA within `ma_neutral_pct`% of
    the slow one, the slow WEMA's slope within `slope_neutral_pct`% of its value
    per week. Uptrend/Downtrend still need at least 3 voting conditions, all
    agreeing, so a stock whose averages are flat AND converged (only 2 votes) is
    Mixed. Price vs the slow WEMA always votes: it is the anchor, read at the
    current price. Before this, an RS of -0.1 turned an otherwise clear Uptrend
    Mixed, and a 10W 0.07% under the 40W counted as bearish alignment.

    Strength ("Strong" prefix) requires BOTH of:
      - price within `near_high_low_pct` of its trailing 52-week high (for an
        uptrend) or 52-week low (for a downtrend) -- i.e. the move has real
        extension. Default 0.10 = within 10%.
      - 10-day MEDIAN volume >= `volume_ratio` times the 100-day median --
        i.e. recent activity is elevated, not drying up. Default 1.0 = just
        needs to be higher, no minimum multiple.
    Both must agree for "Strong"; otherwise it's just Uptrend/Downtrend.
    These two thresholds are this column's OWN parameters -- independent of
    the similarly-shaped ratios used by the Vol Trend and Tech Uptrend
    columns (see DEFAULT_SETTINGS), so tuning one never moves the others.

    Using a regression slope (not a 2-point endpoint diff) for the WEMA
    direction matters for volatile movers: a violent spike-and-fade (e.g. a
    short squeeze) keeps a longer-window endpoint diff positive for weeks
    after the MA has already turned down, since the old spike still
    outweighs the new decline. A short regression window reads the MA's
    *current* direction instead.

    This is still a simplified, fully mechanical read -- a genuine
    multi-factor stage/trend indicator would also weigh momentum and beta --
    so treat it as a sort/filter aid, not a precise signal. Returns
    (trend_label, trend_rank, detail) where `detail` is a dict of the
    individual condition booleans and raw numbers behind the label, meant
    for building a "why" tooltip. Returns (None, None, None) if there isn't
    enough weekly history yet.
    """
    n = len(ema_slow_series)
    if n < slope_lookback + 1:
        return None, None, None
    window = ema_slow_series.iloc[-(slope_lookback + 1):]
    if window.isna().any():
        return None, None, None
    x = np.arange(len(window))
    slope = np.polyfit(x, window.values, 1)[0]
    last_ma = window.iloc[-1]

    price_above_ma = last_close > last_ma
    slope_rising = slope > 0
    ema_aligned = (ema_fast > last_ma) if ema_fast is not None else None
    rs_positive = (rs_weekly > 0) if rs_weekly is not None else None
    slope_neutral = bool(last_ma and abs(slope / last_ma * 100) < slope_neutral_pct)
    ma_neutral = bool(ema_fast is not None and last_ma and abs(ema_fast / last_ma - 1) * 100 < ma_neutral_pct)
    rs_neutral_now = bool(rs_weekly is not None and abs(rs_weekly) < rs_neutral)

    votes = [price_above_ma]
    if not slope_neutral:
        votes.append(slope_rising)
    if ema_aligned is not None and not ma_neutral:
        votes.append(ema_aligned)
    if rs_positive is not None and not rs_neutral_now:
        votes.append(rs_positive)

    if len(votes) >= 3 and all(votes):
        direction = "Uptrend"
    elif len(votes) >= 3 and not any(votes):
        direction = "Downtrend"
    else:
        # Not unanimous either way -- see the docstring for why this is its
        # own state rather than Downtrend.
        direction = "Mixed"

    near_high = week52_high is not None and week52_high > 0 and last_close >= week52_high * (1 - near_high_low_pct)
    near_low = week52_low is not None and week52_low > 0 and last_close <= week52_low * (1 + near_high_low_pct)
    volume_rising = (
        volume_10d is not None and volume_100d is not None and volume_10d >= volume_ratio * volume_100d
    )
    near_high_low_relevant = {"Uptrend": near_high, "Downtrend": near_low}.get(direction)

    if direction == "Uptrend":
        strong = near_high and volume_rising
        label, rank = ("Strong Uptrend" if strong else "Uptrend"), (5 if strong else 4)
    elif direction == "Downtrend":
        strong = near_low and volume_rising
        label, rank = ("Strong Downtrend" if strong else "Downtrend"), (1 if strong else 2)
    else:
        strong = False
        label, rank = "Mixed", 3

    detail = {
        "direction": direction,
        "strong": strong,
        "last_close": last_close,
        "last_ma": round(float(last_ma), 2),
        "slope": round(float(slope), 4),
        "price_above_ma": price_above_ma,
        "slope_rising": slope_rising,
        "ema_fast": ema_fast,
        "ema_aligned": ema_aligned,
        "rs_weekly": rs_weekly,
        "rs_positive": rs_positive,
        "week52_high": week52_high,
        "week52_low": week52_low,
        "near_high_low_pass": near_high_low_relevant,
        "near_high_low_pct": near_high_low_pct,
        "volume_10d": volume_10d,
        "volume_100d": volume_100d,
        "volume_basis": "median",
        "volume_rising": volume_rising,
        "volume_ratio": volume_ratio,
        "slope_neutral": slope_neutral,
        "ma_neutral": ma_neutral,
        "rs_neutral": rs_neutral_now,
        "votes": len(votes),
    }
    return label, rank, detail


# TA Rules outcomes, exactly as the flowchart words them. Best-first,
# which is also filters.CATEGORICAL_METRICS' declaration (sort) order.
TA_RULES_OUTCOMES = (
    "Bullish Signal", "Maintain/Add", "Wait/Watch",
    "Momentum Fading", "Be Cautious", "Exit",
)


def completed_weekly_bars(weekly, ticker, now=None):
    """`weekly` minus its trailing bar when that week is still forming.

    A W-FRI bar is complete once its Friday is past in the exchange's own
    timezone, or it IS that Friday and the session has settled. Deliberately
    not the VStop test (is the Friday label a printed trading day?): that one
    never releases a week whose Friday is a holiday, and it counts a Friday
    bar as complete while Friday's session is still trading."""
    if weekly is None or len(weekly) == 0:
        return weekly
    now = now or datetime.now(ZoneInfo("UTC"))
    tz = EXCHANGE_SESSIONS[exchange_session(ticker)][0]
    local_today = now.astimezone(ZoneInfo(tz)).date()
    friday = weekly.index[-1].date()
    if friday > local_today or (friday == local_today and forming_session_date(ticker, now) is not None):
        return weekly.iloc[:-1]
    return weekly


def find_sr_zones(weekly, pivot_weeks=3, reaction_pct=8.0, reaction_weeks=8,
                  zone_pct=3.0, min_touches=2):
    """Support/resistance zones from weekly WICKS: prices where the stock turned
    around at least `min_touches` times.

    A swing high is a week whose High tops the +/- `pivot_weeks` weeks around
    it (strictly above the earlier ones, so a flat double-top week pair counts
    once) and after which price RETREATED at least `reaction_pct` within
    `reaction_weeks` weeks. A swing low is the mirror image, with a REBOUND.
    Without the reaction test every sideways wiggle is a "level".

    Pivots within `zone_pct` of the lowest one in a group form a zone. Highs
    and lows count alike: a zone is not support or resistance by origin, only
    by which side of it price is on -- a broken ceiling that later holds as a
    floor is one level with more touches (role reversal).

    Returns [{"low", "high", "touches", "last_touch"}], lowest first."""
    n = len(weekly)
    if n < 2 * pivot_weeks + 2:
        return []
    highs = weekly["High"].to_numpy(dtype=float)
    lows = weekly["Low"].to_numpy(dtype=float)
    up, down = 1 + reaction_pct / 100, 1 - reaction_pct / 100
    pivots = []   # (price, bar position)
    # The last `pivot_weeks` bars can't be pivots yet: their right side hasn't
    # happened. So the breakout week can never create its own level.
    for i in range(pivot_weeks, n - pivot_weeks):
        before = slice(i - pivot_weeks, i)
        after = slice(i + 1, i + 1 + pivot_weeks)
        reaction = slice(i + 1, min(n, i + 1 + reaction_weeks))
        if (highs[i] > highs[before].max() and highs[i] >= highs[after].max()
                and lows[reaction].min() <= highs[i] * down):
            pivots.append((highs[i], i))
        if (lows[i] < lows[before].min() and lows[i] <= lows[after].min()
                and highs[reaction].max() >= lows[i] * up):
            pivots.append((lows[i], i))

    zones, group = [], []

    def _close_group():
        if len(group) >= min_touches:
            zones.append({
                "low": round(float(min(p for p, _ in group)), 2),
                "high": round(float(max(p for p, _ in group)), 2),
                "touches": len(group),
                "last_touch": weekly.index[max(i for _, i in group)].strftime("%Y-%m-%d"),
            })

    for price, i in sorted(pivots):
        if group and price > group[0][0] * (1 + zone_pct / 100):
            _close_group()
            group = []
        group.append((price, i))
    _close_group()
    return zones


def compute_ta_rules(close, ema_fast, ema_mid, ema_slow, zones, recent_closes,
                     converge_pct=3.0, break_pct=3.0, periods=(10, 20, 40)):
    """The TA Rules flowchart, node for node. All inputs are the LAST
    COMPLETED weekly bar: its close and the three WEMAs as of that week.

      EMAs converging?  (max - min of the 3 WEMAs <= converge_pct of the slow one)
        Yes -> broken support?     -> Exit
               broken resistance?  -> Bullish Signal
               else                -> Wait/Watch
        No  -> broken slow WEMA?   -> Exit
               broken mid WEMA?    -> Be Cautious
               broken fast WEMA?   -> Momentum Fading
               else                -> Maintain/Add

    "Broken" = the close is more than break_pct past the line. For an S/R zone
    it also needs one of `recent_closes` (the weeks just before this one) on
    the zone's other side: otherwise every zone from years ago that price now
    sits far below would read as broken support. No zones at all falls through
    to Wait/Watch, the chart's own No -> No path.

    Returns (verdict, detail) -- detail feeds glossary.ta_rules_tooltip."""
    buf = break_pct / 100
    spread_pct = (max(ema_fast, ema_mid, ema_slow) - min(ema_fast, ema_mid, ema_slow)) / ema_slow * 100
    converging = spread_pct <= converge_pct
    detail = {
        "close": round(float(close), 2),
        "ema_fast": round(float(ema_fast), 2),
        "ema_mid": round(float(ema_mid), 2),
        "ema_slow": round(float(ema_slow), 2),
        "periods": list(periods),
        "spread_pct": round(float(spread_pct), 2),
        "converge_pct": converge_pct,
        "break_pct": break_pct,
        "converging": converging,
    }

    if converging:
        broken_support = [z for z in zones if close < z["low"] * (1 - buf)
                          and any(c >= z["low"] for c in recent_closes)]
        broken_resistance = [z for z in zones if close > z["high"] * (1 + buf)
                             and any(c <= z["high"] for c in recent_closes)]
        below = [z for z in zones if z["low"] <= close]
        above = [z for z in zones if z["high"] >= close]
        detail.update({
            "zone_count": len(zones),
            "support": max(below, key=lambda z: z["low"]) if below else None,
            "resistance": min(above, key=lambda z: z["high"]) if above else None,
        })
        if broken_support:
            # The chart asks about support first, so a close that breaks both
            # a support and a resistance zone (a wild week) reads Exit.
            detail["decided_by"] = {"test": "support", "zone": max(broken_support, key=lambda z: z["low"])}
            return "Exit", detail
        if broken_resistance:
            detail["decided_by"] = {"test": "resistance", "zone": max(broken_resistance, key=lambda z: z["high"])}
            return "Bullish Signal", detail
        return "Wait/Watch", detail

    for name, ema, verdict in (("slow", ema_slow, "Exit"),
                               ("mid", ema_mid, "Be Cautious"),
                               ("fast", ema_fast, "Momentum Fading")):
        if close < ema * (1 - buf):
            detail["decided_by"] = {"test": name}
            return verdict, detail
    return "Maintain/Add", detail


def _fetch_info_with_retry(yf_t, ticker, attempts=3, base_delay=3):
    """yf.Ticker.info makes one HTTP request per ticker with no built-in retry --
    back-to-back calls across a full watchlist reliably trip Yahoo's rate limiter
    (429 Too Many Requests / 401 Invalid Crumb), especially from a shared/datacenter
    IP like Streamlit Cloud's. Retries with exponential backoff on those specific
    transient errors; gives up (returns {}) after exhausting attempts so callers
    keep their existing None-safe behavior.

    ALWAYS returns a dict. Under rate limiting yfinance does not always raise --
    it can hand back None instead, and that sailed straight through this
    function's only-catches-exceptions guard. detect_ticker_index then did
    info.get("currency") on None and took the whole Streamlit app down with
    "AttributeError: 'NoneType' object has no attribute 'get'" the moment
    someone added a ticker while Yahoo was throttling. The docstring already
    promised callers a dict; now the code actually keeps that promise."""
    for attempt in range(1, attempts + 1):
        try:
            info = yf_t.info
            return info if isinstance(info, dict) else {}
        except Exception as e:
            msg = str(e)
            if attempt < attempts and any(s in msg for s in ("Too Many Requests", "Rate limited", "Invalid Crumb", "401", "429")):
                time.sleep(base_delay * attempt)
                continue
            print(f"  [{ticker}] .info fetch failed: {e}")
            return {}
    return {}


def detect_ticker_index(ticker):
    """Best-effort, ONE-TIME index detection for a ticker that has no
    ticker_index.json entry yet, via a live yfinance .info lookup (reusing
    the same retry wrapper fetch_snapshot uses for company name/fundamentals).
    Returns (index_name, benchmark) or (None, None) if it can't be classified
    confidently -- callers fall back to the watchlist's registered benchmark
    in that case, same as before this feature existed, rather than guessing
    wrong and silently mis-benchmarking a ticker.

    Currency is checked before exchange code: it's the more stable signal
    (INR/USD), whereas yfinance's `exchange` field uses short, sometimes
    ambiguous codes (NSI/BSE for India; NMS/NYQ/NGM/ASE/PCX/BATS for the
    major US venues) that are only consulted as a fallback.
    """
    info = _fetch_info_with_retry(yf.Ticker(ticker), ticker)
    currency = (info.get("currency") or "").upper()
    exchange = (info.get("exchange") or "").upper()
    if currency == "INR" or exchange in ("NSI", "BSE"):
        return "Nifty 500", INDEX_DEFINITIONS["Nifty 500"]
    if currency == "USD" or exchange in ("NMS", "NYQ", "NGM", "ASE", "PCX", "BATS"):
        return "S&P 500", INDEX_DEFINITIONS["S&P 500"]
    return None, None


def assign_ticker_index_if_missing(ticker, ticker_index=None):
    """Returns this ticker's index assignment, detecting and persisting it
    the FIRST time it's ever seen and leaving it untouched on every call
    after that -- the "pick it once at setup, never auto-change it again"
    behavior. Pass an already-loaded `ticker_index` dict when assigning many
    tickers in a row (see backfill_ticker_indices) to avoid re-reading the
    file on every call; omit it for a one-off lookup."""
    owns_dict = ticker_index is None
    if owns_dict:
        ticker_index = load_ticker_index()
    existing = ticker_index.get(ticker)
    if existing:
        return existing
    index_name, benchmark = detect_ticker_index(ticker)
    if index_name is None:
        return None
    entry = {"index": index_name, "benchmark": benchmark}
    ticker_index[ticker] = entry
    if owns_dict:
        save_ticker_index(ticker_index)
    return entry


def backfill_ticker_indices(tickers):
    """Assigns an index to every ticker in `tickers` that doesn't already
    have one, in a single load/save pass (not one file write per ticker).
    Safe to call on every fetch_all_markets run -- already-assigned tickers
    are skipped without a network call, so steady-state cost is zero."""
    ticker_index = load_ticker_index()
    missing = [t for t in tickers if t not in ticker_index]
    if not missing:
        return
    for t in missing:
        assign_ticker_index_if_missing(t, ticker_index=ticker_index)
    save_ticker_index(ticker_index)


def _download_with_retries(all_tickers, period, attempts=3, timeout=90, wait=30):
    """Bulk yf.download() with a hard per-attempt timeout (yfinance/Yahoo can
    hang or stall with no native timeout of its own) and a retry-with-backoff
    loop, the same llm_util.call_with_timeout the LLM calls use. Raises the
    last error if all attempts fail, so a persistent outage fails the job
    clearly instead of hanging indefinitely or silently proceeding with
    partial/no data.

    call_with_timeout, not a ThreadPoolExecutor: the executor form abandoned a
    NON-daemon worker on timeout, which the interpreter joins at exit -- the
    exact hang llm_util.generate_with_timeout was fixed for on 2026-09-17.

    auto_adjust=False (owner, 2026-11-22): split-adjusted prices with dividends
    NOT back-adjusted, as TradingView's default chart, the breadth job, the
    performance job and market_lists download them. auto_adjust=True scaled
    every bar before each ex-dividend date down, so the table's 52-week high,
    averages, VStop and RS sat a little below TradingView's and below the
    breadth panel's own 200-day test for the same stock. The frame then also
    carries "Adj Close", which nothing here reads: every indicator uses Close."""
    from llm_util import call_with_timeout
    last_exc = None
    for attempt in range(1, attempts + 1):
        try:
            return call_with_timeout(
                lambda: yf.download(all_tickers, period=period, interval="1d",
                                    group_by="ticker", auto_adjust=False, progress=False, threads=True),
                timeout, name="yf.download",
            )
        except TimeoutError as e:
            # `e`'s own message, not a rebuilt one: call_with_timeout already
            # says "yf.download timed out after {timeout}s", and a timeout
            # raised by yfinance ITSELF (socket.timeout is TimeoutError since
            # 3.10) would otherwise be relabelled as having taken the full
            # budget it never used.
            last_exc = TimeoutError(f"{e} (attempt {attempt}/{attempts})")
        except Exception as e:
            last_exc = e
        print(f"  [yf.download attempt {attempt}/{attempts} failed] {last_exc}")
        if attempt < attempts:
            time.sleep(wait)
    raise last_exc


def _safe_fetch(fn, label=""):
    """Wraps a yfinance property call so a network error on one statement
    (cash_flow, income_stmt, balance_sheet) doesn't abort the others."""
    try:
        result = fn()
        return result if result is not None and not getattr(result, "empty", False) else None
    except Exception as e:
        print(f"  {label} fetch failed: {e}")
        return None


# Fewest daily bars fetch_snapshot will compute a row from. A ticker below it
# (typically a fresh listing) gets no row at all.
MIN_DAILY_BARS = 60
# How long a short-history record is trusted without being seen again. See
# merge_short_history for why it expires at all.
SHORT_HISTORY_EXPIRY_DAYS = 120


def merge_short_history(previous, fresh, per_market, watchlists, today=None):
    """Combine the snapshot's record of tickers skipped for having fewer than
    MIN_DAILY_BARS bars. Returns {ticker: {"bars": n, "seen": "YYYY-MM-DD"}}.

    WHY this exists: fetch_snapshot silently skips such a ticker, so it never
    gets a snapshot row, fill_snapshot_gaps has nothing to recover, and
    snapshot_is_usable -- which requires a row for every watchlist ticker --
    failed on every page load. From ~2026-08-17 one SME listing
    (1 bar on Yahoo), kept the "Data snapshot is out of date (settings, code,
    or watchlist changed...)" banner up for every visitor, for a reason the
    banner doesn't mention, so the banner stopped meaning anything. Recording the
    skip lets snapshot_is_usable tell "can't be computed yet" from "missing".

    Union, then prune -- so every writer (full refresh, scoped refresh,
    watchlist save, Refresh Data) can pass only what IT learned and nothing
    learned earlier is lost:
      - fresh entries override previous ones;
      - a ticker that now HAS a row is dropped (it has grown enough history);
      - a ticker no longer in any watchlist is dropped;
      - an entry not re-seen for SHORT_HISTORY_EXPIRY_DAYS is dropped. That
        valve matters: a record must not excuse a ticker forever. Past it, a
        still-rowless ticker counts as missing again and the banner comes
        back, which is the honest state."""
    today = today or datetime.now(ZoneInfo("America/New_York")).date()
    merged = dict(previous or {})
    merged.update(fresh or {})
    with_rows = {r.get("ticker") for rows in (per_market or {}).values() for r in rows}
    in_watchlists = {t for tickers in (watchlists or {}).values() for t in tickers}
    out = {}
    for t, rec in merged.items():
        if t in with_rows or t not in in_watchlists:
            continue
        seen = _parse_data_end((rec or {}).get("seen"))
        if seen is None or (today - seen).days > SHORT_HISTORY_EXPIRY_DAYS:
            continue
        out[t] = rec
    return out


# Regular-session close per exchange, in the exchange's own timezone, plus a
# settle margin before a closing print is trusted (refresh_market_breadth
# imports it as its SETTLE_MINUTES, so the two never differ).
EXCHANGE_SESSIONS = {
    "INDIA": ("Asia/Kolkata", 15, 30),
    "US": ("America/New_York", 16, 0),
}
SESSION_SETTLE_MINUTES = 30
# Index tickers carry no .NS/.BO suffix, so the suffix test alone would file
# the Nifty 500 benchmark under the US session.
INDIA_INDEX_TICKERS = {BENCHMARKS["INDIA"], "^NSEI", "^NSEBANK", "^BSESN"}


def exchange_session(ticker):
    """"INDIA" or "US" -- resolved off the ticker itself, same reasoning as
    get_exchange_label: .NS/.BO (and the India index tickers) are Indian
    listings whichever watchlist holds them, everything else is US-listed."""
    if ticker.endswith((".NS", ".BO")) or ticker in INDIA_INDEX_TICKERS:
        return "INDIA"
    return "US"


def forming_session_date(ticker, now=None):
    """The local date of this ticker's still-forming session, or None when its
    exchange has settled.

    One definition, shared by the two places that need it: drop_forming_daily_bars
    (which blanks such a bar out of a fetch) and reject_stale_rows (which must not
    prefer a STORED row that contains one). They used to disagree, because only
    the first existed -- see reject_stale_rows' completed_sessions_only note.
    """
    now = now or datetime.now(ZoneInfo("UTC"))
    tz, close_h, close_m = EXCHANGE_SESSIONS[exchange_session(ticker)]
    local_now = now.astimezone(ZoneInfo(tz))
    settled = local_now.replace(hour=close_h, minute=close_m, second=0, microsecond=0) \
        + timedelta(minutes=SESSION_SETTLE_MINUTES)
    return local_now.date() if local_now < settled else None


def drop_forming_daily_bars(raw, tickers, now=None):
    """Blank out each ticker's trailing daily bar when its exchange session is
    still open (or closed less than SESSION_SETTLE_MINUTES ago). Returns
    (raw, [tickers trimmed]); `raw` is the group_by="ticker" frame from
    _download_with_retries and is modified in place.

    WHY: the nightly alert and weekly wrap-up jobs are scheduled for 9 PM ET,
    before NSE opens at 23:45 ET, but GitHub starts them hours late -- they
    actually ran at ~01:45-02:15 ET all through 2026-09-07..13, mid-NSE-session.
    yfinance hands back the forming bar, so every India row was judged on a
    partial day (the 2026-09-11 01:42 ET snapshot already carried data_end
    2026-09-11 for all 31 India Invested rows). An edge-triggered alert can
    fire on an intraday cross that reverses by the close, and it never
    re-fires. Dropping the forming bar makes the job read the last COMPLETED
    session whenever it happens to run.

    Per ticker, not per frame: one download mixes exchanges (a US ticker can
    sit in the ^CRSLDX group), and the frame's union calendar has a row for
    today as soon as ANY ticker in it traded today. Only the dashboard's live
    view wants forming bars, so this is opt-in (see fetch_snapshot)."""
    now = now or datetime.now(ZoneInfo("UTC"))
    trimmed = []
    if raw is None or raw.empty:
        return raw, trimmed
    for t in tickers:
        if t not in raw.columns.get_level_values(0):
            continue
        last_idx = raw[t].dropna(how="all").index
        if len(last_idx) == 0:
            continue
        last = last_idx[-1]
        if last.date() == forming_session_date(t, now):
            raw.loc[last, t] = np.nan
            trimmed.append(t)
    return raw, trimmed


# How many days back fill_unpublished_daily_bars still looks for a blank bar
# (Yahoo keeps 5-minute bars for 60 days, but a blank older than a few days is
# not a publishing lag).
UNPUBLISHED_BAR_MAX_DAYS = 5


def _download_intraday(tickers, timeout=60):
    """The last 5 days of 5-minute bars for `tickers`, one bulk call under the
    same hard timeout as _download_with_retries, and on the same price basis
    (auto_adjust=False): a rebuilt bar must not be dividend-scaled when the
    daily bars around it are not."""
    from llm_util import call_with_timeout
    return call_with_timeout(
        lambda: yf.download(list(tickers), period="5d", interval="5m", group_by="ticker",
                            auto_adjust=False, progress=False, threads=True),
        timeout, name="yf.download intraday",
    )


def official_close(raw, t, info):
    """Use the quote's price as the close of a bar fill_unpublished_daily_bars
    rebuilt, when the quote is for that same session. NSE/BSE's official close
    is a volume-weighted average of the last half hour, not the last trade
    (Yahoo quoted 387.05 where the last 5-minute bar closed at 387.00); after
    the session the quote carries it. High/Low widen to include it. Returns
    True when the close was replaced."""
    price, when = (info or {}).get("regularMarketPrice"), (info or {}).get("regularMarketTime")
    rows = raw[t].dropna(how="all") if t in set(raw.columns.get_level_values(0)) else None
    if not price or not when or rows is None or rows.empty:
        return False
    last = rows.index[-1]
    tz = ZoneInfo(EXCHANGE_SESSIONS[exchange_session(t)][0])
    if datetime.fromtimestamp(int(when), tz).date() != last.date():
        return False
    price = float(price)
    raw.loc[last, (t, "Close")] = price
    if "High" in raw[t].columns and not pd.isna(raw.loc[last, (t, "High")]):
        raw.loc[last, (t, "High")] = max(float(raw.loc[last, (t, "High")]), price)
    if "Low" in raw[t].columns and not pd.isna(raw.loc[last, (t, "Low")]):
        raw.loc[last, (t, "Low")] = min(float(raw.loc[last, (t, "Low")]), price)
    return True


def fill_unpublished_daily_bars(raw, tickers, now=None, download=None):
    """Rebuild a ticker's trailing daily bar that Yahoo has not published yet
    from its 5-minute bars. Returns (raw, [tickers rebuilt]); `raw` is modified
    in place.

    WHY: Yahoo publishes some days' daily bars hours after the close. On
    2026-10-22 most NSE/BSE stocks' 22 Oct row still carried only Volume at
    01:40 UTC the next day (Open/High/Low/Close blank), while the quote and the
    5-minute bars had the whole session. Every consumer drops a row without a
    close, so the dashboard, the alert jobs and the research library's answers
    all read 21 Oct ("Sealmatic closed at 402 on 21 Oct") next to a P/E Yahoo
    had already moved to the 22 Oct price.

    Only a trailing row whose Close is blank, whose session has settled
    (forming_session_date: a forming bar is never filled, and with
    completed_sessions_only it was already blanked) and which is at most
    UNPUBLISHED_BAR_MAX_DAYS old. Open/High/Low/Close come from that local
    date's 5-minute bars; Yahoo's own daily volume is kept when it has one.
    fetch_snapshot then takes the close from the quote (official_close).
    No bars for that date (a holiday row, Yahoo without intraday data) or a
    failed download leaves the row as it was -- the old behaviour."""
    now = now or datetime.now(ZoneInfo("UTC"))
    rebuilt = []
    if raw is None or raw.empty or not isinstance(raw.columns, pd.MultiIndex):
        return raw, rebuilt
    present = set(raw.columns.get_level_values(0))
    todo = {}
    for t in tickers:
        if t not in present:
            continue
        rows = raw[t].dropna(how="all")
        if rows.empty or "Close" not in rows.columns or not pd.isna(rows["Close"].iloc[-1]):
            continue
        last = rows.index[-1]
        local_today = now.astimezone(ZoneInfo(EXCHANGE_SESSIONS[exchange_session(t)][0])).date()
        if last.date() == forming_session_date(t, now) or (local_today - last.date()).days > UNPUBLISHED_BAR_MAX_DAYS:
            continue
        todo[t] = last
    if not todo:
        return raw, rebuilt
    try:
        intra = (download or _download_intraday)(list(todo))
    except Exception as e:
        print(f"  [fill_unpublished_daily_bars] intraday download failed ({type(e).__name__}); "
              f"{len(todo)} unpublished bar(s) left out")
        return raw, rebuilt
    if intra is None or intra.empty:
        return raw, rebuilt
    for t, last in todo.items():
        if isinstance(intra.columns, pd.MultiIndex):
            if t not in set(intra.columns.get_level_values(0)):
                continue
            bars = intra[t]
        elif len(todo) == 1:
            bars = intra
        else:
            continue
        bars = bars.dropna(subset=["Close"])
        # The 5-minute index is in the exchange's own timezone, so .date() is the session's date.
        day = bars[[ts.date() == last.date() for ts in bars.index]]
        if day.empty:
            continue
        opens = day["Open"].dropna()
        values = {"Open": float(opens.iloc[0]) if len(opens) else float(day["Close"].iloc[0]),
                  "High": float(day["High"].max()), "Low": float(day["Low"].min()),
                  "Close": float(day["Close"].iloc[-1])}
        if "Volume" in raw[t].columns and pd.isna(raw.loc[last, (t, "Volume")]):
            values["Volume"] = float(day["Volume"].sum())
        for field, value in values.items():
            if field in raw[t].columns:
                raw.loc[last, (t, field)] = value
        rebuilt.append(t)
    return raw, rebuilt


def _statement_row(frame, row_name):
    """One statement row as a Series, NaNs dropped.

    yfinance sometimes hands back a frame with the SAME row label twice, and
    .loc on a duplicated label returns a DataFrame rather than a Series. Every
    downstream test then evaluates elementwise -- `eps_q.iloc[4] > 0` becomes a
    Series, and `if` on it raises "truth value of a Series is ambiguous". That
    raise is caught by fetch_snapshot's statements-block except, so the ticker
    silently loses ROCE, CFO/OP 5Y and both growth metrics at once, with only a
    log line to say so. Take the first occurrence, which is what a
    non-duplicated frame would have given.
    """
    row = frame.loc[row_name]
    if isinstance(row, pd.DataFrame):
        row = row.iloc[0]
    return row.dropna()


def _by_quarter(series):
    """{calendar quarter end "YYYY-MM-DD": value} for one statement row, each period filed under its
    nearest quarter end (quarterly_results.quarter_end, the News tab's quarterly charts' rule)."""
    out = {}
    for when, value in sorted(series.items(), key=lambda kv: pd.Timestamp(kv[0])):
        try:
            out[quarterly_results.quarter_end(pd.Timestamp(when).date())] = float(value)
        except (TypeError, ValueError):
            continue
    return out


def _newest_quarter(qinc):
    """The calendar quarter end of the statement's newest period that reports anything, or None."""
    ends = []
    for col in qinc.columns:
        try:
            if qinc[col].notna().any():
                ends.append(quarterly_results.quarter_end(pd.Timestamp(col).date()))
        except (TypeError, ValueError):
            continue
    return max(ends) if ends else None


def quarterly_eps_growth(qinc, profit_growth=None):
    """(Qtr EPS Growth %, basis) for the latest quarter of a quarterly income statement.

    basis "eps": diluted EPS against the SAME quarter a year earlier, found by its date. It used to be
    the 5th column Yahoo returned, and Yahoo leaves holes: on 2026-11-09 most Indian companies had no
    Sep '25 quarter, so Sep '26 was compared with Jun '25 -- 35 of 118 snapshot rows were a 15-month
    change shown as a year's.
    basis "profit" (owner, 2026-11-09): no comparable year-ago EPS -- that quarter is missing, or the
    diluted share count moved more than quarterly_results.SHARE_JUMP (Yahoo leaves an older quarter's
    EPS unadjusted for a bonus or split, so a 1:1 bonus read as EPS halving) -- so the quarter's profit
    growth (Yahoo's earningsQuarterlyGrowth, Qtr Profit Growth %) stands in. It then says nothing about
    dilution, which is why the basis is kept with it.
    (None, None): a loss or zero a year earlier (no percentage, as before), nothing to stand in, or no
    statement (`qinc` None: a failed fetch, which market_lookup.keep_previous fills from the stored row).
    Only the statement's newest quarter counts: a blank EPS there is not answered with an older quarter's."""
    if qinc is None or getattr(qinc, "empty", True):
        return None, None
    eps = _by_quarter(_statement_row(qinc, "Diluted EPS")) if "Diluted EPS" in qinc.index else {}
    latest = _newest_quarter(qinc)
    if latest in eps:
        base = quarterly_results.shift(latest, -4)
        shares = (_by_quarter(_statement_row(qinc, "Diluted Average Shares"))
                  if "Diluted Average Shares" in qinc.index else {})
        if base in eps and not quarterly_results.share_jump({"sh": shares.get(latest)}, {"sh": shares.get(base)}):
            if eps[base] > 0:
                return round((eps[latest] / eps[base] - 1) * 100, 1), "eps"
            return None, None
    if profit_growth is not None:
        return profit_growth, "profit"
    return None, None


def quarterly_ttm_growth(qinc, row_name):
    """Trailing-twelve-month growth % of one quarterly statement row: the latest 4 quarters against the
    4 before them, or None. All 8 must be consecutive calendar quarters: positions alone would sum
    across a quarter Yahoo left out (see quarterly_eps_growth)."""
    if qinc is None or getattr(qinc, "empty", True) or row_name not in qinc.index:
        return None
    by_q = _by_quarter(_statement_row(qinc, row_name))
    latest = _newest_quarter(qinc)
    if latest not in by_q:
        return None
    window = [by_q.get(quarterly_results.shift(latest, -i)) for i in range(8)]
    if any(v is None for v in window):
        return None
    recent, prior = sum(window[:4]), sum(window[4:])
    # A non-positive base makes percentage growth meaningless (and sign-flips it).
    if prior <= 0:
        return None
    return round((recent / prior - 1) * 100, 1)


def _roce_from_statements(inc, bs):
    """ROCE % = Operating Income / (Stockholders Equity + Long Term Debt), all
    from ONE fiscal year: the latest year that reports both equity and
    operating income. Returns None when it can't be computed honestly.

    Three failures in the version this replaces, each picking up numbers that
    looked real:
      - Every input was `.dropna().iloc[0]` on its own row, so a blank latest
        cell silently borrowed an OLDER year. Yahoo blanks Long Term Debt in
        the year a company pays it off (Total Debt that year is only current
        debt + leases), so one ticker was divided by FY2024's 1,143M of since-repaid
        notes, another by FY2025's 1,829M, a third by FY2023's 283M -- 11 of 122
        tickers in the 2026-09-14 data.
      - With no Long Term Debt row at all it fell back to Total Debt (short-term
        debt + leases), so the column mixed two definitions (6 tickers).
      - A missing equity row became 0.0, so capital employed collapsed to debt
        alone and a low-debt company showed a four-digit ROCE.
    Long Term Debt that is blank or absent at the chosen date counts as 0,
    which is what Yahoo's blanks mean in the cases above. A zero or negative
    capital employed (negative equity) gives None rather than a sign-flipped
    ratio."""
    if "Operating Income" not in inc.index or "Stockholders Equity" not in bs.index:
        return None
    equity_row = bs.loc["Stockholders Equity"]
    op_row = inc.loc["Operating Income"]
    # One ticker (2026-09-14) had FY2026 equity but no FY2026 operating income; the
    # old code paired that equity with FY2025 income.
    years = [d for d in bs.columns
             if d in inc.columns and pd.notna(equity_row.get(d)) and pd.notna(op_row.get(d))]
    if not years:
        return None
    year = max(years)
    equity = float(equity_row[year])
    debt = 0.0
    if "Long Term Debt" in bs.index and pd.notna(bs.loc["Long Term Debt"].get(year)):
        debt = float(bs.loc["Long Term Debt"][year])
    cap_emp = equity + debt
    if cap_emp <= 0:
        return None
    return round(float(op_row[year]) / cap_emp * 100, 1)


def fetch_snapshot(tickers, benchmark="SPY", period="5y", settings=None, completed_sessions_only=False,
                   short_history=None):
    """Returns (results list of dicts, as_of timestamp string) for one market's tickers.

    `short_history`, if given, is a dict filled with {ticker: {"bars", "seen"}}
    for every ticker skipped for having fewer than MIN_DAILY_BARS bars -- see
    merge_short_history. A ticker Yahoo returned nothing for is NOT recorded:
    that is a failed fetch, handled by fill_snapshot_gaps.

    completed_sessions_only drops each ticker's still-forming daily bar (see
    drop_forming_daily_bars) -- for the headless alert/wrap-up jobs, which must
    judge closes. The dashboard leaves it off so it keeps showing live prices."""
    settings = settings or load_settings()
    rsi_period = settings["rsi_period"]
    w_fast, w_mid, w_slow = settings["ema_weekly"]
    d_fast, d_mid, d_slow = settings["ema_daily"]
    rs_lb_daily = settings["rs_lookback_daily"]
    rs_lb_weekly = settings["rs_lookback_weekly"]
    rs_lb_monthly = settings["rs_lookback_monthly"]
    vstop_length = settings["vstop_length"]
    vstop_factor = settings["vstop_factor"]
    trend_slope_lookback = settings.get("trend_slope_lookback", 3)
    trend_near_high_low_pct = settings.get("trend_near_high_low_pct", 0.10)
    trend_volume_ratio = settings.get("trend_volume_ratio", 1.0)
    volume_explode_ratio = settings.get("volume_explode_ratio", 1.4)
    volume_decline_ratio = settings.get("volume_decline_ratio", 0.7)
    tech_uptrend_min_vstop_weeks = settings.get("tech_uptrend_min_vstop_weeks", 3)
    tech_uptrend_volume_ratio = settings.get("tech_uptrend_volume_ratio", 0.3)
    trend_rs_neutral = float(settings.get("trend_rs_neutral", 1.0))
    trend_ma_neutral_pct = float(settings.get("trend_ma_neutral_pct", 0.5))
    trend_slope_neutral_pct = float(settings.get("trend_slope_neutral_pct", 0.05))
    ta_converge_pct = float(settings.get("ta_converge_pct", 3.0))
    ta_break_pct = float(settings.get("ta_break_pct", 3.0))
    ta_sr_lookback_weeks = int(settings.get("ta_sr_lookback_weeks", 156))
    ta_sr_kwargs = {
        "pivot_weeks": int(settings.get("ta_sr_pivot_weeks", 3)),
        "reaction_pct": float(settings.get("ta_sr_reaction_pct", 8.0)),
        "reaction_weeks": int(settings.get("ta_sr_reaction_weeks", 8)),
        "zone_pct": float(settings.get("ta_sr_zone_pct", 3.0)),
        "min_touches": int(settings.get("ta_sr_min_touches", 2)),
    }
    ta_sr_recent_weeks = int(settings.get("ta_sr_recent_weeks", 13))

    if not tickers:
        return [], datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M ET")

    all_tickers = list(tickers) + [benchmark]
    raw = _download_with_retries(all_tickers, period)
    if completed_sessions_only:
        # Before the benchmark series below are derived, so RS and relative
        # returns compare completed sessions on both sides.
        raw, _forming = drop_forming_daily_bars(raw, all_tickers)
        if _forming:
            print(f"  [fetch_snapshot] dropped still-forming daily bar for {len(_forming)} ticker(s): "
                  f"{', '.join(_forming[:10])}{' ...' if len(_forming) > 10 else ''}")
    # After the forming bars are blanked, so only settled sessions are filled; the
    # benchmark too, so RS and relative returns compare the same days. A count
    # only: the research library's job prints nothing per ticker.
    raw, _rebuilt = fill_unpublished_daily_bars(raw, all_tickers)
    if _rebuilt:
        print(f"  [fetch_snapshot] rebuilt {len(_rebuilt)} daily bar(s) Yahoo had not published yet from 5-minute bars")
    # A demerger's overnight gap Yahoo left unadjusted (owner, 2026-11-09): every price before it is scaled
    # by the gap, as TradingView does, or the averages spanning it read a crash (price_gaps.py).
    raw, _gapped = price_gaps.adjust_download(raw, tickers)
    if _gapped:
        print(f"  [fetch_snapshot] back-adjusted {len(_gapped)} ticker(s) across a corporate-action gap")

    bench_daily = raw[benchmark]["Close"].dropna()
    bench_df = raw[benchmark].dropna(how="all")
    bench_weekly = weekly_resample(bench_df)["Close"]
    bench_monthly = monthly_resample(bench_df)["Close"]

    results = []

    for t in tickers:
        company_name = t
        # Yahoo's quoteType ("EQUITY", "ETF", ...): the news digest skips funds
        # (news_summary.is_fund), whose "news" was gold prices and macro talk.
        quote_type = None
        qtr_profit_growth = None
        qtr_revenue_growth = None
        qtr_eps_growth = qtr_eps_growth_basis = None
        eps_history_loaded = False
        # Assigned inside the statements try/except below; without a default
        # here a ticker whose statement fetch raises would NameError at
        # results.append instead of reporting blanks.
        ttm_profit_growth = ttm_revenue_growth = None
        roe = cfo_op_5yr = roce = None
        perf_1w = perf_ytd = perf_1m = perf_3m = perf_6m = perf_1y = perf_3y = None
        trailing_pe = forward_pe = pb_ratio = ev_ebitda = p_cashflow = reported_qtr = None
        # Reset too: market_cap is read inside the try below, so a ticker whose details fetch
        # raised would otherwise publish the previous ticker's market cap.
        market_cap = shares_outstanding = None
        # Reset per ticker like everything above. If yf.Ticker() below raised,
        # the statements block used to read the PREVIOUS ticker's object and
        # store that company's ROCE/growth figures under this symbol.
        yf_t = None
        info = {}
        try:
            yf_t = yf.Ticker(t)
            info = _fetch_info_with_retry(yf_t, t)
            company_name = info.get("longName") or info.get("shortName") or t
            quote_type = info.get("quoteType")
            # Yahoo's own YoY quarterly growth reads (this quarter vs. the
            # same quarter last year) -- returned as decimals (0.278 = 27.8%).
            earnings_growth = info.get("earningsQuarterlyGrowth")
            revenue_growth = info.get("revenueGrowth")

            trailing_pe = info.get("trailingPE")
            forward_pe = info.get("forwardPE")
            pb_ratio = info.get("priceToBook")
            ev_ebitda = info.get("enterpriseToEbitda")

            p_cashflow = None
            market_cap = info.get("marketCap") or info.get("nonDilutedMarketCap")
            # Shares outstanding, so the market cap can be taken at the screener's own close
            # (results.append): Yahoo's marketCap is at its live quote, which disagrees with
            # Last Close, and the research library's Q&A works out upside and IRR from it.
            shares_outstanding = info.get("sharesOutstanding") or info.get("impliedSharesOutstanding")
            ocf = info.get("operatingCashflow")
            if market_cap and ocf and ocf != 0:
                p_cashflow = round(market_cap / ocf, 2)

            reported_qtr = None
            mrq_ts = info.get("mostRecentQuarter")
            if mrq_ts:
                dt = datetime.fromtimestamp(mrq_ts)
                m, y = dt.month, dt.year
                if t.endswith(".NS") or t.endswith(".BO"):
                    q = "Q1" if m in (4, 5, 6) else "Q2" if m in (7, 8, 9) else "Q3" if m in (10, 11, 12) else "Q4"
                    fy = y if m > 3 else y - 1
                    reported_qtr = f"{q} FY{str(fy + 1)[-2:]}"
                else:
                    q = "Q1" if m in (1, 2, 3) else "Q2" if m in (4, 5, 6) else "Q3" if m in (7, 8, 9) else "Q4"
                    reported_qtr = f"{q} {y}"

            if earnings_growth is not None:
                qtr_profit_growth = round(earnings_growth * 100, 1)
            if revenue_growth is not None:
                qtr_revenue_growth = round(revenue_growth * 100, 1)

            raw_roe = info.get("returnOnEquity")
            if raw_roe is not None:
                roe = round(raw_roe * 100, 1)
        except Exception as e:
            print(f"  [{t}] Could not fetch company name: {e}")

        # Annual statements: each fetched independently so a timeout on one
        # doesn't zero out metrics computed from the others.
        try:
            if yf_t is None:
                raise RuntimeError("no yfinance Ticker object for this symbol")
            cf  = _safe_fetch(lambda: yf_t.cash_flow,    label=f"[{t}] cash_flow")
            inc = _safe_fetch(lambda: yf_t.income_stmt,   label=f"[{t}] income_stmt")
            bs  = _safe_fetch(lambda: yf_t.balance_sheet, label=f"[{t}] balance_sheet")
            qinc = _safe_fetch(lambda: yf_t.quarterly_income_stmt,
                               label=f"[{t}] quarterly_income_stmt")

            # Diluted EPS YoY for the most recent quarter. Unlike Yahoo's
            # earningsQuarterlyGrowth (which is net income, and drives
            # qtr_profit_growth above), this nets out share issuance -- profit
            # growth funded by a QIP or warrant conversion doesn't accrue per
            # share. The year-ago quarter is found by its DATE, and without a
            # comparable one the profit growth stands in (basis "profit") -- see
            # quarterly_eps_growth. eps_history_loaded: the statement came back,
            # so a blank here is the answer, not a failed fetch (keep_previous).
            qtr_eps_growth, qtr_eps_growth_basis = quarterly_eps_growth(qinc, qtr_profit_growth)
            eps_history_loaded = qinc is not None and not qinc.empty

            # Trailing-twelve-month growth: the last 4 quarters against the 4
            # before them. This is NOT the same number as qtr_profit_growth /
            # qtr_revenue_growth above, which are Yahoo's SINGLE-quarter YoY
            # reads -- one soft quarter swings those hard, while TTM averages
            # the seasonality out. The momentum scan specifies TTM, so
            # substituting the quarterly figure would quietly change the screen.
            #
            # Needs 8 consecutive quarters, and Yahoo returns only ~5 for every
            # ticker checked (US and India alike), so in practice BOTH of these
            # are None today. Kept because they are correct as written and light
            # up automatically if a deeper statement source is ever wired in;
            # the momentum-scan rule uses qtr_profit_growth/qtr_revenue_growth
            # (single-quarter YoY) as the working substitute meanwhile.
            #
            # None, never 0, when the history is short -- a missing
            # denominator must not read as "no growth".
            ttm_profit_growth = quarterly_ttm_growth(qinc, "Net Income")
            ttm_revenue_growth = quarterly_ttm_growth(qinc, "Total Revenue")

            if cf is not None and inc is not None:
                if "Operating Cash Flow" in cf.index and "Operating Income" in inc.index:
                    cfo_s = cf.loc["Operating Cash Flow"].dropna()
                    op_s  = inc.loc["Operating Income"].dropna()
                    dates = cfo_s.index.intersection(op_s.index).sort_values(ascending=False)[:5]
                    if len(dates) > 0:
                        op_sum = float(op_s.loc[dates].sum())
                        if op_sum != 0:
                            cfo_op_5yr = round(float(cfo_s.loc[dates].sum()) / op_sum, 2)

            if inc is not None and bs is not None:
                roce = _roce_from_statements(inc, bs)
        except Exception as e:
            print(f"  [{t}] Statement metrics failed: {e}")

        if t in _rebuilt:
            official_close(raw, t, info)
        try:
            df = raw[t].dropna(how="all")
            if df.empty:
                continue
            if len(df) < MIN_DAILY_BARS:
                if short_history is not None:
                    short_history[t] = {
                        "bars": int(len(df)),
                        "seen": datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d"),
                    }
                continue

            daily_close = df["Close"].dropna()

            def _perf(n):
                if len(daily_close) > n:
                    return round((float(daily_close.iloc[-1]) / float(daily_close.iloc[-n - 1]) - 1) * 100, 1)
                return None

            perf_1w = _perf(5)
            perf_1m = _perf(22)
            perf_3m = _perf(63)
            perf_6m = _perf(126)
            perf_1y = _perf(252)
            perf_3y = _perf(756)
            # Year to date: against the last close of the calendar year before the
            # latest bar's (not today's), so a run on 1 Jan before any session of the
            # new year still reports the year just ended. Blank for a listing with no
            # close in an earlier year.
            _prior = daily_close[daily_close.index.year < daily_close.index[-1].year]
            if len(_prior) and float(_prior.iloc[-1]):
                perf_ytd = round((float(daily_close.iloc[-1]) / float(_prior.iloc[-1]) - 1) * 100, 1)

            # RSI
            rsi14_daily_series = compute_rsi(daily_close, rsi_period)
            rsi14_daily = round(float(rsi14_daily_series.iloc[-1]), 1) if pd.notna(rsi14_daily_series.iloc[-1]) else None

            weekly = weekly_resample(df)
            rsi14_weekly = None
            if len(weekly) >= rsi_period + 1:
                rsi14_weekly_series = compute_rsi(weekly["Close"], rsi_period)
                if pd.notna(rsi14_weekly_series.iloc[-1]):
                    rsi14_weekly = round(float(rsi14_weekly_series.iloc[-1]), 1)

            monthly = monthly_resample(df)
            rsi14_monthly = None
            if len(monthly) >= rsi_period + 1:
                rsi14_monthly_series = compute_rsi(monthly["Close"], rsi_period)
                if pd.notna(rsi14_monthly_series.iloc[-1]):
                    rsi14_monthly = round(float(rsi14_monthly_series.iloc[-1]), 1)

            # Period-12 monthly RSI, kept SEPARATE from rsi14_monthly above:
            # the leaders scan specifies RSI 12M, and on ~60 monthly bars
            # a period change of 2 moves the reading by several points, so
            # reusing the period-14 value would quietly shift the screen.
            # rsi_period stays settings-driven; RSI_MONTHLY_12_PERIOD does not,
            # because it is pinned by the scan definition, not a preference.
            rsi12_monthly = None
            if len(monthly) >= RSI_MONTHLY_12_PERIOD + 1:
                rsi12_monthly_series = compute_rsi(monthly["Close"], RSI_MONTHLY_12_PERIOD)
                if pd.notna(rsi12_monthly_series.iloc[-1]):
                    rsi12_monthly = round(float(rsi12_monthly_series.iloc[-1]), 1)

            # ADX -- trend STRENGTH, direction-agnostic. Weekly period 14 and
            # monthly period 12, as the momentum and leaders scans
            # specify. compute_adx needs 2*period bars before it yields
            # anything, so it self-guards on short history and returns NaN.
            adx_weekly_14 = adx_monthly_12 = None
            adx_w_series = compute_adx(weekly, ADX_WEEKLY_PERIOD)
            if len(adx_w_series) and pd.notna(adx_w_series.iloc[-1]):
                adx_weekly_14 = round(float(adx_w_series.iloc[-1]), 1)
            adx_m_series = compute_adx(monthly, ADX_MONTHLY_PERIOD)
            if len(adx_m_series) and pd.notna(adx_m_series.iloc[-1]):
                adx_monthly_12 = round(float(adx_m_series.iloc[-1]), 1)

            # Weekly EMAs (fast/mid/slow, e.g. 10/20/40). `level_raw` keeps each
            # average UNROUNDED for the below_* flags (the row's own fields are
            # rounded for storage, see round_price).
            ema10 = ema20 = ema40 = None
            level_raw = {}
            crossed_below_10 = crossed_below_40 = False
            crossed_above_10 = crossed_above_40 = False
            ema40_series = None

            if len(weekly) >= w_slow + 1:
                ema10_series = weekly["Close"].ewm(span=w_fast, adjust=False).mean()
                ema20_series = weekly["Close"].ewm(span=w_mid, adjust=False).mean()
                ema40_series = weekly["Close"].ewm(span=w_slow, adjust=False).mean()
                level_raw["ema40"] = float(ema40_series.iloc[-1])

                last_close_w = weekly["Close"].iloc[-1]
                prev_close_w = weekly["Close"].iloc[-2]

                ema10 = round_price(ema10_series.iloc[-1])
                ema20 = round_price(ema20_series.iloc[-1])
                level_raw["ema10"] = float(ema10_series.iloc[-1])
                level_raw["ema20"] = float(ema20_series.iloc[-1])
                ema40 = round_price(ema40_series.iloc[-1])

                prev_ema10 = ema10_series.iloc[-2]
                prev_ema40 = ema40_series.iloc[-2]
                # Unrounded on both sides: against the ROUNDED level, a low-priced
                # close a hair under its EMA read as not crossed.
                cur_ema10 = float(ema10_series.iloc[-1])
                cur_ema40 = float(ema40_series.iloc[-1])

                crossed_below_10 = bool(prev_close_w >= prev_ema10 and last_close_w < cur_ema10)
                crossed_below_40 = bool(prev_close_w >= prev_ema40 and last_close_w < cur_ema40)
                crossed_above_10 = bool(prev_close_w < prev_ema10 and last_close_w >= cur_ema10)
                crossed_above_40 = bool(prev_close_w < prev_ema40 and last_close_w >= cur_ema40)
            elif len(weekly) >= w_mid + 1:
                ema10_series = weekly["Close"].ewm(span=w_fast, adjust=False).mean()
                ema20_series = weekly["Close"].ewm(span=w_mid, adjust=False).mean()
                ema10 = round_price(ema10_series.iloc[-1])
                ema20 = round_price(ema20_series.iloc[-1])
                level_raw["ema10"] = float(ema10_series.iloc[-1])
                level_raw["ema20"] = float(ema20_series.iloc[-1])

            # TA Rules (weekly EMA flowchart, see compute_ta_rules). Judged on the
            # last COMPLETED week only -- the flowchart reads weekly closes, and
            # a mid-week dip must not flip a holding to Exit. EMAs are causal,
            # so recomputing them on the completed bars gives exactly the
            # full-series values as of that week.
            ta_rules = ta_rules_detail = None
            weekly_done = completed_weekly_bars(weekly, t)
            if len(weekly_done) >= w_slow + 1:
                closes_w = weekly_done["Close"]
                ta_rules, ta_rules_detail = compute_ta_rules(
                    float(closes_w.iloc[-1]),
                    float(closes_w.ewm(span=w_fast, adjust=False).mean().iloc[-1]),
                    float(closes_w.ewm(span=w_mid, adjust=False).mean().iloc[-1]),
                    float(closes_w.ewm(span=w_slow, adjust=False).mean().iloc[-1]),
                    find_sr_zones(weekly_done.iloc[-ta_sr_lookback_weeks:], **ta_sr_kwargs),
                    closes_w.iloc[:-1].iloc[-ta_sr_recent_weeks:].tolist() if ta_sr_recent_weeks > 0 else [],
                    converge_pct=ta_converge_pct, break_pct=ta_break_pct,
                    periods=(w_fast, w_mid, w_slow),
                )
                ta_rules_detail["week"] = weekly_done.index[-1].strftime("%Y-%m-%d")

            # Daily SMAs (fast/mid/slow, e.g. 10/50/200)
            ema10_daily = ema50 = ema200 = None
            crossed_below_10_daily = crossed_above_10_daily = False
            crossed_below_50 = crossed_above_50 = False
            crossed_below_200 = crossed_above_200 = False

            if len(daily_close) >= d_fast + 1:
                ema10_daily_series = daily_close.rolling(window=d_fast, min_periods=1).mean()
                level_raw["ema10_daily"] = cur = float(ema10_daily_series.iloc[-1])
                ema10_daily = round_price(cur)
                prev_close_d0 = daily_close.iloc[-2]
                prev_ema10_daily = ema10_daily_series.iloc[-2]
                # Unrounded SMA (see round_price): a close a hair under it is below.
                crossed_below_10_daily = bool(prev_close_d0 >= prev_ema10_daily and daily_close.iloc[-1] < cur)
                crossed_above_10_daily = bool(prev_close_d0 < prev_ema10_daily and daily_close.iloc[-1] >= cur)
            if len(daily_close) >= d_mid + 1:
                ema50_series = daily_close.rolling(window=d_mid, min_periods=1).mean()
                level_raw["ema50"] = cur = float(ema50_series.iloc[-1])
                ema50 = round_price(cur)
                prev_close_d = daily_close.iloc[-2]
                prev_ema50 = ema50_series.iloc[-2]
                crossed_below_50 = bool(prev_close_d >= prev_ema50 and daily_close.iloc[-1] < cur)
                crossed_above_50 = bool(prev_close_d < prev_ema50 and daily_close.iloc[-1] >= cur)
            if len(daily_close) >= d_slow + 1:
                ema200_series = daily_close.rolling(window=d_slow, min_periods=1).mean()
                level_raw["ema200"] = cur = float(ema200_series.iloc[-1])
                ema200 = round_price(cur)
                prev_close_d2 = daily_close.iloc[-2]
                prev_ema200 = ema200_series.iloc[-2]
                crossed_below_200 = bool(prev_close_d2 >= prev_ema200 and daily_close.iloc[-1] < cur)
                crossed_above_200 = bool(prev_close_d2 < prev_ema200 and daily_close.iloc[-1] >= cur)

            # Mansfield RS (daily / weekly / monthly)
            monthly_close = monthly["Close"]
            rs_daily = mansfield_rs(daily_close, bench_daily, rs_lb_daily)
            rs_weekly = mansfield_rs(weekly["Close"], bench_weekly, rs_lb_weekly)
            rs_monthly = mansfield_rs(monthly_close, bench_monthly, rs_lb_monthly)

            # Weekly VStop (Volatility Stop)
            vstop_weekly = vstop_weekly_raw = None
            vstop_weekly_direction = None
            vstop_weekly_last_change = None
            vstop_weekly_weeks_since_change = None
            vstop_weekly_flipped = False

            # By default the VStop includes the trailing (in-progress) weekly
            # bar, matching TradingView's live Volatility Stop value. When
            # vstop_include_incomplete_week is off, only completed weekly bars
            # drive the VStop: a W-FRI bar whose Friday close hasn't actually
            # printed is incomplete (e.g. the Friday bar was missing from the
            # pull, or the trailing week is still forming). Its Close then
            # anchors to an earlier trading day and can falsely breach the
            # stop, flipping the stop-and-reverse. Trim any trailing bar(s)
            # whose Friday label is not a printed trading day.
            # RS/WEMA/RSI keep the full weekly series either way.
            weekly_complete = weekly
            if not settings.get("vstop_include_incomplete_week", True):
                daily_days = set(df.index.normalize())
                while len(weekly_complete) > 0 and weekly_complete.index[-1].normalize() not in daily_days:
                    weekly_complete = weekly_complete.iloc[:-1]

            if len(weekly_complete) >= max(vstop_length + 5, VSTOP_MIN_HISTORY_WEEKS):
                if settings.get("vstop_mode", "tv") == "app":
                    vstop_series, dir_series = compute_vstop(weekly_complete, length=vstop_length, factor=vstop_factor)
                else:
                    vstop_series, dir_series = compute_vstop_tv(weekly_complete, length=vstop_length, factor=vstop_factor)
                valid_dir = dir_series.dropna()
                if not valid_dir.empty:
                    vstop_weekly_raw = float(vstop_series.iloc[-1])
                    vstop_weekly = round_price(vstop_weekly_raw)
                    vstop_weekly_direction = "Up" if valid_dir.iloc[-1] == 1 else "Down"

                    flips = valid_dir[valid_dir.diff().fillna(0) != 0]
                    if not flips.empty:
                        last_change_idx = flips.index[-1]
                        vstop_weekly_last_change = last_change_idx.strftime("%Y-%m-%d")
                        weeks_since = valid_dir.index.get_loc(valid_dir.index[-1]) - valid_dir.index.get_loc(last_change_idx)
                        vstop_weekly_weeks_since_change = int(weeks_since)
                        vstop_weekly_flipped = bool(weeks_since == 0)
                    else:
                        # Never flipped inside the window: the trend has held
                        # for at least the whole valid series. This used to stay
                        # None, and tech_uptrend requires a non-None value, so
                        # the strongest possible trend (Up for 5 years) scored
                        # Tech Uptrend 0, showed a blank VStop Weeks Ago, and
                        # gave the auto-flag a bearish vote. The count is a lower
                        # bound; vstop_weekly_last_change stays None because no
                        # flip date exists, and the table renders it as "N+".
                        vstop_weekly_weeks_since_change = int(len(valid_dir) - 1)

            # Length-14 weekly VStop, for the momentum scan's "Close >=
            # VSTOP 14W 2". Rides the same engine and the same weekly_complete
            # frame as the length-10 stop above -- only the length differs --
            # so the incomplete-week trimming and the vstop_mode choice both
            # carry over rather than being re-decided here. Only the level is
            # kept; the scan tests price against it and needs nothing else.
            vstop_weekly_14 = None
            if len(weekly_complete) >= max(VSTOP_LENGTH_14W + 5, VSTOP_MIN_HISTORY_WEEKS):
                if settings.get("vstop_mode", "tv") == "app":
                    vstop14_series, _ = compute_vstop(
                        weekly_complete, length=VSTOP_LENGTH_14W, factor=vstop_factor)
                else:
                    vstop14_series, _ = compute_vstop_tv(
                        weekly_complete, length=VSTOP_LENGTH_14W, factor=vstop_factor)
                if pd.notna(vstop14_series.iloc[-1]):
                    vstop_weekly_14 = round_price(vstop14_series.iloc[-1])

            last_close = float(daily_close.iloc[-1])
            pct_change_1d = None
            if len(daily_close) >= 2 and daily_close.iloc[-2]:
                pct_change_1d = round(float((daily_close.iloc[-1] / daily_close.iloc[-2] - 1) * 100), 2)
            data_start = daily_close.index[0].strftime("%Y-%m-%d")
            data_end = daily_close.index[-1].strftime("%Y-%m-%d")
            data_end_age_days = (datetime.now().date() - daily_close.index[-1].date()).days

            daily_volume = df["Volume"].dropna()
            # The averages are the Vol 10D/20D/100D columns; the volume TESTS
            # (Trend's Strong, Tech Uptrend, Vol Trend) use the medians -- see
            # volume_stats. avg_volume_20d is the denominator of the Volume
            # Rocketing surge test (10D >= 1.3x 20D), deliberately a separate
            # short-window baseline: against 100 days a stock that has been
            # busy for a month already looks normal, which is exactly the move
            # that scan is trying to catch.
            _vs = volume_stats(daily_volume)
            avg_volume_10d, avg_volume_20d, avg_volume_100d = (
                _vs["avg_volume_10d"], _vs["avg_volume_20d"], _vs["avg_volume_100d"])
            median_volume_10d, median_volume_100d = _vs["median_volume_10d"], _vs["median_volume_100d"]

            # Share of the last year's VOLUME that changed hands above today's
            # close -- how much stock is underwater and liable to sell into a
            # rally. Complements breakout_window rather than duplicating it:
            # that measures the AGE of the nearest barrier, this measures the
            # WEIGHT of all of it. One ticker carried 10 confirmed pivots above
            # today and ~30% of a year's volume trapped, while another had 12
            # pivots above yet 0%, because all of its overhead predates the
            # window -- counting levels misleads, weighing recent supply does not.
            #
            # Pairs Close and Volume with a SINGLE dropna. daily_close (:967)
            # and daily_volume above are dropped independently, so a bar missing
            # one field shifts them relative to each other and would pair a
            # close with a different day's volume.
            overhead_supply = None
            close_vol = df[["Close", "Volume"]].dropna().tail(OVERHEAD_LOOKBACK)
            if len(close_vol) >= 2:
                vols = close_vol["Volume"].to_numpy()
                total_vol_window = vols.sum()
                # A window of entirely zero volume yields None, not 0 -- "no
                # data" and "no overhead" must stay distinguishable, same rule
                # as breakout_window's blue-sky sentinel.
                if total_vol_window > 0:
                    is_above = close_vol["Close"].to_numpy() > last_close
                    overhead_supply = round(float(vols[is_above].sum() / total_vol_window * 100), 1)

            volume_trend = classify_volume_trend(median_volume_10d, median_volume_100d,
                                                 volume_explode_ratio, volume_decline_ratio)

            net_volume_10d_dir = None
            net_volume_10d_ratio = None
            # Each session's volume, signed by that SAME session's close change.
            # This used to take tail(11) of daily_close and tail(10) of
            # daily_volume -- two independently dropna'd series -- and pair them
            # by position, so one bar missing a Volume shifted every volume onto
            # a neighbouring day's move (the hazard overhead_supply above already
            # guards against). Aligned by date instead: the previous close comes
            # from the close series itself, so a bar with no volume just drops
            # out of the window without disturbing its neighbours.
            _nv = pd.DataFrame({
                "close": df["Close"],
                "prev": daily_close.shift(1),
                "vol": df["Volume"],
            }).dropna().tail(10)
            if len(_nv) >= 10:
                net_vol = 0
                total_vol = 0
                for close_i, prev_i, vol in _nv[["close", "prev", "vol"]].itertuples(index=False):
                    total_vol += vol
                    if close_i > prev_i:
                        net_vol += vol
                    elif close_i < prev_i:
                        net_vol -= vol
                net_volume_10d_dir = "Positive" if net_vol > 0 else "Negative"
                if total_vol > 0:
                    net_volume_10d_ratio = round((net_vol / total_vol) * 100, 1)

            # 52-week high/low: intraday extremes over the trailing ~252 trading days
            window_252 = df.tail(252)
            # Unrounded for every test below (distance, Trend's near-high/low);
            # the row stores round_price of each.
            week52_high_raw = float(window_252["High"].max()) if window_252["High"].notna().any() else None
            week52_low_raw = float(window_252["Low"].min()) if window_252["Low"].notna().any() else None
            week52_high = round_price(week52_high_raw)
            week52_low = round_price(week52_low_raw)

            # Trading days since the 52-week high was SET. Distinguishes a name
            # breaking out right now (age 0-10) from one retesting a high set
            # months ago -- both otherwise look identical on 52WH Distance.
            #
            # Derived from the same window_252 frame and the same "High" column
            # week52_high comes from, so the two can never disagree about which
            # bar is the high. Positional argmax rather than idxmax: idxmax
            # returns a timestamp that would need a second lookup to turn into
            # an age, and is ambiguous if the index ever holds duplicates.
            # np.nanargmax returns the FIRST occurrence, so a high matched several
            # times reports the oldest -- stable run to run rather than
            # flip-flopping between equal bars. NaN-aware on purpose: .max()
            # above skips NaN, but plain np.argmax returns the first NaN's
            # position, so a row with a missing High (normal when one download
            # unions two exchanges' calendars) pointed the age at that row
            # instead of the high -- [10, 50, NaN, 20, 30] gave 2, not 3.
            week52_high_age = None
            highs_252 = window_252["High"]
            if highs_252.notna().any():
                week52_high_age = int(len(highs_252) - 1 - int(np.nanargmax(highs_252.to_numpy())))

            # Assigned conditionally below, unlike week52_high/low which always
            # get a value -- without these defaults a ticker missing the inputs
            # would NameError at the results.append rather than reporting blanks.
            week26_distance = week52_distance = breakout_window = None

            # 26-week high (~126 trading days), same intraday-High basis as the 52w figures.
            window_126 = df.tail(126)
            week26_high_raw = float(window_126["High"].max()) if window_126["High"].notna().any() else None

            # Distance BELOW the trailing high as a POSITIVE percent: 0 = at the
            # high, 12.5 = 12.5% below. Deliberately the opposite sign to the
            # "% Off 52W High" custom column (which is negative below the high),
            # so breakout rules read literally as "52WH Distance < 10". That
            # custom column is intentionally left alone.
            #
            # Clamped at 0: the highs used to be rounded to 1dp BEFORE this
            # subtraction, so a close sitting marginally above the rounded
            # high produced a tiny negative that rounded to -0.0 and rendered as
            # "-0.0%" -- a minus sign on a metric defined as always positive
            # (an India ticker hit exactly this). The unrounded highs are used
            # now, and the floor stays: a close cannot genuinely exceed its own
            # trailing intraday high, so 0 is the correct floor.
            if week26_high_raw:
                week26_distance = round(max(0.0, (week26_high_raw - last_close) / week26_high_raw * 100), 1)
            if week52_high_raw:
                week52_distance = round(max(0.0, (week52_high_raw - last_close) / week52_high_raw * 100), 1)

            # 5-year high and the distance below it, same intraday-High basis
            # and same clamped-positive convention as the 26w/52w pair above.
            # The whole frame IS the 5-year window -- fetch_snapshot requests
            # period="5y" -- so this is a plain max, not a tail() slice.
            #
            # Pairs with week52_high to separate "at a 1-year high" from "at a
            # 5-year high": a name whose 5Y high sits well above its 52W high
            # still has a multi-year ceiling overhead, which is the setup the
            # Breakout Horizon scan screens for.
            high_5y = high_5y_distance = None
            if df["High"].notna().any():
                high_5y_raw = float(df["High"].max())
                high_5y = round_price(high_5y_raw)
                if high_5y_raw:
                    high_5y_distance = round(max(0.0, (high_5y_raw - last_close) / high_5y_raw * 100), 1)

            # Age of the overhead resistance: trading days back to the level
            # price is now testing. A reading of 250 means price is back at a
            # level it last saw ~250 days ago, which is the breakout SETUP
            # these scans look for.
            #
            # A bar counts as overhead only if BOTH hold:
            #
            #   (a) it is a confirmed swing high -- its close is the highest
            #       over the +/-BREAKOUT_PIVOT_WIDTH bars around it, and
            #   (b) its close exceeds BREAKOUT_TOLERANCE (105% of today).
            #
            # (b) means a minor overshoot part-way through a base doesn't reset
            # the window: the walk-back runs past every close within the band
            # to the last real breach. One India ticker read 1 under the old rule
            # despite three years in a tight range; it reads 769 here. A close
            # BELOW today was never overhead, so it never stops the walk and is
            # already inside the window -- which is why the band's 97% floor
            # needs no code.
            #
            # (a) is what stops the metric referencing a bar that price merely
            # transited on the way DOWN. In a recovery through an old decline
            # every price on the way up was touched on the way down, so without
            # the pivot test the window drifts upward day after day and the
            # scans fire on a retracement with no base behind it. Measured over
            # the watchlist, 13 of the 18 scan-relevant windows landed on such
            # a bar, and the pivot test cuts day-to-day churn by about 65%
            # (2420 -> 838 jumps per 120 sessions) and re-firings with it.
            #
            # A corollary of (a): a brand-new high is not resistance until
            # BREAKOUT_PIVOT_WIDTH sessions confirm it. That is deliberate --
            # one India ticker peaked 7% above today just two sessions ago, which
            # the old rule treated as a wall (window 2) rather than as an
            # unfinished move; it now reads 293, its real base.
            #
            # Three things here are load-bearing:
            #
            #  1. The blue-sky test runs BEFORE any of this, so 0 keeps meaning
            #     "no prior close was ever this high" and nothing else. Testing
            #     the band first hands 0 to any name whose entire overhead sits
            #     within 5%, silently dropping it from every scan (one
            #     went 397 -> 0, plus 10 others).
            #  2. max() is the fallback when no bar satisfies (a) AND (b) --
            #     keep the strict answer rather than reporting 0. This is what
            #     holds those at 397 and 35. Consequence:
            #     the metric is NOT monotonic in the tolerance -- widening it
            #     past a ticker's highest overhead drops the value back to
            #     strict (one ticker: 16 at 3%, 1 at 5%).
            #  3. The lookback slice is applied AFTER dropping today's bar, so
            #     it covers BREAKOUT_LOOKBACK *prior* sessions.
            #
            # Positional numpy search rather than index.get_loc -- get_loc
            # returns a slice/array if the date index ever holds duplicates,
            # which would silently yield a wrong count.
            closes = daily_close.to_numpy()
            if len(closes) >= 2:
                today_close = closes[-1]
                prior_closes = closes[:-1][-BREAKOUT_LOOKBACK:]
                n_prior = len(prior_closes)
                at_or_above = np.nonzero(prior_closes >= today_close)[0]
                if not len(at_or_above):
                    breakout_window = 0
                else:
                    strict = n_prior - at_or_above[-1]

                    # Confirmed swing highs. The first and last PIVOT_WIDTH
                    # bars can't be evaluated (no full window either side), so
                    # they're excluded -- which is exactly the confirmation lag
                    # described above.
                    span = 2 * BREAKOUT_PIVOT_WIDTH + 1
                    tolerant = 0
                    if n_prior >= span:
                        windows = np.lib.stride_tricks.sliding_window_view(prior_closes, span)
                        inner = prior_closes[BREAKOUT_PIVOT_WIDTH:n_prior - BREAKOUT_PIVOT_WIDTH]
                        is_pivot = inner == windows.max(axis=1)
                        resistance = np.nonzero(
                            is_pivot & (inner > today_close * BREAKOUT_TOLERANCE)
                        )[0]
                        if len(resistance):
                            tolerant = n_prior - (resistance[-1] + BREAKOUT_PIVOT_WIDTH)

                    breakout_window = int(max(strict, tolerant))

            trend = trend_rank = trend_detail = None
            if ema40_series is not None:
                trend, trend_rank, trend_detail = compute_trend(
                    last_close, ema40_series, rs_weekly, week52_high_raw, week52_low_raw,
                    median_volume_10d, median_volume_100d, trend_slope_lookback,
                    near_high_low_pct=trend_near_high_low_pct, volume_ratio=trend_volume_ratio,
                    # Unrounded: the row's ema10 is rounded (round_price).
                    ema_fast=float(ema10_series.iloc[-1]),
                    rs_neutral=trend_rs_neutral, ma_neutral_pct=trend_ma_neutral_pct,
                    slope_neutral_pct=trend_slope_neutral_pct,
                )

            # Tech Uptrend (compute_tech_uptrend): close above an Up weekly VStop
            # that has held a while, above the slow WEMA, on volume that has not
            # dried up. Its OWN volume ratio, independent of Vol Trend's.
            tech_uptrend, tech_uptrend_detail = compute_tech_uptrend(
                last_close, vstop_weekly_raw, vstop_weekly_direction, vstop_weekly_weeks_since_change,
                float(ema40_series.iloc[-1]) if ema40_series is not None else None,
                median_volume_10d, median_volume_100d,
                tech_uptrend_min_vstop_weeks, tech_uptrend_volume_ratio,
            )

            # Weeks since the last 10w/30w WEEKLY golden cross (EMA10 crossing
            # UP through EMA30). None while EMA10 is not currently above EMA30
            # (i.e. no active golden-cross state), no crossover found yet, or
            # not enough weekly history. EMA30 is purpose-built here -- it is
            # NOT one of the configured weekly EMA periods (10/20/40).
            gc_weeks_10_30 = None
            if len(weekly) >= 31:
                ema10_w = weekly["Close"].ewm(span=10, adjust=False).mean()
                ema30_w = weekly["Close"].ewm(span=30, adjust=False).mean()
                crossed_up = (ema10_w > ema30_w) & (ema10_w.shift(1) <= ema30_w.shift(1))
                if bool(ema10_w.iloc[-1] > ema30_w.iloc[-1]) and crossed_up.any():
                    last_cross_pos = int(np.flatnonzero(crossed_up.to_numpy())[-1])
                    gc_weeks_10_30 = int(len(weekly) - 1 - last_cross_pos)

            # Same relative-return idea at 1 month and 6 months, for the
            # momentum and leaders scans. Uses the SAME trading-day offsets
            # as _perf() above (22 / 126) so "Perf 1M %" and this metric always
            # span the same window and can be reasoned about together.
            #
            # Both legs are measured over an INNER-JOINED calendar (the same
            # technique as mansfield_rs), not by slicing each series
            # positionally. The two series are dropna()'d independently and a
            # benchmark can be missing sessions the stock traded -- ^CRSLDX
            # runs 10 bars short of one India ticker over 5 years -- so counting 126
            # bars back on each lands on DIFFERENT dates (2026-02-05 vs
            # 2026-02-02 there) and silently compares mismatched windows. The
            # drift grows with the lookback. The 1-week leg below uses the same
            # aligned calendar.
            aligned_rel = pd.concat([daily_close, bench_daily], axis=1, join="inner").dropna()

            def _rel_ret(n):
                if len(aligned_rel) <= n:
                    return None
                stock_s = aligned_rel.iloc[:, 0]
                bench_s = aligned_rel.iloc[:, 1]
                try:
                    stock_r = float(stock_s.iloc[-1]) / float(stock_s.iloc[-n - 1]) - 1
                    bench_r = float(bench_s.iloc[-1]) / float(bench_s.iloc[-n - 1]) - 1
                except (ZeroDivisionError, IndexError):
                    return None
                return round((stock_r - bench_r) * 100, 1)

            # Relative 1-week return vs this ticker's OWN index benchmark (the
            # benchmark of its fetch group -- ^CRSLDX for Indian listings, SPY for
            # US): stock return minus benchmark return over the last 5 sessions.
            # Was named rel_ret_1w_n50 / labelled "vs Nifty 500" (see
            # filters.METRIC_RENAMES). Now on the same date-aligned calendar as
            # the 1M/6M legs; it used to slice each series positionally
            # (iloc[-6] on independently dropna'd closes), which lands on
            # different dates whenever the stock and benchmark have different
            # sessions in the last week.
            rel_ret_1d_index = _rel_ret(1)
            rel_ret_1w_index = _rel_ret(5)
            rel_ret_1m_index = _rel_ret(22)
            rel_ret_6m_index = _rel_ret(126)

            results.append({
                "ticker": t,
                "company_name": company_name,
                "quote_type": quote_type,
                "last_close": round_price(last_close),
                "pct_change_1d": pct_change_1d,
                "perf_1w": perf_1w,
                "perf_ytd": perf_ytd,
                "perf_1m": perf_1m,
                "perf_3m": perf_3m,
                "perf_6m": perf_6m,
                "perf_1y": perf_1y,
                "perf_3y": perf_3y,
                "qtr_profit_growth": qtr_profit_growth,
                "qtr_eps_growth": qtr_eps_growth,
                "qtr_eps_growth_basis": qtr_eps_growth_basis,
                "eps_history_loaded": eps_history_loaded,
                "qtr_revenue_growth": qtr_revenue_growth,
                "ttm_profit_growth": ttm_profit_growth,
                "ttm_revenue_growth": ttm_revenue_growth,
                "trailing_pe": trailing_pe,
                "forward_pe": forward_pe,
                "pb_ratio": pb_ratio,
                "ev_ebitda": ev_ebitda,
                "p_cashflow": p_cashflow,
                "shares_outstanding": int(shares_outstanding) if shares_outstanding else None,
                "market_cap": (round(shares_outstanding * last_close) if shares_outstanding
                               else round(market_cap) if market_cap else None),
                "roe": roe,
                "cfo_op_5yr": cfo_op_5yr,
                "roce": roce,
                "reported_qtr": reported_qtr,
                "last_price": last_close,
                "data_start": data_start,
                "data_end": data_end,
                "data_end_age_days": data_end_age_days,
                "avg_volume_10d": avg_volume_10d,
                "avg_volume_20d": avg_volume_20d,
                "avg_volume_100d": avg_volume_100d,
                "median_volume_10d": median_volume_10d,
                "median_volume_100d": median_volume_100d,
                "volume_trend": volume_trend,
                "net_volume_10d_dir": net_volume_10d_dir,
                "net_volume_10d_ratio": net_volume_10d_ratio,
                "week52_high": week52_high,
                "week52_low": week52_low,
                "week52_high_age": week52_high_age,
                "overhead_supply": overhead_supply,
                "week26_distance": week26_distance,
                "week52_distance": week52_distance,
                "high_5y": high_5y,
                "high_5y_distance": high_5y_distance,
                "breakout_window": breakout_window,
                "trend": trend,
                "trend_rank": trend_rank,
                "trend_detail": trend_detail,
                "tech_uptrend": tech_uptrend,
                "tech_uptrend_detail": tech_uptrend_detail,
                "ta_rules": ta_rules,
                "ta_rules_detail": ta_rules_detail,
                "ema10": ema10,
                "ema20": ema20,
                "ema40": ema40,
                "ema10_daily": ema10_daily,
                "ema50": ema50,
                "ema200": ema200,
                # Unrounded close vs unrounded average (level_raw): the stored
                # levels are rounded, and a 5.0197 close under a 5.0396 SMA read
                # as not below against a 1dp 5.0.
                "below_10": (last_close < level_raw["ema10"]) if ema10 is not None else None,
                "below_20": (last_close < level_raw["ema20"]) if ema20 is not None else None,
                "below_40": (last_close < level_raw["ema40"]) if ema40 is not None else None,
                "below_10_daily": (last_close < level_raw["ema10_daily"]) if ema10_daily is not None else None,
                "below_50": (last_close < level_raw["ema50"]) if ema50 is not None else None,
                "below_200": (last_close < level_raw["ema200"]) if ema200 is not None else None,
                "crossed_below_10": crossed_below_10,
                "crossed_below_40": crossed_below_40,
                "crossed_above_10": crossed_above_10,
                "crossed_above_40": crossed_above_40,
                "crossed_below_10_daily": crossed_below_10_daily,
                "crossed_above_10_daily": crossed_above_10_daily,
                "crossed_below_50": crossed_below_50,
                "crossed_above_50": crossed_above_50,
                "crossed_below_200": crossed_below_200,
                "crossed_above_200": crossed_above_200,
                "rsi14_daily": rsi14_daily,
                "rsi14_weekly": rsi14_weekly,
                "rsi14_monthly": rsi14_monthly,
                "rsi12_monthly": rsi12_monthly,
                "adx_weekly_14": adx_weekly_14,
                "adx_monthly_12": adx_monthly_12,
                "rs_daily": rs_daily,
                "rs_weekly": rs_weekly,
                "rs_monthly": rs_monthly,
                "vstop_weekly": vstop_weekly,
                "vstop_weekly_14": vstop_weekly_14,
                "vstop_weekly_direction": vstop_weekly_direction,
                "vstop_weekly_last_change": vstop_weekly_last_change,
                "vstop_weekly_weeks_since_change": vstop_weekly_weeks_since_change,
                "vstop_weekly_flipped": vstop_weekly_flipped,
                "gc_weeks_10_30": gc_weeks_10_30,
                "rel_ret_1d_index": rel_ret_1d_index,
                "rel_ret_1w_index": rel_ret_1w_index,
                "rel_ret_1m_index": rel_ret_1m_index,
                "rel_ret_6m_index": rel_ret_6m_index,
            })
        except Exception as e:
            print(f"  {t}: ERROR {e}")

        # Small pause between tickers' .info calls (the main source of
        # rate-limit trips, see _fetch_info_with_retry) to avoid tripping
        # Yahoo's limiter in the first place, not just retrying after the fact.
        time.sleep(0.5)

    as_of = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M ET")
    return results, as_of


def fetch_all_markets(watchlists=None, period="5y", settings=None, completed_sessions_only=False,
                      short_history=None, skipped_groups=None):
    """Fetches every registered watchlist and returns a combined
    (results, as_of, per_market_results) tuple. per_market_results is
    {market_key: [...], ...}.

    Benchmark grouping is by TICKER, not by market: each ticker carries its
    own permanent index assignment (ticker_index.json, see
    assign_ticker_index_if_missing) detected once via yfinance the first time
    it's ever seen, independent of which watchlist(s) it's filed under. A
    watchlist's registered benchmark (markets.json) is only the fallback for
    a ticker detect_ticker_index couldn't classify. fetch_snapshot itself
    cannot mix benchmarks within one call -- it downloads tickers+benchmark
    in a single batched request and derives ONE bench_daily/weekly/monthly
    series before its per-ticker loop starts -- so tickers are grouped by
    their resolved benchmark and fetch_snapshot is called once per unique
    benchmark, not once per market. This also means fewer total yfinance
    calls in steady state than the old one-call-per-market approach, since
    the ~handful of distinct benchmarks in use is normally smaller than the
    number of watchlists."""
    if watchlists is None:
        watchlists = load_watchlists()
    settings = settings or load_settings()
    benchmarks = get_benchmarks(settings)

    all_tickers_ordered = []
    seen_tickers = set()
    for tickers in watchlists.values():
        for t in tickers:
            if t not in seen_tickers:
                seen_tickers.add(t)
                all_tickers_ordered.append(t)
    backfill_ticker_indices(all_tickers_ordered)
    ticker_index = load_ticker_index()

    # Group every ticker (across ALL markets) by its resolved benchmark.
    tickers_by_benchmark = {}
    for market, tickers in watchlists.items():
        fallback_bench = benchmarks.get(market, "SPY")
        for t in tickers:
            assignment = ticker_index.get(t)
            bench = assignment["benchmark"] if assignment else fallback_bench
            tickers_by_benchmark.setdefault(bench, [])
            if t not in tickers_by_benchmark[bench]:
                tickers_by_benchmark[bench].append(t)

    results_by_ticker = {}
    as_of = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M ET")
    for bench, tickers in tickers_by_benchmark.items():
        try:
            rows, as_of = fetch_snapshot(tickers, benchmark=bench, period=period, settings=settings,
                                         completed_sessions_only=completed_sessions_only,
                                         short_history=short_history)
        except Exception as e:
            # Recorded, not just printed: a caller that JUDGES this data (alerts,
            # the weekly digest) has to know it is looking at a partial universe
            # rather than a quiet market. refresh_data.py survives a skip via
            # fill_snapshot_gaps; the headless judges have no such backstop, so
            # they fail the run and let the slot gate retry.
            print(f"  [fetch_all_markets] skipping benchmark group {bench} ({len(tickers)} tickers): {e}")
            if skipped_groups is not None:
                skipped_groups[bench] = list(tickers)
            continue
        for r in rows:
            results_by_ticker[r["ticker"]] = r

    # Reassemble per-market results in each watchlist's original ticker
    # order. Each market gets its OWN COPY of a shared ticker's row dict --
    # a ticker present in two watchlists must not have one market's
    # "market"/"index_name" tag leak into the other's.
    per_market = {}
    for market, tickers in watchlists.items():
        rows = []
        for t in tickers:
            base = results_by_ticker.get(t)
            if base is None:
                continue
            r = dict(base)
            r["market"] = market
            assignment = ticker_index.get(t)
            r["index_name"] = assignment["index"] if assignment else None
            rows.append(r)
        per_market[market] = rows

    # Custom columns, notes/flags and the AI/interested fields are attached
    # HERE -- not in app.py -- so every consumer of fetch_all_markets gets them:
    # the Streamlit app, but also the headless alert_check.py / refresh_data.py
    # runs that never touch app.py. An alert on a custom column, a flag or
    # Sentiment could otherwise never fire headless.
    combined = [r for market in per_market for r in per_market[market]]
    enrich_rows(combined, settings)

    return combined, as_of, per_market


def enrich_rows(rows, settings=None):
    """Attach every non-price field to `rows` in place, from the files as they
    are NOW: custom columns, notes/flags (with the auto-flag vote), and
    interested / sentiment / expert_take / expert_action / expert_news_backed.

    One entry point because two callers need it and one of them forgot: the
    judging jobs fetch (enriched) rows, then let reject_stale_rows /
    fill_snapshot_gaps substitute the STORED snapshot row wherever Yahoo's copy
    is older -- and the stored row carries these fields as they were when that
    snapshot was built. In the evening that is most of the universe (95 of 147
    rows on 2026-09-16), so a rule on Flag or Interested was judging a flag from
    the last hourly refresh for one half of the table and a live one for the
    other. The app's own load path re-applies these on every run; the jobs now
    do the same after every substitution."""
    settings = settings or load_settings()
    from custom_columns import apply_custom_columns_to_rows
    from ticker_notes import apply_notes_to_rows
    apply_custom_columns_to_rows(rows)
    apply_notes_to_rows(rows, min_vstop_weeks=settings.get("tech_uptrend_min_vstop_weeks", 3))
    apply_view_fields_to_rows(rows, scan_groups=settings.get("scan_groups"))
    return rows


# A row is stale once this many weekday sessions have passed with no newer bar.
STALE_MISSED_SESSIONS = 2


def missed_sessions(data_end, today=None):
    """Weekdays strictly between `data_end` and `today` (ET), i.e. sessions that
    should have produced a newer bar by now; None if data_end is unparseable.
    Exchange holidays are not modelled, so a holiday counts as missed."""
    end = _parse_data_end(data_end)
    if end is None:
        return None
    today = today or datetime.now(ZoneInfo("America/New_York")).date()
    if today <= end:
        return 0
    return int(np.busday_count(end + timedelta(days=1), today))


def data_end_is_stale(data_end, today=None):
    """True when STALE_MISSED_SESSIONS or more sessions have passed since
    data_end. Shared by the "Data Thru" colouring and the "haven't updated"
    caption, which used to test 3+ CALENDAR days -- so Friday's close read stale
    every Monday morning, and the colouring used the server's date (UTC on
    Streamlit Cloud) while the caption used ET. Two missed sessions matches the
    old rule's weekday sensitivity (Monday's bar still missing on Thursday)
    without the weekend false alarm."""
    missed = missed_sessions(data_end, today)
    return missed is not None and missed >= STALE_MISSED_SESSIONS


def refresh_data_end_age(rows, today=None):
    """Recompute each row's `data_end_age_days` and `sessions_behind` (see
    missed_sessions) from its `data_end`, in place.

    fetch_snapshot stores the age at FETCH time and nothing recomputed it, so
    the dashboard's "N tickers haven't updated in 3+ days" caption -- a
    pipeline-stall detector -- reported the age the rows had when the snapshot
    was built, i.e. it stalled with the pipeline.

    A row whose data_end is missing or unparseable is left exactly as it was:
    there is nothing to recompute from, and the field must stay an int. The
    caption tests `row.get("data_end_age_days", 0) >= 3`, and .get's default
    does NOT cover a key that is present and None -- writing None here raised
    TypeError out of the render path, taking every tab down at once."""
    today = today or datetime.now(ZoneInfo("America/New_York")).date()
    for row in rows:
        end = _parse_data_end(row.get("data_end"))
        if end:
            row["data_end_age_days"] = (today - end).days
            row["sessions_behind"] = missed_sessions(row["data_end"], today)
    return rows


def apply_view_fields_to_rows(rows, fundamentals=None, expert_views=None, interested=None, stage=None, scan_groups=None):
    """Attach `interested`, `sentiment`, `expert_take`, `expert_action` and `expert_news_backed`
    to every row, in place -- the fields that come from interested.json and the
    two AI result files rather than from prices -- and the Stage Analysis fields
    from stage_analysis.json (`stage`, `stage_mom`, `cheat_entry`, `pead`, ...).

    ONE implementation for every consumer. These used to be attached only in
    app.py's enrichment loop, so the dashboard's rows had them and
    fetch_all_markets' rows -- what alert_check.py and weekly_wrapup_check.py
    evaluate -- did not. passes_filter fails a condition on a missing metric,
    so an alert on Sentiment, Interested or Expert News? matched in the app's
    preview and could never fire in Discord. (expert_take limped along on a
    per-row fallback in filters._get_metric_val that re-read expert_views.json
    for every row and skipped the pending/staleness guards below.)

    The loaded dicts are optional so a caller that already has them (the app,
    once per run) doesn't re-parse the files per call.

    Semantics, unchanged from the app loop they came from:
      - sentiment is fundamentals_eval.sentiment_for_row's label (2026-11-29): the Stage export's Curr Result +
        Curr Mgmt plus the AI view's guidance change and analyst action, or, for a stock the export has no word
        for, the GUARDED AI value (_validate_sentiment), never the raw one;
      - expert_take and expert_action (the same with what to do: "Accumulate · Wait for strength")
        are LIVE (expert_views.attach_expert_take): the verdict the
        row's own columns give -- Stage and TA Rules, the 10W EMA distance, and
        Stage Mom in S1 (Stage set just above); news from the stored write-up is
        FYI only. It needs no write-up at all, so a failed or missing AI run
        never turns it Pending; only a row without a Stage is;
      - expert_news_backed is "Yes"/"No" from expert_view_has_news.

    The Stage fields are attached FIRST: the verdict is Stage-led since
    2026-10-31, and with them attached after it (as they were until then) every
    row would have read Pending."""
    from expert_views import load_expert_views, attach_expert_take, expert_view_has_news
    from fundamentals_eval import load_fundamentals, sentiment_for_row
    from conviction import conviction_for_row
    fundamentals = load_fundamentals() if fundamentals is None else fundamentals
    expert_views = load_expert_views() if expert_views is None else expert_views
    interested = load_interested() if interested is None else interested
    apply_stage_to_rows(rows, stage)
    for row in rows:
        ticker = row.get("ticker")
        row["interested"] = ticker in interested
        # Sentiment (owner, 2026-11-29) reads the Stage export's Curr Result / Curr Mgmt attached just above, so it
        # must come after apply_stage_to_rows, like the verdict. It also counts the Expert Take news step's active
        # material events (a big order, a plant shutdown). sentiment_detail carries the why for the cell.
        view = expert_views.get(ticker, {})
        detail = sentiment_for_row(row, fundamentals.get(ticker, {}), view, scan_groups=scan_groups)
        row["sentiment"] = detail["label"]
        row["sentiment_detail"] = detail
        # Conviction (conviction.py, owner 2026-11-29) reads the Sentiment just attached and the scans / weekly RS.
        conv = conviction_for_row(row, scan_groups)
        row["conviction"] = conv["label"]
        row["conviction_detail"] = conv
        row["strength_scans"] = conv["strength_scans"]
        attach_expert_take(row, view)
        row["expert_news_backed"] = "Yes" if expert_view_has_news(view) else "No"
    return rows


def _json_default(o):
    """json.dump default= hook for numpy scalar types (np.bool_, np.int64,
    np.float64, etc.) that sneak into result rows from pandas/numpy calcs --
    the stdlib json module doesn't know how to serialize these even though
    they look/behave like native bool/int/float."""
    if isinstance(o, np.generic):
        return o.item()
    raise TypeError(f"Object of type {o.__class__.__name__} is not JSON serializable")


def code_text_fingerprint(source):
    """Hash of Python source with its comments and docstrings removed and
    whitespace normalised, so only a change to the CODE changes it.

    Was a hash of the raw file bytes, so a comment-only commit marked the stored
    snapshot stale and made every running app fetch live from Yahoo until the
    next scheduled refresh (finding R8). It shaped work, too: changes were
    routed around this file to avoid exactly that.

    Must give the same answer on every Python the app runs on -- the snapshot is
    stamped on GitHub Actions (3.11) and compared on Streamlit Cloud and locally
    (3.14 here). So nothing version-dependent is hashed: comments come from
    tokenize's COMMENT tokens and docstrings from the AST's node positions, both
    stable across versions; the hash is of the remaining ORIGINAL text, not of
    ast.unparse output (which differs between versions). checks/ pins the hash
    of a fixed sample, so CI on 3.11 enforces the same result as a local run."""
    import ast
    import io
    import tokenize

    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))

    def _pos(row, col):  # 1-based row, 0-based col -> index into `source`
        return offsets[row - 1] + col

    cut = []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.COMMENT:
            cut.append((_pos(*tok.start), _pos(*tok.end)))
    for node in ast.walk(ast.parse(source)):
        body = getattr(node, "body", None)
        if (isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and body and isinstance(body[0], ast.Expr)
                and isinstance(getattr(body[0], "value", None), ast.Constant)
                and isinstance(body[0].value.value, str)):
            d = body[0]
            cut.append((_pos(d.lineno, d.col_offset), _pos(d.end_lineno, d.end_col_offset)))
    kept, last = [], 0
    for start, end in sorted(cut):
        if start >= last:
            kept.append(source[last:start])
            last = end
    kept.append(source[last:])
    text = "".join(kept)
    norm = "\n".join(ln.rstrip() for ln in text.splitlines() if ln.strip())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


_CODE_FINGERPRINT = None


def _code_fingerprint():
    """Fingerprint of this module's CODE (code_text_fingerprint), used to detect
    when a snapshot was computed by a since-replaced version of the calc code
    (e.g. an EMA/SMA switch or a vstop parameter change) even if settings.json
    didn't change. Deliberately avoids the `git` CLI/`.git` dir -- not reliably
    available in every deploy sandbox (e.g. Streamlit Cloud), which silently
    disabled an earlier version of this guard.

    Computed once per process (2026-10-23): tokenizing and parsing this ~3,300
    line file took ~76 ms, and the app called it on every rerun -- every click --
    for an answer that cannot change while the process runs (a code change is a
    redeploy, which is a new process)."""
    global _CODE_FINGERPRINT
    if _CODE_FINGERPRINT is None:
        try:
            with open(__file__, encoding="utf-8") as f:
                _CODE_FINGERPRINT = code_text_fingerprint(f.read())
        except Exception:
            return "unknown"   # not cached: a transient read failure must not stick
    return _CODE_FINGERPRINT


def save_data_snapshot(as_of, per_market, settings=None, merge=False, short_history=None,
                       provenance=None):
    """Persists a fetch_all_markets() result to disk so the Streamlit app
    can load it directly instead of hitting yfinance live on every session
    -- meant to be called by the scheduled data-refresh workflow (see
    refresh_data.py, hourly cron) rather than on every app load. Stores the settings used
    to compute it too, so the app can detect a settings change (SMA
    lengths, thresholds, etc.) since the snapshot ran and fall back to a
    live fetch instead of showing data computed with stale parameters.

    `merge=True` overlays only the markets in `per_market` onto whatever is
    already on disk, leaving the rest untouched. A SCOPED refresh must use
    it: this file holds every market in one blob, so writing just the
    markets you fetched would delete the others. That is not hypothetical
    -- refresh_market_breadth.py wrote its file the same unconditional way
    and one failing leg silently destroyed 1055 days of US breadth.

    `short_history` is what THIS caller's fetch learned about tickers too new
    to compute (None if it fetched nothing); it is merged with what the file
    already records -- see merge_short_history.

    `provenance` ({"settings", "code_version"}) overrides the stamps written.
    A caller that wrote back rows it did NOT recompute passes the stamps those
    rows were actually computed under -- see the watchlist save in app.py.

    Returns the `generated_at` stamp it wrote."""
    from datetime import timezone
    existing = load_data_snapshot() or {}
    if merge:
        base = dict(existing.get("per_market") or {})
        # A scoped refresh recomputes only its own markets; every other market
        # keeps rows computed under the EXISTING snapshot's stamps. If those
        # don't match the current code/settings, stamping current over the
        # merge hid the "out of date" warning for rows nobody recomputed -- the
        # same failure as the watchlist save (N4). Keep the old stamps then; the
        # next full refresh re-stamps honestly.
        untouched = set(base) - set(per_market)
        if (provenance is None and untouched and base
                and not snapshot_calc_matches(existing, settings)):
            provenance = {"settings": existing.get("settings") or {},
                          "code_version": existing.get("code_version")}
        base.update(per_market)
        per_market = base
    short = merge_short_history(existing.get("short_history"), short_history, per_market, load_watchlists())
    generated_at = datetime.now(timezone.utc).isoformat()
    atomic_write_json(DATA_SNAPSHOT_FILE, {
        "as_of": as_of,
        "generated_at": generated_at,
        "code_version": (provenance or {}).get("code_version", _code_fingerprint()),
        "per_market": per_market,
        "settings": (provenance or {}).get("settings", settings or {}),
        "short_history": short,
    }, default=_json_default)
    # Returned so a caller holding the result in memory (app.py's
    # _persist_and_serve) can tell when the file has since moved past it.
    return generated_at


def load_data_snapshot():
    if not os.path.exists(DATA_SNAPSHOT_FILE):
        return None
    try:
        with open(DATA_SNAPSHOT_FILE) as f:
            snapshot = json.load(f)
    except Exception:
        return None
    # A snapshot written before a metric rename still carries the old keys
    # until the next refresh rewrites it; serve them under the current names so
    # the columns and rules don't go blank in between.
    from filters import METRIC_RENAMES, VALUE_RENAMES
    for rows in ((snapshot or {}).get("per_market") or {}).values():
        for row in rows:
            for old, new in METRIC_RENAMES.items():
                if old in row and new not in row:
                    row[new] = row.pop(old)
            for field, renames in VALUE_RENAMES.items():
                if row.get(field) in renames:
                    row[field] = renames[row[field]]
    return snapshot


def missing_row_tickers(per_market, watchlists=None, short_history=None):
    """{market: [tickers with no row]}, ignoring tickers that legitimately
    cannot have one yet (fewer than MIN_DAILY_BARS bars -- see
    merge_short_history). Same exemption snapshot_is_usable applies, pulled out
    so the headless jobs can ask "is this the whole universe?" before they judge
    it."""
    watchlists = load_watchlists() if watchlists is None else watchlists
    too_new = set(short_history or {})
    out = {}
    for market, tickers in watchlists.items():
        have = {r.get("ticker") for r in per_market.get(market) or []}
        gone = [t for t in tickers if t not in have and t not in too_new]
        if gone:
            out[market] = gone
    return out


def fill_snapshot_gaps(fresh_per_market, previous_per_market, watchlists):
    """Backfills tickers a fetch failed to return from the previous snapshot,
    returning (filled_per_market, {market: [recovered tickers]}).

    fetch_all_markets drops whatever Yahoo would not hand over: a benchmark
    group whose fetch_snapshot raised is skipped wholesale, and inside a group
    a ticker that came back empty simply produces no row. Persisting that
    result verbatim does not record "we could not reach Yahoo", it records
    "this watchlist has four stocks in it" -- which is what happened on
    2026-08-29, when a Refresh Data click during a throttling episode replaced
    30 India rows with 4 and pushed that to GitHub. Every US market was
    untouched, because only the ^CRSLDX group collapsed.

    A missing row means the fetch failed, never that the ticker is gone -- a
    ticker actually removed from a watchlist is absent from `watchlists` and
    is dropped here as usual. So the honest degradation is last-known data for
    the tickers we could not refresh, which the UI already surfaces per row via
    the "Data Thru" column and its stale-ticker warning.

    Callers should tell the user what was recovered; silently serving stale
    rows would trade one invisible failure for another."""
    prev_by_market = {
        m: {r.get("ticker"): r for r in rows}
        for m, rows in (previous_per_market or {}).items()
    }

    filled, recovered = {}, {}
    for market, rows in (fresh_per_market or {}).items():
        fresh_by_ticker = {r.get("ticker"): r for r in rows}
        # Watchlist order is authoritative; fall back to whatever the fetch
        # returned for a market with no watchlist entry.
        wanted = list((watchlists or {}).get(market) or fresh_by_ticker.keys())
        out, from_previous = [], []
        for t in wanted:
            if t in fresh_by_ticker:
                out.append(fresh_by_ticker[t])
                continue
            old = prev_by_market.get(market, {}).get(t)
            if old is not None:
                out.append(old)
                from_previous.append(t)
        filled[market] = out
        if from_previous:
            recovered[market] = from_previous
    return filled, recovered


def _parse_data_end(value):
    """"YYYY-MM-DD" -> date, or None if absent/unparseable."""
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date()
    except Exception:
        return None


def reject_stale_rows(fresh_per_market, previous_per_market, max_hold_days=5, today=None,
                      completed_sessions_only=False, now=None):
    """Keep the previous row when a freshly fetched one is OLDER than it.
    Returns (per_market, {market: [tickers]}), the same shape as
    fill_snapshot_gaps.

    fill_snapshot_gaps covers a fetch that returned NOTHING. This covers the
    other half: a fetch that returned a complete, internally consistent row of
    YESTERDAY. Nothing about such a row looks wrong -- it has prices, EMAs,
    RSI, VStop, volumes, a data_end -- so every guard we had waved it through,
    and save_data_snapshot then stamped it with the current as_of and
    overwrote good data with it.

    That is not hypothetical. On 2026-09-08 and again on 2026-09-09, the
    ~21:00 ET run came back with the previous session for most US tickers: in
    the 09-09 21:00 snapshot, 46 of 50 US rows had last_close byte-identical
    to that morning's PRE-MARKET snapshot and data_end had moved backwards
    from 09-09 to 09-08, while the 18:28 run three hours earlier had the right
    data. We pass no start/end to yfinance (period="5y"), so the series
    boundary is entirely Yahoo's -- three tickers did get 09-09, which looks
    like cache variance on their side rather than a clean cutoff. The file then
    claimed a freshness it did not have, which is the actual harm: the
    dashboard showed yesterday's Last and % Chg under tonight's timestamp, and
    "Data Thru" only reddens at 3+ days so a one-session regression was
    invisible.

    max_hold_days is the safety valve, and it is the part that matters. A
    ticker's history can legitimately shrink -- delisting, a symbol change,
    Yahoo dropping coverage -- and a guard without a valve would then serve
    that ticker's last good row forever, trading a visible bug for an
    invisible one. So the previous row is only held while it is itself recent;
    past that, the fresh row wins even though it is older, and the row's own
    data_end/"Data Thru" column carries the staleness to the UI.

    completed_sessions_only MUST match the flag the caller passed to
    fetch_all_markets. Without it this guard quietly undid that flag. The stored
    snapshot is written by refresh_data.py, which keeps forming bars on purpose
    (data-refresh.yml wakes hourly around the clock precisely to sample the live
    NSE session), while a job that judges CLOSES fetches with the forming bar
    dropped. Mid-session the stored India row is therefore stamped today and the
    correct fresh row yesterday -- so this function read the correct row as
    "Yahoo served a stale series" and substituted the forming-bar one. Alerts
    then fired on an intraday cross that could reverse by the close, and being
    edge-triggered, never fired again. With the flag set, a previous row whose
    data_end IS the still-forming session (forming_session_date) can never win:
    it is the row that is wrong, not the fresh one.

    A held row still takes every FIELD it lacks from the fresh row. The stored
    row may predate a code change that added a column: on 2026-09-24 Yahoo
    served five .BO tickers a session behind, so this guard kept rows computed
    before TA Rules existed and the new column read blank on them until Yahoo
    caught up. Filling only ABSENT keys keeps every price and indicator the
    stored row has (nothing moves backwards in time), and a new field carries
    the fresh fetch's value, one session older at most -- and the saved row
    now has that field, so the next refresh holds it like any other.
    """
    prev_by_market = {
        m: {r.get("ticker"): r for r in rows}
        for m, rows in (previous_per_market or {}).items()
    }
    today = today or datetime.now(ZoneInfo("America/New_York")).date()

    out, rejected = {}, {}
    forming_overrides = []
    for market, rows in (fresh_per_market or {}).items():
        prev = prev_by_market.get(market, {})
        kept, stale = [], []
        for row in rows:
            old = prev.get(row.get("ticker"))
            new_end = _parse_data_end(row.get("data_end"))
            old_end = _parse_data_end((old or {}).get("data_end"))
            # Never block on a comparison we cannot make: an unknown date on
            # either side, or a ticker with no history here, takes the fresh row.
            if old is None or new_end is None or old_end is None or new_end >= old_end:
                kept.append(row)
                continue
            if completed_sessions_only and old_end == forming_session_date(row.get("ticker", ""), now):
                # The stored row holds a forming bar -- see the docstring. Taking
                # the fresh row is right even when it is genuinely old: an honest
                # older CLOSE is something a rule can be judged on and "Data Thru"
                # can show, while an incomplete bar is neither. Counted rather
                # than waved through, so a ticker Yahoo is actually serving stale
                # doesn't hide inside this branch.
                forming_overrides.append(row.get("ticker"))
                kept.append(row)
                continue
            if (today - old_end).days > max_hold_days:
                kept.append(row)          # the valve -- see the docstring
                continue
            missing = {k: v for k, v in row.items() if k not in old}
            kept.append({**old, **missing} if missing else old)
            stale.append(row.get("ticker"))
        out[market] = kept
        if stale:
            rejected[market] = stale
    if forming_overrides:
        print(f"  [reject_stale_rows] kept the freshly fetched (completed-session) row for "
              f"{len(forming_overrides)} ticker(s) whose stored row is a still-forming bar: "
              + ", ".join(forming_overrides[:10])
              + (" ..." if len(forming_overrides) > 10 else ""))
    return out, rejected


def rebuild_snapshot_for_market(snap_per_market, market, tickers, fetch_new):
    """Rebuilds ONE market's rows inside a snapshot, fetching only what is
    genuinely missing, and returns (merged_per_market, fetched_tickers).

    `fetch_new(tickers)` is called at most once, with only the tickers that
    have no row anywhere in the snapshot, and must return a list of row dicts.
    It is not called at all when nothing is missing -- which is the point:
    saving a watchlist after deleting a ticker, or with no change, should cost
    no Yahoo traffic whatsoever.

    Reusing a row that was fetched under a DIFFERENT watchlist is deliberate
    and safe. Rows are per-ticker, not per-market: fetch_all_markets groups by
    each ticker's permanent ticker_index.json assignment, "independent of which
    watchlist(s) it's filed under" (see its docstring), so one ticker yields
    the same row whichever list it is filed under -- with exactly one
    exception, the "market" tag stamped on at fetch time. That one IS
    per-market and load-bearing (alerts.py scopes a rule's tickers by it), so
    a reused row is copied and re-tagged rather than filed under the wrong
    watchlist. The copy matters too: mutating the row in place would retag the
    source market's own row as a side effect.

    Markets other than `market` are passed through untouched -- this file holds
    every market in one blob, so rebuilding it from only the market in hand
    would silently delete the others."""
    rows_by_ticker = {}
    for rows in (snap_per_market or {}).values():
        for r in rows:
            rows_by_ticker.setdefault(r.get("ticker"), r)

    to_fetch = [t for t in tickers if t not in rows_by_ticker]
    if to_fetch:
        for r in fetch_new(to_fetch) or []:
            rows_by_ticker[r.get("ticker")] = r

    merged = {m: list(rows) for m, rows in (snap_per_market or {}).items()}
    # Built from the saved ticker order, so removed tickers simply fall out.
    rebuilt = []
    for t in tickers:
        row = rows_by_ticker.get(t)
        if row is None:
            continue
        if row.get("market") != market:
            row = dict(row)
            row["market"] = market
        rebuilt.append(row)
    merged[market] = rebuilt
    return merged, to_fetch


# Settings that change nothing about how a snapshot row is computed. Prefixes
# cover the AI pipeline and note-dropdown settings; the exact keys are a
# display toggle and two legacy benchmark settings that markets.json has
# replaced (they are read only once, by the markets.json migration in
# load_markets_registry). Flipping show_fundamental_columns used to invalidate
# the snapshot and force a live Yahoo fetch for a column-visibility change.
NON_CALC_SETTING_PREFIXES = ("ai_", "news_", "expert_", "note_", "sentiment_", "scan_")
NON_CALC_SETTING_KEYS = {"show_fundamental_columns", "benchmark_us", "benchmark_india"}


def calc_settings(settings):
    """The subset of `settings` that affects computed row values."""
    return {k: v for k, v in (settings or {}).items()
            if not k.startswith(NON_CALC_SETTING_PREFIXES) and k not in NON_CALC_SETTING_KEYS}


def calc_settings_diff(snapshot_settings, settings):
    """{key: (snapshot value, current value)} for every calc setting that
    differs -- what the out-of-date warning names."""
    a, b = calc_settings(snapshot_settings), calc_settings(settings)
    return {k: (a.get(k), b.get(k)) for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}


def snapshot_calc_matches(snapshot, settings):
    """True if the snapshot's rows were computed by this code with these
    calculation settings -- the half of snapshot_is_usable that is about HOW
    rows were computed rather than WHICH rows exist."""
    if not snapshot:
        return False
    if snapshot.get("code_version") != _code_fingerprint():
        return False
    # Only calculation settings -- see NON_CALC_SETTING_PREFIXES/KEYS.
    return calc_settings(snapshot.get("settings")) == calc_settings(settings)


def snapshot_is_usable(snapshot, watchlists, settings):
    """True if `snapshot` can be shown as-is: it has a row for every ticker
    currently in `watchlists` (for every market), AND it was computed with
    the same settings as `settings` (tickers recorded in the snapshot's
    `short_history` as too new to compute are exempt from the row check -- see
    merge_short_history). If someone added a ticker since the
    last scheduled refresh, or changed a calc parameter (SMA length, RSI
    threshold, etc.) in the Settings dialog, the snapshot no longer
    reflects reality -- the app should fall back to a live fetch rather
    than silently show stale/incomplete data until tomorrow's 7 AM run."""
    if not snapshot or not isinstance(snapshot.get("per_market"), dict):
        return False

    if not snapshot_calc_matches(snapshot, settings):
        return False

    per_market = snapshot["per_market"]
    # Tickers too new to compute (see merge_short_history) have no row by
    # design; they must not make the whole snapshot count as out of date.
    too_new = set(snapshot.get("short_history") or {})
    for market in watchlists.keys():
        snap_tickers = {r.get("ticker") for r in per_market.get(market, [])}
        wanted = set(watchlists.get(market, [])) - too_new
        if not wanted.issubset(snap_tickers):
            return False
    return True


if __name__ == "__main__":
    combined, as_of, per_market = fetch_all_markets()
    print(json.dumps({"as_of": as_of, **per_market}, indent=2))
